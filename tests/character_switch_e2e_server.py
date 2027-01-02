"""Loopback harness that runs the real ``python -m pda_api.server`` for browser E2E.

Used by the atomic character-switch browser suite. The server uses real
PostgreSQL-protocol (PGlite) and Redis-protocol (fakeredis) services bound to
random loopback ports, real Passkey authentication and real HTTP routes. A
loopback OpenAI-compatible provider stands in for the external AI service and
offers chat completions plus an optional speech endpoint; it never configures
the product into a test mode.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import fakeredis

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
LLM_MODEL = "synthetic-chat"
VISION_MODEL = "synthetic-vision"
TTS_MODEL = "synthetic-tts"
PROVIDER_KEY = "synthetic-provider-key-not-a-real-secret"
MARKER_PREFIX = "character_switch_e2e"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


class _LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


class _SyntheticProviderHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._send_bytes(status, body, "application/json")

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length > 0 else b""

    def do_GET(self) -> None:
        if self.path != "/v1/models":
            self._send_json(404, {"error": {"message": "not found"}})
            return
        self._send_json(
            200,
            {
                "object": "list",
                "data": [
                    {"id": LLM_MODEL, "object": "model"},
                    {"id": VISION_MODEL, "object": "model"},
                    {"id": TTS_MODEL, "object": "model"},
                ],
            },
        )

    def do_POST(self) -> None:
        raw = self._read_body()
        if self.path == "/v1/audio/speech":
            self._handle_speech(raw)
            return
        if self.path != "/v1/chat/completions":
            self._send_json(404, {"error": {"message": "not found"}})
            return
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send_json(400, {"error": {"message": "invalid json"}})
            return
        model = payload.get("model") if isinstance(payload, dict) else None
        if model == VISION_MODEL:
            # Exercise the server's Vision failure mapping without a real provider.
            self._send_json(502, {"error": {"message": "vision unavailable"}})
            return
        if model != LLM_MODEL:
            self._send_json(404, {"error": {"message": "unknown model"}})
            return
        if payload.get("stream") is True:
            self._stream_reply()
            return
        self._send_json(
            200,
            {
                "id": "chatcmpl-character-switch-e2e",
                "object": "chat.completion",
                "model": LLM_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "확인 응답입니다."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 3,
                    "completion_tokens": 2,
                    "total_tokens": 5,
                },
            },
        )

    def _handle_speech(self, raw: bytes) -> None:
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send_json(400, {"error": {"message": "invalid json"}})
            return
        model = payload.get("model") if isinstance(payload, dict) else None
        if model != TTS_MODEL:
            self._send_json(404, {"error": {"message": "unknown model"}})
            return
        # 24000 Hz mono 16-bit PCM silence for 100 ms.
        self._send_bytes(200, b"\x00\x00" * 2400, "audio/pcm")

    def _stream_reply(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        chunks: list[dict[str, Any]] = [
            {
                "id": "chatcmpl-character-switch-e2e",
                "object": "chat.completion.chunk",
                "model": LLM_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": "확인 "},
                        "finish_reason": None,
                    }
                ],
            },
            {
                "id": "chatcmpl-character-switch-e2e",
                "object": "chat.completion.chunk",
                "model": LLM_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": "응답입니다."},
                        "finish_reason": None,
                    }
                ],
            },
            {
                "id": "chatcmpl-character-switch-e2e",
                "object": "chat.completion.chunk",
                "model": LLM_MODEL,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
            {
                "id": "chatcmpl-character-switch-e2e",
                "object": "chat.completion.chunk",
                "model": LLM_MODEL,
                "choices": [],
                "usage": {
                    "prompt_tokens": 3,
                    "completion_tokens": 2,
                    "total_tokens": 5,
                },
            },
        ]
        for chunk in chunks:
            line = "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
            self.wfile.write(line.encode("utf-8"))
            self.wfile.flush()
            time.sleep(0.05)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def _start_synthetic_provider() -> tuple[_LoopbackServer, int]:
    server = _LoopbackServer((HOST, 0), _SyntheticProviderHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _start_pglite() -> tuple[subprocess.Popen[str], int]:
    node = shutil.which("node")
    script = ROOT / "tests" / "pglite-server.mjs"
    if (
        node is None
        or not (ROOT / "tests" / "node_modules" / "@electric-sql" / "pglite").is_dir()
    ):
        raise RuntimeError("PGlite requires Node.js and npm ci --prefix tests")
    process = subprocess.Popen(
        [node, str(script)],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert process.stdout is not None
    marker = "PGLiteSocketServer listening on "
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        if line == "" and process.poll() is not None:
            break
        if line.startswith(marker):
            address = json.loads(line.removeprefix(marker))
            return process, int(address["port"])
    process.terminate()
    raise RuntimeError("PGlite socket server did not start")


def _start_fakeredis() -> tuple[fakeredis.TcpFakeServer, int]:
    server = fakeredis.TcpFakeServer((HOST, 0), server_version=(7,))
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _write_config(
    directory: Path,
    *,
    origin: str,
    postgres_port: int,
    redis_port: int,
) -> Path:
    from pda_persistence.env_config import ServerEnvConfig
    from pda_persistence.install_config import InstallConfig, write_install_config

    config = ServerEnvConfig.model_validate(
        {
            "postgres_host": HOST,
            "postgres_port": postgres_port,
            "postgres_database": "postgres",
            "postgres_username": "postgres",
            "postgres_sslmode": "disable",
            "redis_host": HOST,
            "redis_port": redis_port,
            "origin": origin,
            "timezone": "Asia/Seoul",
            "auth_mode": "enforce",
            "chat_keys_ref": str(directory / "chat-keys.json"),
            "provider_keys_ref": str(directory / "provider-keys.json"),
            "provider_slot_root": str(directory / "provider-slots"),
            "mcp_schedule_data_dir": str(directory / "schedule"),
            "vapid_keys_ref": str(directory / "vapid-keys.json"),
            "llm_connect_timeout_seconds": 5.0,
        }
    )
    path = directory / "config.yaml"
    write_install_config(path, InstallConfig(server=config))
    return path


def _wait_ready(
    origin: str, process: subprocess.Popen[str], timeout: float = 90.0
) -> None:
    context = ssl._create_unverified_context()
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"pda_api.server exited early with code {process.returncode}"
            )
        try:
            with urllib.request.urlopen(
                origin + "/api/v1/auth/status", context=context, timeout=2
            ) as response:
                if response.status == 200:
                    return
        except Exception as exc:  # noqa: BLE001 - poll until the server is listening
            last_error = str(exc)
        time.sleep(0.25)
    raise RuntimeError(f"pda_api.server did not become ready: {last_error}")


def _print(line: str) -> None:
    print(line, flush=True)


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="pda-character-switch-e2e-"))
    pglite: subprocess.Popen[str] | None = None
    server: subprocess.Popen[str] | None = None
    redis_server: fakeredis.TcpFakeServer | None = None
    provider_server: _LoopbackServer | None = None
    stop = threading.Event()

    def on_signal(_signum: int, _frame: object) -> None:
        stop.set()

    for signal_name in ("SIGTERM", "SIGINT"):
        with contextlib.suppress(AttributeError, ValueError):
            signal.signal(getattr(signal, signal_name), on_signal)

    try:
        provider_server, provider_port = _start_synthetic_provider()
        pglite, postgres_port = _start_pglite()
        redis_server, redis_port = _start_fakeredis()
        port = _free_port()
        origin = f"https://localhost:{port}"
        config_path = _write_config(
            workdir,
            origin=origin,
            postgres_port=postgres_port,
            redis_port=redis_port,
        )
        _print(f"{MARKER_PREFIX}_origin={origin}")
        _print(f"{MARKER_PREFIX}_provider=http://{HOST}:{provider_port}/v1")
        _print(f"{MARKER_PREFIX}_workdir={workdir}")

        env = os.environ.copy()
        env.setdefault("PYTHONUNBUFFERED", "1")
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "pda_api.server",
                "--config",
                str(config_path),
                "--port",
                str(port),
            ],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        assert server.stdout is not None

        def forward() -> None:
            assert server is not None and server.stdout is not None
            for line in server.stdout:
                _print(line.rstrip("\r\n"))

        reader = threading.Thread(target=forward, daemon=True)
        reader.start()
        _wait_ready(origin, server)
        _print(f"{MARKER_PREFIX}_ready=1")
        while not stop.wait(0.5):
            if server.poll() is not None:
                _print(f"{MARKER_PREFIX}_server_exit={server.returncode}")
                return 1
        return 0
    except Exception as exc:  # noqa: BLE001 - harness reports startup failures
        _print(f"{MARKER_PREFIX}_error={exc}")
        return 1
    finally:
        if server is not None and server.poll() is None:
            server.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                server.wait(timeout=5)
            if server.poll() is None:
                server.kill()
        if pglite is not None and pglite.poll() is None:
            pglite.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                pglite.wait(timeout=5)
            if pglite.poll() is None:
                pglite.kill()
        if redis_server is not None:
            with contextlib.suppress(Exception):
                redis_server.shutdown()
        if provider_server is not None:
            with contextlib.suppress(Exception):
                provider_server.shutdown()
                provider_server.server_close()
        with contextlib.suppress(Exception):
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
