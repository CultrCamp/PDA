"""Negative security regression tests for audit-identified coverage gaps (#339)."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import io
import json
import secrets
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fido2 import cbor
from fido2.cose import ES256
from fido2.utils import websafe_encode
from fido2.webauthn import (
    AttestationObject,
    AttestedCredentialData,
    AuthenticatorData,
)

from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_attachments import AttachmentError, AttachmentLimits, parse_attachment
from pda_mcp.widgets import WidgetRenderError, render_template
from pda_persistence.auth_store import MemoryNormalizedAuthStore

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ("apps", "packages")
ORIGIN = "https://testserver"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ---------------------------------------------------------------------------
# 1. Static guard: unsafe constructs must not be used in application code.
# ---------------------------------------------------------------------------


def _iter_application_sources() -> Iterator[Path]:
    for directory in SCAN_DIRS:
        for path in (ROOT / directory).rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            yield path


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _is_truthy(node: ast.expr | None) -> bool:
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _is_truthy(node.operand)
    return False


def _is_safe_yaml_loader(node: ast.expr | None) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in {"SafeLoader", "CSafeLoader"}
    if isinstance(node, ast.Name):
        return node.id in {"SafeLoader", "CSafeLoader"}
    return False


_WATCHED_MODULES = frozenset(
    {"asyncio", "builtins", "marshal", "os", "pickle", "subprocess", "yaml"}
)


def _module_aliases(tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    module_aliases: dict[str, str] = {}
    symbol_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _WATCHED_MODULES:
                    module_aliases[alias.asname or alias.name] = alias.name
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module in _WATCHED_MODULES
        ):
            for alias in node.names:
                if alias.name != "*":
                    symbol_aliases[alias.asname or alias.name] = (
                        f"{node.module}.{alias.name}"
                    )
    return module_aliases, symbol_aliases


def _resolve_call_target(
    func: ast.expr,
    module_aliases: dict[str, str],
    symbol_aliases: dict[str, str],
) -> str | None:
    if isinstance(func, ast.Name):
        return symbol_aliases.get(func.id)
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        module = module_aliases.get(func.value.id, func.value.id)
        return f"{module}.{func.attr}"
    return None


def _find_unsafe_constructs(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    module_aliases, symbol_aliases = _module_aliases(tree)
    findings: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        target = _resolve_call_target(func, module_aliases, symbol_aliases)
        if isinstance(func, ast.Name):
            if func.id in {"eval", "exec"}:
                findings.append((node.lineno, f"{func.id}()"))
            elif (
                target is None
                and func.id
                in {
                    "run",
                    "Popen",
                    "call",
                    "check_call",
                    "check_output",
                }
                and _is_truthy(_keyword(node, "shell"))
            ):
                findings.append((node.lineno, f"{func.id}(shell=True)"))
        if target is None:
            continue
        module, _, attr = target.partition(".")
        if module == "builtins" and attr in {"eval", "exec"}:
            findings.append((node.lineno, f"builtins.{attr}()"))
        elif module == "pickle" and attr in {"load", "loads"}:
            findings.append((node.lineno, f"pickle.{attr}()"))
        elif module == "yaml" and attr == "load":
            loader = _keyword(node, "Loader")
            if loader is None and len(node.args) > 1:
                loader = node.args[1]
            if not _is_safe_yaml_loader(loader):
                findings.append((node.lineno, "yaml.load()"))
        elif module == "yaml" and attr in {"unsafe_load", "full_load"}:
            findings.append((node.lineno, f"yaml.{attr}()"))
        elif module == "os" and attr in {"system", "popen"}:
            findings.append((node.lineno, f"os.{attr}()"))
        elif module == "asyncio" and attr == "create_subprocess_shell":
            findings.append((node.lineno, "asyncio.create_subprocess_shell()"))
        elif module == "subprocess" and attr == "getoutput":
            findings.append((node.lineno, "subprocess.getoutput()"))
        elif module == "marshal" and attr == "loads":
            findings.append((node.lineno, "marshal.loads()"))
        elif module == "subprocess" and _is_truthy(_keyword(node, "shell")):
            findings.append((node.lineno, f"subprocess.{attr}(shell=True)"))
    return findings


def test_application_code_has_no_unsafe_constructs() -> None:
    unexpected: list[str] = []
    for path in _iter_application_sources():
        relative = path.relative_to(ROOT).as_posix()
        for lineno, kind in _find_unsafe_constructs(path):
            unexpected.append(f"{relative}:{lineno} {kind}")
    assert unexpected == [], (
        "unsafe dynamic execution, unsafe deserialization, or shell execution "
        "is banned in application code:\n" + "\n".join(unexpected)
    )


@pytest.mark.parametrize(
    "snippet, expected",
    [
        ("eval('1 + 1')\n", "eval()"),
        ("exec('x = 1')\n", "exec()"),
        ("import pickle\npickle.loads(b'')\n", "pickle.loads()"),
        ("import pickle\npickle.load(open('x', 'rb'))\n", "pickle.load()"),
        ("import yaml\nyaml.load('a: 1')\n", "yaml.load()"),
        (
            "import yaml\nyaml.load('a: 1', Loader=yaml.FullLoader)\n",
            "yaml.load()",
        ),
        (
            "import subprocess\nsubprocess.run(['ls'], shell=True)\n",
            "subprocess.run(shell=True)",
        ),
        (
            "import subprocess\nsubprocess.Popen('ls', shell=True)\n",
            "subprocess.Popen(shell=True)",
        ),
        ("import os\nos.system('id')\n", "os.system()"),
        ("import os as o\no.popen('id')\n", "os.popen()"),
        ("import yaml\nyaml.unsafe_load('a: 1')\n", "yaml.unsafe_load()"),
        ("import yaml as y\ny.full_load('a: 1')\n", "yaml.full_load()"),
        (
            "import asyncio\nasyncio.create_subprocess_shell('ls')\n",
            "asyncio.create_subprocess_shell()",
        ),
        ("import subprocess\nsubprocess.getoutput('ls')\n", "subprocess.getoutput()"),
        ("import marshal\nmarshal.loads(b'')\n", "marshal.loads()"),
        (
            "import subprocess as sp\nsp.run(['ls'], shell=1)\n",
            "subprocess.run(shell=True)",
        ),
        (
            "import builtins as b\nb.eval('1 + 1')\n",
            "builtins.eval()",
        ),
    ],
)
def test_unsafe_construct_detector_catches_vulnerable_snippets(
    tmp_path: Path, snippet: str, expected: str
) -> None:
    path = tmp_path / "sample.py"
    path.write_text(snippet, encoding="utf-8")
    assert expected in [kind for _, kind in _find_unsafe_constructs(path)]


def test_unsafe_construct_detector_allows_safe_loader_and_non_shell_calls(
    tmp_path: Path,
) -> None:
    path = tmp_path / "safe.py"
    path.write_text(
        "import subprocess\n"
        "import yaml\n"
        "yaml.load('a: 1', Loader=yaml.SafeLoader)\n"
        "yaml.load('a: 1', yaml.CSafeLoader)\n"
        "yaml.safe_load('a: 1')\n"
        "subprocess.run(['ls'], shell=False)\n"
        "cursor.execute('SELECT 1')\n",
        encoding="utf-8",
    )
    assert _find_unsafe_constructs(path) == []


# ---------------------------------------------------------------------------
# 2. Raw SQL guard detector coverage.
# ---------------------------------------------------------------------------


def _load_raw_sql_detector():
    path = Path(__file__).with_name("test_raw_sql_guard.py")
    spec = importlib.util.spec_from_file_location("_raw_sql_guard_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._find_raw_sql


@pytest.mark.parametrize(
    "source, expected",
    [
        (
            'from sqlalchemy import text\nvalue = text("SELECT 1")\n',
            (2, "text()"),
        ),
        (
            'from sqlalchemy import literal_column\nvalue = literal_column("x")\n',
            (2, "literal_column()"),
        ),
        (
            'connection.exec_driver_sql("SELECT 1")\n',
            (1, "exec_driver_sql()"),
        ),
        (
            'connection.execute("SELECT 1")\n',
            (1, "execute(str)"),
        ),
        (
            'connection.execute(f"SELECT {value}")\n',
            (1, "execute(f-string)"),
        ),
        (
            'connection.execute("SELECT " + value)\n',
            (1, "execute(concat)"),
        ),
        (
            'connection.execute("SELECT %s" % value)\n',
            (1, "execute(%)"),
        ),
        (
            'connection.execute("SELECT {}".format(value))\n',
            (1, "execute(.format())"),
        ),
    ],
)
def test_raw_sql_guard_detects_all_banned_forms(
    tmp_path: Path, source: str, expected: tuple[int, str]
) -> None:
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    find_raw_sql = _load_raw_sql_detector()
    assert expected in find_raw_sql(path)


# ---------------------------------------------------------------------------
# 3. Auth negative boundaries.
# ---------------------------------------------------------------------------


class _Authenticator:
    """Synthetic WebAuthn device: private key never enters the application."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.id = secrets.token_bytes(32)
        self.counter = 0

    def respond(self, options, *, register=False, origin=ORIGIN, counter=None):
        public = options["publicKey"]
        client = json.dumps(
            {
                "type": "webauthn.create" if register else "webauthn.get",
                "challenge": public["challenge"],
                "origin": origin,
            }
        ).encode()
        if counter is None:
            self.counter += 1
            used_counter = self.counter
        else:
            used_counter = counter
            self.counter = max(self.counter, counter)
        flags = AuthenticatorData.FLAG.UP | AuthenticatorData.FLAG.UV
        if register:
            flags |= AuthenticatorData.FLAG.AT
        credential = (
            AttestedCredentialData.create(
                bytes(16), self.id, ES256.from_cryptography_key(self.key.public_key())
            )
            if register
            else b""
        )
        data = AuthenticatorData.create(
            hashlib.sha256(b"testserver").digest(),
            AuthenticatorData.FLAG(flags),
            used_counter,
            credential,
        )
        response = {"clientDataJSON": websafe_encode(client)}
        if register:
            response["attestationObject"] = websafe_encode(
                AttestationObject(
                    cbor.encode({"fmt": "none", "attStmt": {}, "authData": bytes(data)})
                )
            )
        else:
            response["authenticatorData"] = websafe_encode(bytes(data))
            response["signature"] = websafe_encode(
                self.key.sign(
                    bytes(data) + hashlib.sha256(client).digest(),
                    ec.ECDSA(hashes.SHA256()),
                )
            )
        return {
            "id": websafe_encode(self.id),
            "rawId": websafe_encode(self.id),
            "type": "public-key",
            "response": response,
        }


def _post(client: TestClient, action: str, body: dict | None = None):
    csrf = client.cookies.get("__Host-pda-csrf", "")
    return client.post(
        f"/api/v1/auth/{action}",
        json=body or {},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
    )


def _fixture() -> tuple[FastAPI, MemoryNormalizedAuthStore, str]:
    store = MemoryNormalizedAuthStore()
    app = create_app(origin=ORIGIN)
    service = install_auth(app, AuthSettings(origin=ORIGIN, attempt_limit=100), store)
    token = secrets.token_urlsafe(32)
    asyncio.run(service.bootstrap(token, time.time() + 600))
    return app, store, token


def _complete(client: TestClient, options, device: _Authenticator, *, register=False):
    return _post(
        client,
        "complete",
        {"credential": device.respond(options, register=register)},
    )


def _setup(client: TestClient, token: str, device: _Authenticator):
    options = _post(client, "setup-options", {"token": token})
    assert options.status_code == 200
    return _complete(client, options.json(), device, register=True)


def test_forged_or_tampered_session_cookie_is_rejected() -> None:
    app, _, token = _fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert _setup(client, token, _Authenticator()).status_code == 200
        valid = client.cookies.get("__Host-pda-session")
        assert valid
        tampered = valid[:-1] + ("A" if valid[-1] != "A" else "B")

        client.cookies.clear()
        client.cookies.set("__Host-pda-session", tampered)
        assert client.get("/api/v1/messages").status_code == 401
        assert client.get("/api/v1/auth/status").json()["authenticated"] is False

        client.cookies.clear()
        client.cookies.set("__Host-pda-session", "forged-session-token")
        assert client.get("/api/v1/messages").status_code == 401
        assert client.get("/api/v1/auth/status").json()["authenticated"] is False


def test_state_changing_auth_and_api_posts_require_exact_origin() -> None:
    app, store, token = _fixture()

    def assert_origin_rejected(response) -> None:
        assert response.status_code == 403
        assert store.audit_records[-1].error_code == "origin_rejected"

    with TestClient(app, base_url=ORIGIN) as client:
        missing_origin = client.post(
            "/api/v1/auth/login-options",
            json={},
            headers={"X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "")},
        )
        assert_origin_rejected(missing_origin)

        mismatched_origin = client.post(
            "/api/v1/auth/login-options",
            json={},
            headers={"Origin": "https://evil.test"},
        )
        assert_origin_rejected(mismatched_origin)

        assert _setup(client, token, _Authenticator()).status_code == 200
        csrf = client.cookies.get("__Host-pda-csrf", "")
        assert_origin_rejected(
            client.post(
                "/api/v1/turns",
                json={"text": "hi"},
                headers={"X-CSRF-Token": csrf},
            )
        )
        assert_origin_rejected(
            client.post(
                "/api/v1/turns",
                json={"text": "hi"},
                headers={"Origin": "https://evil.test", "X-CSRF-Token": csrf},
            )
        )


def test_csrf_cookie_flags_and_header_enforcement() -> None:
    app, _, token = _fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        options = _post(client, "setup-options", {"token": token})
        assert options.status_code == 200
        response = _complete(client, options.json(), _Authenticator(), register=True)
        assert response.status_code == 200
        cookies = response.headers.get_list("set-cookie")
        csrf_cookie = next(
            cookie for cookie in cookies if cookie.startswith("__Host-pda-csrf=")
        )
        lowered = csrf_cookie.lower()
        assert "secure" in lowered
        assert "samesite=strict" in lowered
        assert "path=/" in lowered

        # Missing CSRF header on an authenticated POST is rejected.
        assert (
            client.post(
                "/api/v1/auth/sessions",
                json={},
                headers={"Origin": ORIGIN},
            ).status_code
            == 403
        )
        # Mismatched CSRF header is rejected.
        assert (
            client.post(
                "/api/v1/auth/sessions",
                json={},
                headers={"Origin": ORIGIN, "X-CSRF-Token": "wrong-token"},
            ).status_code
            == 403
        )
        # Supplying the token under the wrong header name is rejected.
        csrf = client.cookies.get("__Host-pda-csrf", "")
        assert (
            client.post(
                "/api/v1/auth/sessions",
                json={},
                headers={"Origin": ORIGIN, "X-PDA-CSRF": csrf},
            ).status_code
            == 403
        )
        # Sanity check: the matching header succeeds.
        assert _post(client, "sessions").status_code == 200


def test_consumed_webauthn_challenge_replay_is_rejected() -> None:
    app, _, token = _fixture()
    device = _Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert _setup(client, token, device).status_code == 200
        assert _post(client, "logout").status_code == 200

        options = _post(client, "login-options")
        assert options.status_code == 200
        flow = client.cookies.get("__Host-pda-ceremony")
        assert flow
        credential = device.respond(options.json())
        body = {"credential": credential}
        assert _post(client, "complete", body).status_code == 200

        # Re-sign the consumed challenge with a higher signature counter so only
        # challenge consumption can reject the replay.
        replay = device.respond(options.json(), counter=device.counter + 1)
        client.cookies.set("__Host-pda-ceremony", flow)
        assert _post(client, "complete", {"credential": replay}).status_code == 401


# ---------------------------------------------------------------------------
# 4. Attachment ZIP/PDF negative boundaries.
# ---------------------------------------------------------------------------


def _zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _pdf_bytes(*, page_extra: str = "") -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R "
            + page_extra.encode()
            + b" /Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        b"<< /Length 44 >>\nstream\nBT /F1 12 Tf 10 100 Td (hello pdf) Tj ET\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def test_attachment_rejects_zip_bomb_traversal_and_magic_mismatch() -> None:
    traversal = _zip_bytes(
        {
            "[Content_Types].xml": "<Types/>",
            "word/document.xml": "<doc/>",
            "../escape.txt": "x",
        }
    )
    with pytest.raises(AttachmentError) as caught:
        parse_attachment(traversal, "a.docx", DOCX_MIME)
    assert caught.value.code == "archive_unsafe"

    bomb = _zip_bytes(
        {
            "[Content_Types].xml": "<Types/>",
            "word/document.xml": "<doc/>" + "a" * 50_000,
        }
    )
    with pytest.raises(AttachmentError) as caught:
        parse_attachment(
            bomb,
            "a.docx",
            DOCX_MIME,
            AttachmentLimits(max_zip_uncompressed_bytes=1024),
        )
    assert caught.value.code == "archive_bomb"
    with pytest.raises(AttachmentError) as caught:
        parse_attachment(
            bomb,
            "a.docx",
            DOCX_MIME,
            AttachmentLimits(max_compression_ratio=2),
        )
    assert caught.value.code == "archive_bomb"

    with pytest.raises(AttachmentError) as caught:
        parse_attachment(b"plain text pretending to be a png", "photo.png", "image/png")
    assert caught.value.code == "type_mismatch"

    with pytest.raises(AttachmentError) as caught:
        parse_attachment(b"data", "file.xyz", "text/plain")
    assert caught.value.code == "unsupported_type"


def test_attachment_rejects_pdf_active_content_page_limit_and_malformed() -> None:
    from pypdf import PdfWriter

    launch = _pdf_bytes(
        page_extra=(
            "/Annots [<< /Type /Annot /Subtype /Link /Rect [0 0 100 100] "
            "/A << /S /Launch /F (cmd.exe) >> >>]"
        )
    )
    with pytest.raises(AttachmentError) as caught:
        parse_attachment(launch, "launch.pdf", "application/pdf")
    assert caught.value.code == "active_content"

    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=100, height=100)
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(AttachmentError) as caught:
        parse_attachment(
            buffer.getvalue(),
            "many.pdf",
            "application/pdf",
            AttachmentLimits(max_pdf_pages=2),
        )
    assert caught.value.code == "too_large"
    assert caught.value.status == 413

    with pytest.raises(AttachmentError) as caught:
        parse_attachment(
            b"%PDF-1.4\nthis is not a valid pdf",
            "broken.pdf",
            "application/pdf",
        )
    assert caught.value.code == "parse_failed"


# ---------------------------------------------------------------------------
# 5. Widget sandbox negative escape attempts.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "probe",
    [
        "{{ cycler.__init__.__globals__.os.popen('echo pwned').read() }}",
        "{{ joiner.__init__.__globals__.os.popen('echo pwned').read() }}",
        "{{ lipsum.__globals__.os.popen('echo pwned').read() }}",
        "{{ namespace.__init__.__globals__.os.popen('echo pwned').read() }}",
        "{{ ''|attr('__class__') }}",
        "{{ ''.__class__.__mro__ }}",
    ],
)
def test_widget_sandbox_blocks_globals_escape_probes(probe: str) -> None:
    with pytest.raises(WidgetRenderError) as caught:
        render_template(probe, {})
    assert caught.value.code in {"render_failed", "template_unsafe"}
