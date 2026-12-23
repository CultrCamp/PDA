"""Local database fixtures for persistence tests."""

import json
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from threading import Thread

import fakeredis
import pytest

_TCP_HOST = "127.0.0.1"


@pytest.fixture
def postgres_dsn(tmp_path: Path) -> Iterator[str]:
    node = shutil.which("node")
    server = Path(__file__).parent / "pglite-server.mjs"
    if (
        node is None
        or not (server.parent / "node_modules/@electric-sql/pglite").is_dir()
    ):
        pytest.fail("PGlite requires Node.js and npm ci --prefix tests")

    log_path = tmp_path / "pglite.log"
    with (
        log_path.open("wb") as log,
        subprocess.Popen(
            [
                node,
                str(server),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        ) as process,
    ):
        try:
            deadline = time.monotonic() + 15
            listening = "PGLiteSocketServer listening on "
            output = ""
            while process.poll() is None and time.monotonic() < deadline:
                output = log_path.read_text(encoding="utf-8", errors="replace")
                address = next(
                    (
                        line
                        for line in output.splitlines()
                        if line.startswith(listening)
                    ),
                    None,
                )
                if address is not None and address.endswith("}"):
                    port = json.loads(address.removeprefix(listening))["port"]
                    break
                time.sleep(0.05)
            else:
                output = log_path.read_text(encoding="utf-8", errors="replace")
                pytest.fail(f"PGlite did not start:\n{output}")
            yield f"postgresql://postgres@{_TCP_HOST}:{port}/postgres?sslmode=disable"
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


@pytest.fixture
def fake_redis_url() -> Iterator[str]:
    # The chat test also connects from a child process.
    with fakeredis.TcpFakeServer((_TCP_HOST, 0), server_version=(7,)) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"redis://{_TCP_HOST}:{server.server_address[1]}/0"
        finally:
            server.shutdown()
            thread.join()
