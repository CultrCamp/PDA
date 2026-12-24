from datetime import UTC, datetime
from uuid import uuid4

from pda_api import main
from pda_persistence.chat import Conversation


def test_reload_entrypoint_never_loads_a_test_server(tmp_path, monkeypatch):
    root = tmp_path
    marker = root / "deploy" / ".smoke-preview.local"
    marker.parent.mkdir()
    marker.touch()
    fixture = root / "tests" / "local_chat_preview.py"
    fixture.parent.mkdir()
    fixture.write_text("raise AssertionError('test server loaded by runtime')")
    monkeypatch.setattr(main, "__file__", str(root / "apps/api/src/pda_api/main.py"))
    monkeypatch.setattr("sys.argv", ["uvicorn", "pda_api.main:app", "--reload"])
    config = root / "auth-config.json"
    config.write_text("raise AssertionError('PDA_AUTH_CONFIG must be ignored')")
    monkeypatch.setenv("PDA_AUTH_CONFIG", str(config))
    app = main._app_for_process()
    assert not any(
        getattr(route, "path", "") == "/api/v1/mock-login" for route in app.routes
    )


def test_conversation_does_not_expose_a_test_mode():
    conversation = Conversation(
        id=uuid4(),
        persona_id=uuid4(),
        persona_name="Main",
        created_at=datetime.now(UTC),
        version=1,
    )
    assert "mock" not in conversation.model_dump_json().lower()
