"""Run the isolated mock chat Compose stack on Windows using Microsoft WSLC.

Mirrors deploy/chat-smoke.compose.yml using `wslc` (3.0.5.0) primitives because
`wslc` does not ship a `compose` subcommand. Note that `wslc` does not expose
Docker's `--read-only` or `--security-opt` flags, so only supported flags
(`--cap-drop ALL`, internal `data` network, non-root image user) are applied.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

PROJECT = "pda-chat-smoke"
IMAGE = "pda-chat-smoke"
POSTGRES_IMAGE = "pgvector/pgvector:0.8.2-pg17-bookworm"
REDIS_IMAGE = "redis:7.4-alpine"

DATA_NETWORK = f"{PROJECT}-data"
INGRESS_NETWORK = f"{PROJECT}-ingress"
POSTGRES_VOLUME = f"{PROJECT}-postgres-data"
WORKER_STATE_VOLUME = f"{PROJECT}-worker-state"

CONTAINERS = {
    "postgres": f"{PROJECT}-postgres",
    "redis": f"{PROJECT}-redis",
    "bootstrap": f"{PROJECT}-bootstrap",
    "agent-worker": f"{PROJECT}-agent-worker",
    "api": f"{PROJECT}-api",
}

READY_URL = "http://127.0.0.1:8080/health/ready"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = Path(__file__).resolve().parent
SECRETS_DIR = DEPLOY_DIR / ".smoke-secrets"
MIGRATIONS_DIR = REPO_ROOT / "migrations"
DOCKERFILE = DEPLOY_DIR / "chat-smoke.Dockerfile"


def _wslc(
    *args: str, check: bool = True, capture: bool = False
) -> subprocess.CompletedProcess[str]:
    command = ["wslc", *args]
    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        check=check,
        text=True,
        capture_output=capture,
    )


def _ensure_wslc() -> None:
    if shutil.which("wslc") is None:
        raise SystemExit("wslc CLI was not found on PATH.")


def _exists(kind: str, name: str) -> bool:
    if kind == "container":
        result = _wslc("inspect", name, check=False, capture=True)
    else:
        result = _wslc(kind, "inspect", name, check=False, capture=True)
    return result.returncode == 0


def _ensure_network(name: str, *, internal: bool = False) -> None:
    if _exists("network", name):
        return
    args = ["network", "create"]
    if internal:
        args.append("--internal")
    args.append(name)
    _wslc(*args)


def _ensure_volume(name: str) -> None:
    if _exists("volume", name):
        return
    _wslc("volume", "create", name)


def _bind(path: Path, target: str, *, readonly: bool = False) -> str:
    spec = f"{path.resolve().as_posix()}:{target}"
    return f"{spec}:ro" if readonly else spec


def _app_common_args() -> list[str]:
    return [
        "-e",
        "PDA_SMOKE_CONFIG=/run/smoke/chat.json",
        "-e",
        "PDA_SMOKE_OWNER_REF=/run/smoke/owner-password",
        "-e",
        "PDA_SMOKE_ORIGIN=http://localhost:8080",
        "-v",
        _bind(SECRETS_DIR, "/run/smoke", readonly=True),
        "-v",
        f"{WORKER_STATE_VOLUME}:/state",
        "--cap-drop",
        "ALL",
    ]


def _wait_for_postgres(timeout_seconds: float) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        result = _wslc(
            "exec",
            CONTAINERS["postgres"],
            "pg_isready",
            "-h",
            "127.0.0.1",
            "-U",
            "smoke",
            "-d",
            "smoke",
            check=False,
            capture=True,
        )
        if result.returncode == 0:
            return
        time.sleep(1)
    raise SystemExit(f"PostgreSQL did not become ready within {timeout_seconds:.0f}s.")


def _wait_for_api_ready(timeout_seconds: float) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error = "no response yet"
    while time.monotonic() < deadline:
        try:
            with urlopen(READY_URL, timeout=2) as response:
                if response.status == 200:
                    payload = json.loads(response.read().decode("utf-8"))
                    if payload.get("status") == "ok":
                        return
                    last_error = f"unexpected payload: {payload}"
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace").strip()
            last_error = f"HTTP {exc.code}: {body}"
        except (URLError, OSError) as exc:
            last_error = str(exc)
        time.sleep(1)
    raise SystemExit(
        f"API readiness check ({READY_URL}) did not return 200 within "
        f"{timeout_seconds:.0f}s. Last error: {last_error}"
    )


def _remove_container(name: str) -> None:
    if _exists("container", name):
        _wslc("remove", "--force", name, check=False, capture=True)


def cmd_up(args: argparse.Namespace) -> None:
    _ensure_wslc()
    if not SECRETS_DIR.is_dir():
        if args.prepare:
            subprocess.run(
                [sys.executable, str(DEPLOY_DIR / "prepare_chat_smoke.py")],
                cwd=REPO_ROOT,
                check=True,
            )
        else:
            raise SystemExit(
                f"Missing {SECRETS_DIR}. Run `python deploy/prepare_chat_smoke.py` "
                "or pass `--prepare`."
            )

    if not args.no_build:
        _wslc("build", "-f", str(DOCKERFILE), "-t", IMAGE, str(REPO_ROOT))

    _ensure_network(DATA_NETWORK, internal=True)
    _ensure_network(INGRESS_NETWORK, internal=False)
    _ensure_volume(POSTGRES_VOLUME)
    _ensure_volume(WORKER_STATE_VOLUME)

    for key in ("api", "agent-worker", "bootstrap", "redis", "postgres"):
        _remove_container(CONTAINERS[key])

    _wslc(
        "run",
        "-d",
        "--name",
        CONTAINERS["postgres"],
        "--network",
        DATA_NETWORK,
        "--network-alias",
        "postgres",
        "-e",
        "POSTGRES_DB=smoke",
        "-e",
        "POSTGRES_USER=smoke",
        "-e",
        "POSTGRES_PASSWORD_FILE=/run/smoke/postgres-password",
        "-v",
        f"{POSTGRES_VOLUME}:/var/lib/postgresql/data",
        "-v",
        _bind(MIGRATIONS_DIR, "/docker-entrypoint-initdb.d", readonly=True),
        "-v",
        _bind(SECRETS_DIR, "/run/smoke", readonly=True),
        "--health-cmd",
        "pg_isready -h 127.0.0.1 -U smoke -d smoke",
        "--health-interval",
        "1s",
        "--health-timeout",
        "3s",
        "--health-retries",
        "30",
        POSTGRES_IMAGE,
    )
    _wait_for_postgres(args.timeout)

    _wslc(
        "run",
        "-d",
        "--name",
        CONTAINERS["redis"],
        "--network",
        DATA_NETWORK,
        "--network-alias",
        "redis",
        REDIS_IMAGE,
        "redis-server",
        "--save",
        "",
        "--appendonly",
        "no",
        "--protected-mode",
        "no",
    )

    _wslc(
        "run",
        "--rm",
        "--name",
        CONTAINERS["bootstrap"],
        "--network",
        DATA_NETWORK,
        *_app_common_args(),
        IMAGE,
        "python",
        "/app/chat_fixture.py",
        "seed",
    )

    _wslc(
        "run",
        "-d",
        "--name",
        CONTAINERS["agent-worker"],
        "--network",
        DATA_NETWORK,
        "--network-alias",
        "agent-worker",
        *_app_common_args(),
        IMAGE,
        "python",
        "/app/chat_fixture.py",
    )

    _wslc(
        "create",
        "--name",
        CONTAINERS["api"],
        "--network",
        INGRESS_NETWORK,
        "--network-alias",
        "api",
        "-p",
        "127.0.0.1:8080:8000",
        *_app_common_args(),
        "--health-cmd",
        (
            'python -c "from urllib.request import urlopen; '
            "urlopen('http://127.0.0.1:8000/health/ready', timeout=2)\""
        ),
        "--health-interval",
        "2s",
        "--health-timeout",
        "3s",
        "--health-retries",
        "20",
        IMAGE,
        "uvicorn",
        "chat_fixture:compose_app",
        "--factory",
        "--host",
        "0.0.0.0",
        "--no-access-log",
    )
    _wslc(
        "network",
        "connect",
        "--network-alias",
        "api",
        DATA_NETWORK,
        CONTAINERS["api"],
    )
    _wslc("start", CONTAINERS["api"])

    if args.wait:
        _wait_for_api_ready(args.timeout)
        print(f"Stack is ready at http://localhost:8080 ({READY_URL})")


def cmd_down(args: argparse.Namespace) -> None:
    _ensure_wslc()
    for key in ("api", "agent-worker", "bootstrap", "redis", "postgres"):
        _remove_container(CONTAINERS[key])
    for network in (DATA_NETWORK, INGRESS_NETWORK):
        if _exists("network", network):
            _wslc("network", "remove", network, check=False, capture=True)
    if args.volumes:
        for volume in (POSTGRES_VOLUME, WORKER_STATE_VOLUME):
            if _exists("volume", volume):
                _wslc("volume", "remove", volume, check=False, capture=True)
    if args.clean_secrets and SECRETS_DIR.is_dir():
        shutil.rmtree(SECRETS_DIR)


def cmd_status(_args: argparse.Namespace) -> None:
    _ensure_wslc()
    for service in ("postgres", "redis", "agent-worker", "api"):
        name = CONTAINERS[service]
        result = _wslc("inspect", name, check=False, capture=True)
        if result.returncode != 0:
            print(f"{service}: absent")
            continue
        try:
            data = json.loads(result.stdout)
            entry = data[0] if isinstance(data, list) else data
            state = entry.get("State") or {}
            status = state.get("Status", "unknown")
            health = (state.get("Health") or {}).get("Status")
            suffix = f" ({health})" if health else ""
            print(f"{service}: {status}{suffix}")
        except json.JSONDecodeError, KeyError, IndexError, TypeError:
            print(f"{service}: present")
    try:
        with urlopen(READY_URL, timeout=2) as response:
            print(
                f"readiness: HTTP {response.status} {response.read().decode().strip()}"
            )
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace").strip()
        print(f"readiness: HTTP {exc.code} {body}")
    except (URLError, OSError) as exc:
        print(f"readiness: unreachable ({exc})")


def cmd_logs(args: argparse.Namespace) -> None:
    _ensure_wslc()
    services = (
        [args.service] if args.service else ["postgres", "redis", "agent-worker", "api"]
    )
    for service in services:
        name = CONTAINERS[service]
        if not _exists("container", name):
            continue
        print(f"=== {service} ({name}) ===")
        cmd = ["logs", "--tail", str(args.tail)]
        if args.follow:
            cmd.append("--follow")
        cmd.append(name)
        _wslc(*cmd, check=False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Orchestrate the isolated mock chat stack with WSLC."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("up", help="Build and start the mock chat stack.")
    up.add_argument(
        "--no-build", action="store_true", help="Skip building pda-chat-smoke."
    )
    up.add_argument(
        "--prepare",
        action="store_true",
        help="Generate deploy/.smoke-secrets if missing.",
    )
    up.add_argument(
        "--wait",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Wait until /health/ready returns 200 (default: true).",
    )
    up.add_argument(
        "--timeout",
        type=float,
        default=90.0,
        help="Timeout in seconds for PostgreSQL and API readiness (default: 90).",
    )
    up.set_defaults(func=cmd_up)

    down = sub.add_parser("down", help="Stop and remove stack containers and networks.")
    down.add_argument(
        "-v",
        "--volumes",
        action="store_true",
        help="Also remove named PostgreSQL and worker state volumes.",
    )
    down.add_argument(
        "--clean-secrets",
        action="store_true",
        help="Also delete deploy/.smoke-secrets.",
    )
    down.set_defaults(func=cmd_down)

    status = sub.add_parser("status", help="Show container and readiness status.")
    status.set_defaults(func=cmd_status)

    logs = sub.add_parser("logs", help="Show container logs.")
    logs.add_argument(
        "service",
        nargs="?",
        choices=["postgres", "redis", "agent-worker", "api"],
        help="Optional single service name.",
    )
    logs.add_argument(
        "--tail", type=int, default=100, help="Number of lines (default: 100)."
    )
    logs.add_argument("-f", "--follow", action="store_true", help="Follow log output.")
    logs.set_defaults(func=cmd_logs)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
