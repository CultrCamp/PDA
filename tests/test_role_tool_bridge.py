"""Role tool bridge: manifest scoping, child principal, policy wrapper, receipts."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID, uuid4

from pydantic import JsonValue

from pda_agent_runtime.specialist.tools import (
    MAX_TOOL_RESULT_BYTES,
    UNTRUSTED_TOOL_RESULT_PREFIX,
    RoleToolBridge,
    ToolCheckpoint,
    ToolReceipt,
    role_tool_alias,
)
from pda_agent_runtime.specialist.types import IntakeMetadata
from pda_agents import (
    AgentManifest,
    AgentManifestRegistry,
    AgentRole,
    EffectPolicySpec,
    EffectSpec,
)
from pda_persistence.integrations import IntegrationUnavailable
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import LLMToolCall
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Policy,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
    Trace,
    content_hash,
)


class _ValueArguments(ToolArguments):
    value: str = ""


def _registered(
    tool_id: str,
    effect: Effect,
    *,
    roles: frozenset[str] = frozenset({"secretary"}),
    resources: frozenset[str] = frozenset({"cal-1"}),
    enabled: bool = True,
    result: dict[str, JsonValue] | None = None,
) -> tuple[RegisteredTool, list[tuple[dict[str, object], Trace]]]:
    calls: list[tuple[dict[str, object], Trace]] = []

    async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, JsonValue]:
        calls.append((arguments.model_dump(), trace))
        return dict(result or {"ok": True, "visible": "hello", "secret": "top-secret"})

    return (
        RegisteredTool(
            ToolDefinition(
                tool_id=tool_id,
                effect=effect,
                argument_type=_ValueArguments,
                roles=roles,
                resources=resources,
                enabled=enabled,
            ),
            invoke,
            description="fixture tool",
        ),
        calls,
    )


class _SpyPolicy(Policy):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events

    def evaluate(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        self.events.append("policy")
        return super().evaluate(*args, **kwargs)

    async def evaluate_async(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        self.events.append("policy")
        return await super().evaluate_async(*args, **kwargs)


class _SpyService(ToolService):
    def __init__(self, *args, events: list[str], **kwargs) -> None:  # type: ignore[no-untyped-def]
        super().__init__(*args, **kwargs)
        self.events = events
        self.keys: list[UUID] = []

    async def prepare(self, reader, trace, tool_id, arguments, key):  # type: ignore[no-untyped-def]
        self.events.append("prepare")
        self.keys.append(key)
        return await super().prepare(reader, trace, tool_id, arguments, key)

    async def execute(self, reader, call_id, tool_id, arguments):  # type: ignore[no-untyped-def]
        self.events.append("execute")
        return await super().execute(reader, call_id, tool_id, arguments)


def _service(
    tools: list[RegisteredTool],
    *,
    events: list[str] | None = None,
) -> tuple[ToolService, MemoryToolStore]:
    store = MemoryToolStore()
    if events is None:
        return ToolService(store, ToolRegistry(tools)), store
    return (
        _SpyService(
            store, ToolRegistry(tools), policy=_SpyPolicy(events), events=events
        ),
        store,
    )


def _intake(
    role: AgentRole = AgentRole.SECRETARY,
    *,
    temporary: bool = False,
    owner_id: UUID | None = None,
) -> IntakeMetadata:
    return IntakeMetadata(
        owner_id=owner_id or uuid4(),
        job_id=uuid4(),
        trace_id=uuid4(),
        role=role,
        source="user",
        temporary=temporary,
        origin_character_id=uuid4(),
        bundle_version="bundle-v3",
        generation_id="gen-7",
    )


def _manifest(
    role: AgentRole = AgentRole.SECRETARY,
    *,
    effect_policy: EffectPolicySpec | None = None,
) -> AgentManifest:
    manifest = AgentManifestRegistry.load_default().get(role)
    if effect_policy is not None:
        return manifest.model_copy(update={"effect_policy": effect_policy})
    return manifest


def _call(
    alias: str, *, call_id: str = "call-1", arguments: str = '{"value":"x"}'
) -> LLMToolCall:
    return LLMToolCall(id=call_id, name=alias, arguments=arguments)


def test_bridge_exposes_intersection_of_manifest_policy_and_resource_rules() -> None:
    tools = [
        _registered("cal.read", Effect.CALENDAR_READ)[0],
        _registered("cal.write", Effect.CALENDAR_WRITE)[0],
        _registered("cal.server", Effect.SERVER_WRITE)[0],
        _registered("cal.disabled", Effect.CALENDAR_READ, enabled=False)[0],
        _registered(
            "cal.multi",
            Effect.CALENDAR_READ,
            resources=frozenset({"cal-1", "cal-2"}),
        )[0],
        _registered("web.search", Effect.WEB_SEARCH)[0],
        _registered("cal.owner", Effect.CALENDAR_READ, roles=frozenset({"owner"}))[0],
    ]
    service, _ = _service(tools)
    bridge = RoleToolBridge(
        service,
        _manifest(
            AgentRole.SECRETARY,
            effect_policy=EffectPolicySpec(
                mode="scoped_write",
                effects=(EffectSpec(effect="scoped_write", decision="allow"),),
            ),
        ),
        _intake(AgentRole.SECRETARY),
        tool_classes={
            "cal.read": "secretary_read",
            "cal.write": "secretary_write",
            "cal.server": "secretary_write",
            "cal.disabled": "secretary_read",
            "cal.multi": "secretary_read",
            "web.search": "research_read",
            "cal.owner": "secretary_read",
        },
    )

    names = {definition.name for definition in bridge.definitions}
    assert names == {
        role_tool_alias("cal.read"),
        role_tool_alias("cal.write"),
    }
    assert bridge.denied[role_tool_alias("cal.server")].code == "immutable_deny"
    assert bridge.denied[role_tool_alias("cal.disabled")].code == "tool_disabled"
    assert bridge.denied[role_tool_alias("cal.multi")].code == "resource_scope_denied"
    assert bridge.denied[role_tool_alias("web.search")].code == "tool_scope_denied"
    assert bridge.denied[role_tool_alias("cal.owner")].code == "tool_scope_denied"
    for definition in bridge.definitions:
        properties = definition.parameters.get("properties")
        assert isinstance(properties, dict)
        assert "resource_id" not in properties


def test_principal_role_is_fixed_to_child_role_without_parent_inheritance() -> None:
    owner = uuid4()
    parent = Principal(
        owner_id=owner,
        session_id=uuid4(),
        mode="enforce",
        authenticated=True,
        role="owner",
        source="user",
    )
    tools = [
        _registered("cal.read", Effect.CALENDAR_READ, roles=frozenset({"secretary"}))[
            0
        ],
        _registered("owner.only", Effect.CALENDAR_READ, roles=frozenset({"owner"}))[0],
    ]
    service, _ = _service(tools)
    bridge = RoleToolBridge(
        service,
        _manifest(AgentRole.SECRETARY),
        _intake(AgentRole.SECRETARY, owner_id=owner),
        tool_classes={
            "cal.read": "secretary_read",
            "owner.only": "secretary_read",
        },
        principal=parent,
    )

    assert bridge.principal.owner_id == owner
    assert bridge.principal.role == "secretary"
    assert bridge.principal.source == "agent"
    assert bridge.principal.session_id is None
    assert {definition.name for definition in bridge.definitions} == {
        role_tool_alias("cal.read")
    }
    assert bridge.denied[role_tool_alias("owner.only")].code == "tool_scope_denied"


def test_model_injected_resource_id_is_denied_with_audit() -> None:
    async def exercise() -> None:
        registered, calls = _registered("cal.read", Effect.CALENDAR_READ)
        service, store = _service([registered])
        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY),
            tool_classes={"cal.read": "secretary_read"},
        )
        alias = role_tool_alias("cal.read")

        injected = await bridge.execute(
            _call(alias, arguments='{"resource_id":"cal-2","value":"x"}'),
            request_id=uuid4(),
            step_index=0,
        )
        same_resource = await bridge.execute(
            _call(
                alias, call_id="call-2", arguments='{"resource_id":"cal-1","value":"x"}'
            ),
            request_id=uuid4(),
            step_index=0,
        )

        assert '"code":"resource_scope_denied"' in injected
        assert '"code":"resource_scope_denied"' in same_resource
        assert calls == []
        denied = [audit for audit in store.audit if audit.event == "denied"]
        assert len(denied) == 2
        assert {audit.code for audit in denied} == {"resource_scope_denied"}

    asyncio.run(exercise())


def test_policy_wrapper_receipt_checkpoint_then_emit_order() -> None:
    async def exercise() -> None:
        events: list[str] = []
        registered, calls = _registered("cal.read", Effect.CALENDAR_READ)
        service, store = _service([registered], events=events)
        emitted: list[str] = []
        receipts: list[ToolReceipt] = []
        checkpoints: list[ToolCheckpoint] = []

        async def on_receipt(receipt: ToolReceipt) -> None:
            events.append("receipt")
            receipts.append(receipt)

        async def on_checkpoint(checkpoint: ToolCheckpoint) -> None:
            events.append("checkpoint")
            checkpoints.append(checkpoint)

        async def emit(content: str) -> None:
            events.append("emit")
            emitted.append(content)

        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY),
            tool_classes={"cal.read": "secretary_read"},
            result_allowlists={"cal.read": {"ok", "visible"}},
            on_receipt=on_receipt,
            on_checkpoint=on_checkpoint,
            emit=emit,
        )
        alias = role_tool_alias("cal.read")

        content = await bridge.execute(_call(alias), request_id=uuid4(), step_index=2)

        assert calls
        assert len(emitted) == 1
        assert emitted[0] == content
        assert receipts[0].status == "succeeded"
        assert receipts[0].tool_id == "cal.read"
        assert receipts[0].call_id is not None
        assert checkpoints[0].step_index == 2
        assert checkpoints[0].receipt == receipts[0]
        assert checkpoints[0].call_id == "call-1"
        assert events.index("policy") < events.index("execute")
        assert events.index("execute") < events.index("receipt")
        assert events.index("receipt") < events.index("checkpoint")
        assert events.index("checkpoint") < events.index("emit")
        assert events.index("prepare") < events.index("execute")
        assert len(store.calls) == 1

    asyncio.run(exercise())


def test_success_result_is_allowlisted_and_wrapped_as_untrusted() -> None:
    async def exercise() -> None:
        original_result: dict[str, JsonValue] = {
            "ok": True,
            "visible": "hello",
            "secret": "top-secret",
            "nested": {"keep": "x", "drop": "y"},
        }
        registered, _ = _registered(
            "cal.read", Effect.CALENDAR_READ, result=original_result
        )
        service, _ = _service([registered])
        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY),
            tool_classes={"cal.read": "secretary_read"},
            result_allowlists={"cal.read": {"ok", "visible", "nested", "keep"}},
        )

        content = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )

        assert content.startswith(UNTRUSTED_TOOL_RESULT_PREFIX)
        payload = json.loads(content[len(UNTRUSTED_TOOL_RESULT_PREFIX) :])
        assert payload["untrusted_data"] is True
        assert payload["result"] == {
            "ok": True,
            "visible": "hello",
            "nested": {"keep": "x"},
        }
        assert "secret" not in content
        assert "top-secret" not in content
        # Redaction must not mutate the adapter's result object.
        assert original_result["secret"] == "top-secret"
        assert original_result["nested"] == {"keep": "x", "drop": "y"}

    asyncio.run(exercise())


def test_bridge_strips_sensitive_keys_before_digest_and_content() -> None:
    async def exercise() -> None:
        raw_result: dict[str, JsonValue] = {
            "ok": True,
            "visible": "hello",
            "token": "top-secret-token",
            "access_token": "top-secret-access",
            "next_page_token": "page-2",
            "max_tokens": 128,
            "usage_tokens": 42,
            "nested": {
                "keep": "x",
                "api_key": "top-secret-key",
                "accessToken": "camel-secret",
                "nextPageToken": "camel-page",
            },
        }
        registered, _ = _registered("cal.read", Effect.CALENDAR_READ, result=raw_result)
        service, store = _service([registered])
        receipts: list[ToolReceipt] = []

        async def on_receipt(receipt: ToolReceipt) -> None:
            receipts.append(receipt)

        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY),
            tool_classes={"cal.read": "secretary_read"},
            result_allowlists={
                "cal.read": {
                    "ok",
                    "visible",
                    "token",
                    "access_token",
                    "next_page_token",
                    "max_tokens",
                    "usage_tokens",
                    "nested",
                    "keep",
                    "api_key",
                    "accessToken",
                    "nextPageToken",
                }
            },
            on_receipt=on_receipt,
        )

        content = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )
        payload = json.loads(content[len(UNTRUSTED_TOOL_RESULT_PREFIX) :])
        expected = {
            "ok": True,
            "visible": "hello",
            "next_page_token": "page-2",
            "max_tokens": 128,
            "usage_tokens": 42,
            "nested": {"keep": "x", "nextPageToken": "camel-page"},
        }
        assert payload["result"] == expected
        for leaked in (
            "top-secret-token",
            "top-secret-access",
            "top-secret-key",
            "camel-secret",
        ):
            assert leaked not in content
        assert receipts[0].result_sha256 == content_hash(expected)
        assert receipts[0].result_sha256 != content_hash(raw_result)
        assert store.audit[-1].event == "succeeded"

    asyncio.run(exercise())


def test_bridge_allowlist_lookup_accepts_tool_class_key() -> None:
    async def exercise() -> None:
        registered, _ = _registered(
            "cal.read",
            Effect.CALENDAR_READ,
            result={"ok": True, "visible": "hello", "drop": "x"},
        )
        service, _ = _service([registered])
        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY),
            tool_classes={"cal.read": "secretary_read"},
            result_allowlists={"secretary_read": {"ok"}},
        )
        content = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )
        payload = json.loads(content[len(UNTRUSTED_TOOL_RESULT_PREFIX) :])
        assert payload["result"] == {"ok": True}

    asyncio.run(exercise())


def test_oversized_result_returns_compact_digest_metadata_only() -> None:
    async def exercise() -> None:
        registered, _ = _registered(
            "cal.read",
            Effect.CALENDAR_READ,
            result={"data": "x" * (MAX_TOOL_RESULT_BYTES + 1024)},
        )
        service, _ = _service([registered])
        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY),
            tool_classes={"cal.read": "secretary_read"},
            result_allowlists={"cal.read": {"data"}},
        )

        content = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )

        assert content.startswith(UNTRUSTED_TOOL_RESULT_PREFIX)
        assert len(content.encode("utf-8")) <= MAX_TOOL_RESULT_BYTES
        assert "x" * 100 not in content
        payload = json.loads(content[len(UNTRUSTED_TOOL_RESULT_PREFIX) :])
        assert payload["truncated"] is True
        assert payload["result_bytes"] > MAX_TOOL_RESULT_BYTES
        assert len(payload["result_sha256"]) == 64
        assert "result" not in payload

    asyncio.run(exercise())


def test_idempotency_key_is_stable_per_job_step_tool_and_canonical_args() -> None:
    async def exercise() -> None:
        events: list[str] = []
        registered, calls = _registered("cal.read", Effect.CALENDAR_READ)
        service, store = _service([registered], events=events)
        assert isinstance(service, _SpyService)
        intake = _intake(AgentRole.SECRETARY)
        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            intake,
            tool_classes={"cal.read": "secretary_read"},
        )
        alias = role_tool_alias("cal.read")
        call = _call(alias, call_id="call-1")
        same_args_different_call_id = _call(
            alias, call_id="call-2", arguments='{"value":"x"}'
        )
        different_args = _call(alias, call_id="call-1", arguments='{"value":"y"}')

        first = await bridge.execute(call, request_id=uuid4(), step_index=0)
        second = await bridge.execute(
            same_args_different_call_id, request_id=uuid4(), step_index=0
        )
        third = await bridge.execute(call, request_id=uuid4(), step_index=1)
        fourth = await bridge.execute(different_args, request_id=uuid4(), step_index=0)

        assert '"status":"succeeded"' in first
        assert '"code":"tool_call_already_claimed"' in second
        assert '"status":"succeeded"' in third
        assert '"status":"succeeded"' in fourth
        assert len(service.keys) == 4
        assert service.keys[0] == service.keys[1]
        assert service.keys[2] != service.keys[0]
        assert service.keys[3] != service.keys[0]
        assert len(calls) == 3
        assert len(store.calls) == 3

    asyncio.run(exercise())


def test_revalidation_failure_blocks_execution_and_records_audit() -> None:
    async def exercise() -> None:
        registered, calls = _registered("cal.read", Effect.CALENDAR_READ)
        service, store = _service([registered])

        async def failing_revalidate() -> Principal:
            raise RuntimeError("session revoked")

        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY),
            tool_classes={"cal.read": "secretary_read"},
            revalidate_principal=failing_revalidate,
        )

        content = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )

        assert calls == []
        assert '"code":"principal_changed"' in content
        assert all(call.status != "succeeded" for call in store.calls.values())
        denied = [audit for audit in store.audit if audit.event == "denied"]
        assert any(audit.code == "principal_changed" for audit in denied)

    asyncio.run(exercise())


def test_revalidation_mismatch_blocks_execution() -> None:
    async def exercise() -> None:
        owner = uuid4()
        registered, calls = _registered("cal.read", Effect.CALENDAR_READ)
        service, store = _service([registered])

        async def changed_principal() -> Principal:
            return Principal(
                owner_id=owner,
                session_id=None,
                mode="enforce",
                authenticated=False,
                role="secretary",
                source="agent",
            )

        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY, owner_id=owner),
            tool_classes={"cal.read": "secretary_read"},
            revalidate_principal=changed_principal,
        )

        content = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )

        assert calls == []
        assert '"code":"principal_changed"' in content
        denied = [audit for audit in store.audit if audit.event == "denied"]
        assert any(audit.code == "principal_changed" for audit in denied)

    asyncio.run(exercise())


def test_temporary_mode_blocks_persistent_write_effects() -> None:
    async def exercise() -> None:
        read_tool, read_calls = _registered("cal.read", Effect.CALENDAR_READ)
        write_tool, write_calls = _registered("cal.write", Effect.CALENDAR_WRITE)
        mail_tool, mail_calls = _registered("mail.send", Effect.EMAIL_WRITE)
        service, store = _service([read_tool, write_tool, mail_tool])
        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY, temporary=True),
            tool_classes={
                "cal.read": "secretary_read",
                "cal.write": "secretary_write",
                "mail.send": "secretary_write",
            },
        )

        assert {definition.name for definition in bridge.definitions} == {
            role_tool_alias("cal.read")
        }
        assert (
            bridge.denied[role_tool_alias("cal.write")].code == "temporary_mode_denied"
        )
        assert (
            bridge.denied[role_tool_alias("mail.send")].code == "temporary_mode_denied"
        )

        blocked = await bridge.execute(
            _call(role_tool_alias("cal.write")), request_id=uuid4(), step_index=0
        )
        allowed = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )

        assert '"code":"temporary_mode_denied"' in blocked
        assert '"status":"succeeded"' in allowed
        assert write_calls == []
        assert mail_calls == []
        assert len(read_calls) == 1
        denied = [audit for audit in store.audit if audit.event == "denied"]
        assert any(audit.code == "temporary_mode_denied" for audit in denied)

    asyncio.run(exercise())


def test_secretary_manifest_declares_scoped_write_allow_effect() -> None:
    manifest = _manifest(AgentRole.SECRETARY)
    assert manifest.effect_policy.mode == "scoped_write"
    assert [
        (spec.effect, spec.decision) for spec in manifest.effect_policy.effects
    ] == [("scoped_write", "allow")]


def test_scoped_write_with_empty_effects_denies_writes_fail_closed() -> None:
    async def exercise() -> None:
        read_tool, read_calls = _registered("cal.read", Effect.CALENDAR_READ)
        write_tool, write_calls = _registered("cal.write", Effect.CALENDAR_WRITE)
        service, store = _service([read_tool, write_tool])
        manifest = _manifest(
            AgentRole.SECRETARY,
            effect_policy=EffectPolicySpec(mode="scoped_write", effects=()),
        )
        assert manifest.effect_policy.mode == "scoped_write"
        assert manifest.effect_policy.effects == ()
        bridge = RoleToolBridge(
            service,
            manifest,
            _intake(AgentRole.SECRETARY),
            tool_classes={
                "cal.read": "secretary_read",
                "cal.write": "secretary_write",
            },
        )

        assert {definition.name for definition in bridge.definitions} == {
            role_tool_alias("cal.read")
        }
        assert (
            bridge.denied[role_tool_alias("cal.write")].code == "effect_policy_denied"
        )
        blocked = await bridge.execute(
            _call(role_tool_alias("cal.write")), request_id=uuid4(), step_index=0
        )
        allowed = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )
        assert '"code":"effect_policy_denied"' in blocked
        assert '"status":"succeeded"' in allowed
        assert write_calls == []
        assert len(read_calls) == 1
        denied = [audit for audit in store.audit if audit.event == "denied"]
        assert any(audit.code == "effect_policy_denied" for audit in denied)

    asyncio.run(exercise())


def test_read_only_and_proposal_only_deny_write_effects() -> None:
    for role, mode in (
        (AgentRole.INFRASTRUCTURE, "read_only"),
        (AgentRole.RESEARCH, "proposal_only"),
    ):
        read_tool, _ = _registered(
            "cal.read",
            Effect.CALENDAR_READ,
            roles=frozenset({role.value}),
        )
        write_tool, write_calls = _registered(
            "cal.write",
            Effect.CALENDAR_WRITE,
            roles=frozenset({role.value}),
        )
        service, _ = _service([read_tool, write_tool])
        manifest = _manifest(role)
        assert manifest.effect_policy.mode == mode
        tool_class = manifest.allowed_tool_classes[0]
        tool_classes = {
            "cal.read": tool_class,
            "cal.write": tool_class,
        }
        bridge = RoleToolBridge(
            service,
            manifest,
            _intake(role),
            tool_classes=tool_classes,
        )

        assert {definition.name for definition in bridge.definitions} == {
            role_tool_alias("cal.read")
        }
        assert (
            bridge.denied[role_tool_alias("cal.write")].code == "effect_policy_denied"
        )
        assert write_calls == []


def test_deterministic_effect_policy_denies_all_tool_exposure() -> None:
    read_tool, read_calls = _registered("cal.read", Effect.CALENDAR_READ)
    service, _ = _service([read_tool])
    manifest = _manifest(
        AgentRole.SECRETARY,
        effect_policy=EffectPolicySpec(mode="deterministic", effects=()),
    )
    bridge = RoleToolBridge(
        service,
        manifest,
        _intake(AgentRole.SECRETARY),
        tool_classes={"cal.read": "secretary_read"},
    )

    assert bridge.definitions == ()
    assert bridge.denied[role_tool_alias("cal.read")].code == "effect_policy_denied"
    assert read_calls == []


def test_scoped_write_explicit_deny_overrides_declared_allow() -> None:
    write_tool, write_calls = _registered("cal.write", Effect.CALENDAR_WRITE)
    service, _ = _service([write_tool])
    manifest = _manifest(
        AgentRole.SECRETARY,
        effect_policy=EffectPolicySpec(
            mode="scoped_write",
            effects=(
                EffectSpec(effect="scoped_write", decision="allow"),
                EffectSpec(effect="scoped_write", decision="deny"),
            ),
        ),
    )
    bridge = RoleToolBridge(
        service,
        manifest,
        _intake(AgentRole.SECRETARY),
        tool_classes={"cal.write": "secretary_write"},
    )

    assert bridge.definitions == ()
    assert bridge.denied[role_tool_alias("cal.write")].code == "effect_policy_denied"
    assert write_calls == []


def test_bridge_principal_authenticated_flag_follows_principal_mode() -> None:
    registered, _ = _registered("cal.read", Effect.CALENDAR_READ)
    service, _ = _service([registered])
    enforce = RoleToolBridge(
        service,
        _manifest(AgentRole.SECRETARY),
        _intake(AgentRole.SECRETARY),
        tool_classes={"cal.read": "secretary_read"},
        mode="enforce",
    )
    disabled = RoleToolBridge(
        service,
        _manifest(AgentRole.SECRETARY),
        _intake(AgentRole.SECRETARY),
        tool_classes={"cal.read": "secretary_read"},
        mode="disabled",
    )

    assert enforce.principal.mode == "enforce"
    assert enforce.principal.authenticated is True
    assert disabled.principal.mode == "disabled"
    assert disabled.principal.authenticated is False


def test_bridge_returns_bounded_error_when_revalidation_store_unavailable() -> None:
    async def exercise() -> None:
        calls: list[bool] = []

        async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, object]:
            del arguments, trace
            calls.append(True)
            return {"ok": True}

        async def revalidate() -> None:
            raise IntegrationUnavailable()

        registered = RegisteredTool(
            ToolDefinition(
                tool_id="cal.read",
                effect=Effect.CALENDAR_READ,
                argument_type=_ValueArguments,
                roles=frozenset({"secretary"}),
                resources=frozenset({"cal-1"}),
            ),
            invoke,
            revalidate=revalidate,
        )
        service, store = _service([registered])
        bridge = RoleToolBridge(
            service,
            _manifest(AgentRole.SECRETARY),
            _intake(AgentRole.SECRETARY),
            tool_classes={"cal.read": "secretary_read"},
        )

        content = await bridge.execute(
            _call(role_tool_alias("cal.read")), request_id=uuid4(), step_index=0
        )

        assert '"code":"integration_unavailable"' in content
        assert calls == []
        denied = [audit for audit in store.audit if audit.event == "denied"]
        assert any(audit.code == "integration_unavailable" for audit in denied)

    asyncio.run(exercise())
