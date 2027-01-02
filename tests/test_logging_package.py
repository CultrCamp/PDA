"""Scaffold checks for the stdlib-only pda_logging package (LOG-01)."""

from __future__ import annotations

import ast
import importlib
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "packages" / "logging"
PACKAGE_SRC = PACKAGE_DIR / "src" / "pda_logging"
FORBIDDEN_IMPORTS = {
    "pda_persistence",
    "pda_security",
    "pda_agent_runtime",
    "pda_api",
    "pda_worker",
}
ALLOWED_TOP_LEVEL = sys.stdlib_module_names | {"pda_logging", "__future__"}


def _load_pyproject(path: Path) -> dict[str, object]:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _package_sources() -> list[Path]:
    return sorted(
        path
        for path in PACKAGE_SRC.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def test_logging_package_imports_and_ships_py_typed() -> None:
    module = importlib.import_module("pda_logging")
    assert module.__all__ == [
        "AUDIT_BRIDGE_SOURCE",
        "AUDIT_DOMAINS",
        "AUDIT_TABLES",
        "CONTENT_SINK_FAILED_EVENT",
        "CONTENT_SINK_FAILED_REASON",
        "CONTENT_SINK_UNAVAILABLE_EVENT",
        "CONTENT_SINK_UNAVAILABLE_REASON",
        "DEBUG_LEVEL_NUM",
        "DEFAULT_BACKUP_COUNT",
        "DEFAULT_MAX_BYTES",
        "DEFAULT_QUEUE_MAXSIZE",
        "ENVELOPE_FIELD_ORDER",
        "ERROR_LEVEL_NUM",
        "EXCLUDED_CONTENT_FIELDS",
        "INFO_LEVEL_NUM",
        "METRICS",
        "SCHEMA_VERSION",
        "TRACE_LEVEL_NUM",
        "WARNING_LEVEL_NUM",
        "AuditCoordinator",
        "AuditReaderProtocol",
        "AuditReceipt",
        "AuditReconcileSummary",
        "AuditRecord",
        "AuditStoreProtocol",
        "BoundedAsyncSink",
        "ComponentLogger",
        "ConsoleFormatter",
        "ConsoleLayout",
        "ContentCaptureConfig",
        "ContentCapturePolicy",
        "ContentCategory",
        "ContentFileSink",
        "ContentSinkProtocol",
        "CounterHandle",
        "EventEnvelope",
        "GaugeHandle",
        "InMemoryReceiptStore",
        "JsonFormatter",
        "JsonlFileReceiptStore",
        "LogLevel",
        "LogSink",
        "LoggingAuditBridge",
        "LoggingAuditView",
        "LoggingAuditViewResult",
        "LoggingRuntime",
        "LoggingRuntimeConfig",
        "MetricsRegistry",
        "OperationalLogRingBuffer",
        "ReceiptStoreProtocol",
        "SafeFormatter",
        "SafeSink",
        "SummaryHandle",
        "TraceCarrier",
        "TransactionProtocol",
        "WebSocketKeepaliveFilter",
        "bind_trace",
        "child_span",
        "clear_trace",
        "configure_logging",
        "counter",
        "create_task_with_context",
        "current_bridge_depth",
        "emit",
        "emit_once",
        "format_utc_timestamp",
        "gauge",
        "get_logger",
        "get_trace",
        "get_trace_dict",
        "guard_audit_write",
        "install_websocket_keepalive_filter",
        "is_bridge_originated_event",
        "is_bridge_reentrant",
        "is_websocket_keepalive_or_ping_pong",
        "metric_names",
        "new_branch_id",
        "new_span_id",
        "new_trace_id",
        "normalize_level",
        "open_content_file_sink",
        "parse_level",
        "render_metrics",
        "reset_metrics",
        "reset_trace",
        "retry_span",
        "run_in_branch",
        "run_in_executor_with_context",
        "safe_label_value",
        "should_ignore_for_audit_write",
        "shutdown_logging",
        "spawn_branch",
        "start_trace",
        "summary",
        "to_thread_with_context",
        "trace_scope",
        "validate_utc_timestamp",
    ]
    for name in module.__all__:
        assert getattr(module, name) is not None, name
    assert (PACKAGE_SRC / "py.typed").is_file()


def test_logging_package_manifest_has_no_dependencies() -> None:
    data = _load_pyproject(PACKAGE_DIR / "pyproject.toml")
    project = data["project"]
    assert isinstance(project, dict)
    assert project["name"] == "pda-logging"
    assert project["version"] == "1.0.28"
    assert project["requires-python"] == ">=3.15,<3.16"
    assert project["dependencies"] == []
    build_system = data["build-system"]
    assert isinstance(build_system, dict)
    assert build_system["build-backend"] == "uv_build"


def test_logging_package_imports_only_stdlib() -> None:
    paths = _package_sources()
    assert paths
    violations: list[str] = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in FORBIDDEN_IMPORTS or top not in ALLOWED_TOP_LEVEL:
                        violations.append(
                            f"{path.relative_to(ROOT)}:{node.lineno}:{alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                if node.module is None:
                    continue
                top = node.module.split(".")[0]
                if top in FORBIDDEN_IMPORTS or top not in ALLOWED_TOP_LEVEL:
                    violations.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}:{node.module}"
                    )
    assert violations == []
