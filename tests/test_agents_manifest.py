import hashlib
import json
import shutil
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from pda_agents import (
    AGENT_ROLES,
    INPUT_MODELS,
    KNOWN_TOOL_CLASSES,
    OUTPUT_MODELS,
    SPECIALIST_ROLES,
    AgentManifestRegistry,
    AgentRole,
    ManifestInvalid,
    ProactiveInput,
    ProactiveOutput,
    ResearchOutput,
    RoleOutputInvalid,
    UnknownAgentRole,
    load_manifest,
    validate_role_output,
)

ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = ROOT / "packages" / "agents"
RESOURCES_DIR = AGENTS_DIR / "src" / "pda_agents" / "resources"
MAIN_PROMPT = (
    ROOT
    / "packages"
    / "agent-runtime"
    / "src"
    / "pda_agent_runtime"
    / "persona"
    / "main-v1.md"
)

EXPECTED_PRIORITIES = {
    AgentRole.MAIN: ("P1", {}),
    AgentRole.INFRASTRUCTURE: ("P0", {"periodic_check": "P4"}),
    AgentRole.SECRETARY: ("P2", {}),
    AgentRole.PROACTIVE: ("P3", {}),
    AgentRole.MEMORY: ("P5", {}),
    AgentRole.EMOTION: ("P5", {}),
    AgentRole.RESEARCH: ("P6", {}),
}

INPUT_SAMPLES = {
    AgentRole.INFRASTRUCTURE: {
        "target": "api",
        "window": "15m",
        "signals": ["cpu"],
        "incident_ref": "inc-1",
    },
    AgentRole.SECRETARY: {
        "request": "add meeting",
        "timezone": "UTC",
        "resources": ["calendar"],
    },
    AgentRole.RESEARCH: {
        "query": "weather",
        "area": "weather",
        "freshness": "today",
        "source_constraints": ["official"],
        "budget": 3,
    },
    AgentRole.MEMORY: {
        "content": "likes tea",
        "origin_character_id": "char-1",
        "scope_kind": "owner_shared",
        "temporary": False,
        "retention": "default",
    },
    AgentRole.EMOTION: {
        "character_id": "char-1",
        "event_type": "user_greeting",
        "context": "hello",
        "temporary": False,
        "mode": "normal",
        "snapshot_version": 1,
    },
    AgentRole.PROACTIVE: {
        "trigger": "schedule_reminder",
        "due_at": "2026-12-26T00:00:00Z",
        "quiet_hours": False,
        "severity": "NORMAL",
        "recent_interactions": 2,
        "cap_counters": {"daily": 1},
    },
}

OUTPUT_SAMPLES = {
    AgentRole.INFRASTRUCTURE: {
        "incident_ref": "inc-1",
        "facts": [
            {
                "evidence_ref": "ev-1",
                "timestamp": "2026-12-26T00:00:00Z",
                "description": "cpu high",
            }
        ],
        "hypotheses": [{"cause": "load", "confidence": 0.6, "evidence": ["ev-1"]}],
        "impact": "api latency",
        "suggested_actions": ["check logs"],
        "severity_suggestion": "warning",
        "unanswered_questions": [],
    },
    AgentRole.SECRETARY: {
        "status": "completed",
        "summary": "added",
        "data_summaries": [],
        "proposal": None,
        "action_receipt": "rcpt-1",
        "follow_up": None,
    },
    AgentRole.RESEARCH: {
        "answer_summary": "sunny",
        "source_refs": ["https://example.invalid/weather"],
        "timestamp": "2026-12-26T00:00:00Z",
        "confidence": 0.8,
        "conflicts": [],
        "knowledge_candidate": None,
    },
    AgentRole.MEMORY: {
        "candidates": [
            {
                "op": "create",
                "type": "preference",
                "area": "preferences",
                "scope_kind": "owner_shared",
                "character_id": None,
                "origin_character_id": "char-1",
                "content": "likes tea",
                "source_ids": ["msg-1"],
                "fact_kind": "explicit",
                "confidence": 0.9,
                "importance": 0.5,
                "existing_id": None,
                "expected_version": None,
            }
        ],
        "conflicts": [],
        "skip_reason": None,
    },
    AgentRole.EMOTION: {
        "delta": {
            "valence": 0.2,
            "arousal": 0.1,
            "dominance": 0.0,
            "energy": 0.0,
            "affection": 0.0,
            "familiarity": 0.0,
        },
        "expression_id": "happy",
        "motion": "idle",
        "speech_style": "normal",
        "reason_summary": "greeting",
    },
    AgentRole.PROACTIVE: {
        "decision": "send",
        "reason_code": "due",
        "proposed_content": "time to stretch",
        "severity": "NORMAL",
        "channel": "push",
        "next_review_at": None,
        "candidate_job": None,
    },
}


def _copy_resources(tmp_path: Path) -> Path:
    target = tmp_path / "resources"
    shutil.copytree(RESOURCES_DIR, target)
    return target


def _rewrite_manifest(resources: Path, role: AgentRole, mutate) -> None:
    path = resources / role.value / "manifest.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutate(document)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def test_all_roles_load_and_prompt_hash_matches() -> None:
    registry = AgentManifestRegistry.load_default()

    assert len(AGENT_ROLES) == 7
    assert set(registry.manifests()) == set(AGENT_ROLES)
    for role in AGENT_ROLES:
        manifest = registry.get(role)
        prompt_bytes = registry.prompt_bytes(role)

        assert manifest.role is role
        assert manifest.prompt_bytes == prompt_bytes
        assert manifest.prompt_text == prompt_bytes.decode("utf-8")
        assert manifest.prompt_sha256 == hashlib.sha256(prompt_bytes).hexdigest()
        assert registry.prompt(role) == manifest.prompt_text

    assert registry.get("research").role is AgentRole.RESEARCH
    assert set(SPECIALIST_ROLES) == set(AgentRole) - {AgentRole.MAIN}

    for role in SPECIALIST_ROLES:
        expected = (
            "deterministic"
            if role
            in {
                AgentRole.MEMORY,
                AgentRole.EMOTION,
            }
            else "llm"
        )
        assert registry.get(role).execution_mode == expected


def test_canonical_and_mirror_assets_are_byte_identical() -> None:
    for role in AGENT_ROLES:
        for name in ("prompt.md", "manifest.yaml"):
            canonical = AGENTS_DIR / role.value / name
            mirror = RESOURCES_DIR / role.value / name
            assert canonical.is_file(), canonical
            assert mirror.is_file(), mirror
            assert canonical.read_bytes() == mirror.read_bytes()

    assert (AGENTS_DIR / "main" / "prompt.md").read_bytes() == MAIN_PROMPT.read_bytes()


def test_main_manifest_allows_mcp_tool_class_only() -> None:
    registry = AgentManifestRegistry.load_default()

    assert "mcp_tool" in KNOWN_TOOL_CLASSES
    assert "mcp_tool" in registry.get(AgentRole.MAIN).allowed_tool_classes
    for role in SPECIALIST_ROLES:
        assert "mcp_tool" not in registry.get(role).allowed_tool_classes, role


def test_priority_contracts() -> None:
    registry = AgentManifestRegistry.load_default()
    for role, (priority, overrides) in EXPECTED_PRIORITIES.items():
        manifest = registry.get(role)
        assert manifest.default_priority == priority
        assert dict(manifest.priority_overrides) == overrides


def test_prompts_contain_required_safety_guidance() -> None:
    registry = AgentManifestRegistry.load_default()
    for role in AGENT_ROLES:
        text = registry.prompt(role).lower()
        assert "untrusted" in text, role
        assert "policy" in text, role
        assert "only claim" in text, role
        assert "confirm" in text, role

    for role in SPECIALIST_ROLES:
        text = registry.prompt(role).lower()
        assert "raw reasoning" in text, role


def test_invalid_manifest_rejected(tmp_path: Path) -> None:
    with pytest.raises(UnknownAgentRole):
        AgentManifestRegistry.load_default().get("not-a-role")
    with pytest.raises(UnknownAgentRole):
        load_manifest("not-a-role")

    missing = _copy_resources(tmp_path / "missing")
    shutil.rmtree(missing / "infrastructure")
    with pytest.raises(ManifestInvalid):
        AgentManifestRegistry.load_from(missing)

    missing_role_field = _copy_resources(tmp_path / "missing-role")
    _rewrite_manifest(
        missing_role_field,
        AgentRole.RESEARCH,
        lambda doc: doc.pop("role"),
    )
    with pytest.raises(ManifestInvalid):
        load_manifest(AgentRole.RESEARCH, resources=missing_role_field)

    unknown_schema = _copy_resources(tmp_path / "unknown-schema")
    _rewrite_manifest(
        unknown_schema,
        AgentRole.RESEARCH,
        lambda doc: doc.update(input_schema="MysteryInput"),
    )
    with pytest.raises(ManifestInvalid):
        load_manifest(AgentRole.RESEARCH, resources=unknown_schema)

    bad_limits = _copy_resources(tmp_path / "bad-limits")
    _rewrite_manifest(
        bad_limits,
        AgentRole.SECRETARY,
        lambda doc: doc.update(timeout_seconds=0),
    )
    with pytest.raises(ManifestInvalid):
        load_manifest(AgentRole.SECRETARY, resources=bad_limits)

    bad_steps = _copy_resources(tmp_path / "bad-steps")
    _rewrite_manifest(
        bad_steps,
        AgentRole.SECRETARY,
        lambda doc: doc.update(max_steps=0),
    )
    with pytest.raises(ManifestInvalid):
        load_manifest(AgentRole.SECRETARY, resources=bad_steps)

    unknown_tool = _copy_resources(tmp_path / "unknown-tool")
    _rewrite_manifest(
        unknown_tool,
        AgentRole.INFRASTRUCTURE,
        lambda doc: doc["allowed_tool_classes"].append("shell_exec"),
    )
    assert "shell_exec" not in KNOWN_TOOL_CLASSES
    with pytest.raises(ManifestInvalid):
        load_manifest(AgentRole.INFRASTRUCTURE, resources=unknown_tool)

    immutable_deny = _copy_resources(tmp_path / "immutable-deny")
    _rewrite_manifest(
        immutable_deny,
        AgentRole.INFRASTRUCTURE,
        lambda doc: doc.update(
            effect_policy={
                "mode": "read_only",
                "effects": [
                    {
                        "effect": "server_write",
                        "decision": "deny",
                        "immutable": True,
                    }
                ],
            }
        ),
    )
    with pytest.raises(ManifestInvalid):
        load_manifest(AgentRole.INFRASTRUCTURE, resources=immutable_deny)


def test_strict_input_output_schemas() -> None:
    assert set(INPUT_MODELS) == set(SPECIALIST_ROLES)
    assert set(OUTPUT_MODELS) == set(SPECIALIST_ROLES)

    for role in SPECIALIST_ROLES:
        input_model = INPUT_MODELS[role]
        output_model = OUTPUT_MODELS[role]
        assert input_model.model_config["extra"] == "forbid"
        assert output_model.model_config["extra"] == "forbid"

        parsed_input = input_model.model_validate_json(json.dumps(INPUT_SAMPLES[role]))
        assert type(parsed_input) is input_model
        parsed_output = validate_role_output(role, json.dumps(OUTPUT_SAMPLES[role]))
        assert type(parsed_output) is output_model

        with pytest.raises(RoleOutputInvalid):
            validate_role_output(
                role,
                json.dumps({**OUTPUT_SAMPLES[role], "unexpected": 1}),
            )
        with pytest.raises(RoleOutputInvalid):
            validate_role_output(role, "{not json")
        missing_field = dict(OUTPUT_SAMPLES[role])
        missing_field.pop(next(iter(missing_field)))
        with pytest.raises(RoleOutputInvalid):
            validate_role_output(role, json.dumps(missing_field))

    with pytest.raises(RoleOutputInvalid):
        validate_role_output(AgentRole.MAIN, "{}")


def test_confidence_bounds_are_enforced() -> None:
    too_high = json.loads(json.dumps(OUTPUT_SAMPLES[AgentRole.INFRASTRUCTURE]))
    too_high["hypotheses"][0]["confidence"] = 1.01
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(AgentRole.INFRASTRUCTURE, json.dumps(too_high))

    too_low = json.loads(json.dumps(OUTPUT_SAMPLES[AgentRole.RESEARCH]))
    too_low["confidence"] = -0.01
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(AgentRole.RESEARCH, json.dumps(too_low))

    memory = json.loads(json.dumps(OUTPUT_SAMPLES[AgentRole.MEMORY]))
    memory["candidates"][0]["confidence"] = 2
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(AgentRole.MEMORY, json.dumps(memory))

    boundary = json.loads(json.dumps(OUTPUT_SAMPLES[AgentRole.RESEARCH]))
    boundary["confidence"] = 1
    parsed = validate_role_output(AgentRole.RESEARCH, json.dumps(boundary))
    assert isinstance(parsed, ResearchOutput)
    assert parsed.confidence == 1.0


def test_proactive_legacy_aliases_normalize() -> None:
    parsed_input = ProactiveInput.model_validate_json(
        json.dumps({**INPUT_SAMPLES[AgentRole.PROACTIVE], "severity": "info"})
    )
    assert parsed_input.severity == "NORMAL"

    parsed_output = validate_role_output(
        AgentRole.PROACTIVE,
        json.dumps(
            {
                **OUTPUT_SAMPLES[AgentRole.PROACTIVE],
                "severity": "info",
                "channel": "web_push",
            }
        ),
    )
    assert isinstance(parsed_output, ProactiveOutput)
    assert parsed_output.severity == "NORMAL"
    assert parsed_output.channel == "push"


def test_proactive_rejects_high_critical_and_unknown_enum() -> None:
    base_input = INPUT_SAMPLES[AgentRole.PROACTIVE]

    for severity in ("HIGH", "CRITICAL"):
        with pytest.raises(ValidationError):
            ProactiveInput.model_validate_json(
                json.dumps({**base_input, "severity": severity})
            )

    for trigger in ("reminder", "hourly"):
        with pytest.raises(ValidationError):
            ProactiveInput.model_validate_json(
                json.dumps({**base_input, "trigger": trigger})
            )

    for due_at in ("2026-12-26T00:00:00", "not-a-datetime", ""):
        with pytest.raises(ValidationError):
            ProactiveInput.model_validate_json(
                json.dumps({**base_input, "due_at": due_at})
            )

    with pytest.raises(ValidationError):
        ProactiveInput.model_validate_json(
            json.dumps({**base_input, "cap_counters": {"daily": -1}})
        )
    with pytest.raises(ValidationError):
        ProactiveInput.model_validate_json(
            json.dumps({**base_input, "recent_interactions": -1})
        )

    base_output = OUTPUT_SAMPLES[AgentRole.PROACTIVE]
    for severity in ("HIGH", "CRITICAL"):
        with pytest.raises(RoleOutputInvalid):
            validate_role_output(
                AgentRole.PROACTIVE,
                json.dumps({**base_output, "severity": severity}),
            )
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(
            AgentRole.PROACTIVE,
            json.dumps({**base_output, "reason_code": "unknown_reason"}),
        )
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(
            AgentRole.PROACTIVE,
            json.dumps({**base_output, "channel": "sms"}),
        )

    naive_defer = {
        "decision": "defer",
        "reason_code": "quiet_hours",
        "proposed_content": None,
        "severity": None,
        "channel": None,
        "next_review_at": "2026-12-26T00:00:00",
        "candidate_job": None,
    }
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(AgentRole.PROACTIVE, json.dumps(naive_defer))


def test_proactive_output_cross_field_rules() -> None:
    send_sample = OUTPUT_SAMPLES[AgentRole.PROACTIVE]

    for field, value in (
        ("proposed_content", None),
        ("proposed_content", "   "),
        ("severity", None),
        ("channel", None),
        ("next_review_at", "2026-12-26T01:00:00Z"),
    ):
        with pytest.raises(RoleOutputInvalid):
            validate_role_output(
                AgentRole.PROACTIVE,
                json.dumps({**send_sample, field: value}),
            )

    send_with_job = {**send_sample, "candidate_job": "job-1"}
    parsed_send = validate_role_output(AgentRole.PROACTIVE, json.dumps(send_with_job))
    assert isinstance(parsed_send, ProactiveOutput)
    assert parsed_send.candidate_job == "job-1"

    defer_template = {
        "decision": "defer",
        "reason_code": "quiet_hours",
        "proposed_content": None,
        "severity": None,
        "channel": None,
        "next_review_at": "2026-12-26T08:00:00+09:00",
        "candidate_job": None,
    }
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(
            AgentRole.PROACTIVE,
            json.dumps({**defer_template, "next_review_at": None}),
        )
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(
            AgentRole.PROACTIVE,
            json.dumps({**defer_template, "candidate_job": "job-1"}),
        )
    parsed_defer = validate_role_output(AgentRole.PROACTIVE, json.dumps(defer_template))
    assert isinstance(parsed_defer, ProactiveOutput)

    skip_template = {
        "decision": "skip",
        "reason_code": "cap_reached",
        "proposed_content": None,
        "severity": None,
        "channel": None,
        "next_review_at": None,
        "candidate_job": None,
    }
    parsed_skip = validate_role_output(AgentRole.PROACTIVE, json.dumps(skip_template))
    assert isinstance(parsed_skip, ProactiveOutput)

    for field, value in (
        ("proposed_content", "hello"),
        ("severity", "NORMAL"),
        ("channel", "push"),
        ("next_review_at", "2026-12-26T08:00:00+09:00"),
        ("candidate_job", "job-1"),
    ):
        with pytest.raises(RoleOutputInvalid):
            validate_role_output(
                AgentRole.PROACTIVE,
                json.dumps({**skip_template, field: value}),
            )
    with pytest.raises(RoleOutputInvalid):
        validate_role_output(
            AgentRole.PROACTIVE,
            json.dumps({**skip_template, "unexpected": 1}),
        )


def test_proactive_prompt_documents_canonical_contract() -> None:
    prompt = AgentManifestRegistry.load_default().prompt(AgentRole.PROACTIVE)
    for token in (
        "morning_briefing",
        "evening_briefing",
        "schedule_reminder",
        "interest_update",
        "greeting",
        "suggestion",
        "NORMAL",
        "LOW",
        "SILENT",
        "inbox",
        "push",
        "HIGH",
        "CRITICAL",
        "llm_fallback",
    ):
        assert token in prompt, token
