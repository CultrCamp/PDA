import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

import pytest

from pda_agent_runtime.neutral_calibration import NeutralCalibrationCaller
from pda_memory import (
    NEUTRAL_SYSTEM_PROMPT,
    CalibrationInvalid,
    CalibrationService,
    InMemoryPersonalityStore,
    NeutralCalibrationRequest,
    PersonalityConflict,
    PersonalityEngine,
    PersonalityExperienceContext,
    PersonalityExperienceRole,
    PersonalityProposal,
    PersonalityTraits,
    RelationshipDelta,
    RelationshipExpression,
    build_neutral_prompt,
    parse_calibration_output,
)
from pda_memory.calibration import (
    NEUTRAL_PROMPT_BUNDLE,
    load_neutral_prompt_bundle,
    load_neutral_system_prompt,
)
from pda_providers.llm import LLMCompleted, LLMRequest, LLMTextDelta


def test_personality_store_isolates_owner_state_for_same_character() -> None:
    owner_a = uuid4()
    owner_b = uuid4()
    character_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryPersonalityStore(
        base_tone="owner a tone", base_system_prompt="owner a prompt", clock=lambda: now
    )

    async def run() -> None:
        await store.update(
            owner_a,
            character_id,
            1,
            PersonalityTraits(tone_tags=("warm",), tastes=("재즈",)),
            editor="user",
            reason="owner a edit",
            now=now,
        )
        await store.apply_base(
            owner_a,
            character_id,
            1,
            "owner a tone v2",
            "owner a prompt v2",
            editor="user",
            reason="owner a base edit",
            trace_id=uuid4(),
            now=now,
        )
        await store.apply_experience(
            owner_a,
            character_id,
            uuid4(),
            PersonalityTraits(tone_tags=("warm",), tastes=("재즈",)),
            window_started_at=now,
            window_delta={"warmth": 0.1},
            expected_version=2,
            reason="owner a experience",
            now=now,
        )

        # Owner B starts from untouched initial state for the same character id.
        state_b = await store.current(owner_b, character_id)
        assert state_b.version == 1
        assert state_b.traits == PersonalityTraits()
        history_b = await store.history(owner_b, character_id)
        assert [item.version for item in history_b] == [1]
        base_history_b = await store.base_history(owner_b, character_id)
        assert [item.version for item in base_history_b] == [1]
        assert base_history_b[0].tone == "owner a tone"
        assert base_history_b[0].system_prompt == "owner a prompt"

        # Owner B mutations stay in owner B's scope.
        await store.update(
            owner_b,
            character_id,
            1,
            PersonalityTraits(tone_tags=("calm",)),
            editor="user",
            reason="owner b edit",
            now=now,
        )
        await store.apply_base(
            owner_b,
            character_id,
            1,
            "owner b tone",
            "owner b prompt",
            editor="user",
            reason="owner b base edit",
            trace_id=uuid4(),
            now=now,
        )
        await store.apply_experience(
            owner_b,
            character_id,
            uuid4(),
            PersonalityTraits(tone_tags=("calm",)),
            window_started_at=now,
            window_delta={"warmth": 0.1},
            expected_version=2,
            reason="owner b experience",
            now=now,
        )
        restored_b = await store.restore_base(
            owner_b,
            character_id,
            1,
            2,
            trace_id=uuid4(),
            now=now,
        )
        assert restored_b.version == 3
        assert restored_b.tone == "owner a tone"
        assert restored_b.system_prompt == "owner a prompt"

        # Owner A's state, history and base are unchanged by owner B.
        state_a = await store.current(owner_a, character_id)
        assert state_a.version == 3
        assert state_a.traits.tastes == ("재즈",)
        history_a = await store.history(owner_a, character_id)
        assert [item.version for item in history_a] == [3, 2, 1]
        base_history_a = await store.base_history(owner_a, character_id)
        assert [item.version for item in base_history_a] == [2, 1]
        assert base_history_a[0].tone == "owner a tone v2"
        assert base_history_a[0].system_prompt == "owner a prompt v2"
        assert await store.version(owner_b, character_id, 3) is not None
        assert (await store.version(owner_a, character_id, 3)).traits.tastes == (
            "재즈",
        )

    asyncio.run(run())


def test_personality_gold_set_positive_and_negative_conditions() -> None:
    fixture = json.loads(
        Path("tests/fixtures/personality_gold_set.json").read_text(encoding="utf-8")
    )
    role = PersonalityExperienceRole()
    now = datetime(2026, 12, 22, tzinfo=UTC)

    async def run_case(case: dict) -> None:
        character_id = uuid4()
        store = InMemoryPersonalityStore(clock=lambda: now)
        engine = PersonalityEngine(store, clock=lambda: now)
        context = PersonalityExperienceContext(
            turn_id=uuid4(),
            conversation_id=uuid4(),
            user_text=case["user_text"],
            assistant_text=case["assistant_text"],
            status=case["status"],
            temporary=case["temporary"],
            context=case["context"],
        )
        proposal = role.propose(case["user_text"], case["assistant_text"])
        outcome = await engine.experience(
            uuid4(), character_id, uuid4(), proposal, context=context
        )
        assert outcome.applied is case["expect_applied"], case["name"]
        if case.get("expect_warmth_gt") is not None:
            assert (
                outcome.state.traits.relationship.warmth > case["expect_warmth_gt"]
            ), case["name"]
        if case.get("expect_formality_lt") is not None:
            assert (
                outcome.state.traits.relationship.formality
                < case["expect_formality_lt"]
            ), case["name"]
        if case.get("expect_tone_tag"):
            assert case["expect_tone_tag"] in outcome.state.traits.tone_tags
        if case.get("expect_taste"):
            assert case["expect_taste"] in outcome.state.traits.tastes
        if case.get("expect_habit"):
            assert case["expect_habit"] in outcome.state.traits.habits

    async def run_all() -> None:
        for case in fixture["cases"]:
            await run_case(case)

    asyncio.run(run_all())


def test_personality_gradual_limits_window_and_idempotency() -> None:
    owner_id = uuid4()
    character_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryPersonalityStore(clock=lambda: now)
    engine = PersonalityEngine(store, clock=lambda: now)
    context = PersonalityExperienceContext(
        turn_id=uuid4(),
        conversation_id=uuid4(),
        user_text="고마워!",
        assistant_text="천만에요.",
    )

    async def run() -> None:
        event = uuid4()
        first = await engine.experience(
            owner_id,
            character_id,
            event,
            PersonalityProposal(
                relationship_delta=RelationshipDelta(warmth=0.2),
                reason="large proposal",
            ),
            context=context,
            now=now,
        )
        assert first.applied is True
        assert first.state.traits.relationship.warmth == pytest.approx(0.58)
        assert first.state.version == 2

        duplicate = await engine.experience(
            owner_id,
            character_id,
            event,
            PersonalityProposal(
                relationship_delta=RelationshipDelta(warmth=0.2),
                reason="large proposal",
            ),
            context=context,
            now=now,
        )
        assert duplicate.applied is False
        assert duplicate.reason == "duplicate"

        second = await engine.experience(
            owner_id,
            character_id,
            uuid4(),
            PersonalityProposal(
                relationship_delta=RelationshipDelta(warmth=0.2),
                reason="second proposal",
            ),
            context=context,
            now=now + timedelta(seconds=10),
        )
        assert second.applied is True
        # window max 0.15 total: 0.08 + 0.07
        assert second.state.traits.relationship.warmth == pytest.approx(0.65)

        third = await engine.experience(
            owner_id,
            character_id,
            uuid4(),
            PersonalityProposal(
                relationship_delta=RelationshipDelta(warmth=0.2),
                reason="window saturated",
            ),
            context=context,
            now=now + timedelta(seconds=20),
        )
        assert third.applied is False
        assert third.reason == "no_change"

        fourth = await engine.experience(
            owner_id,
            character_id,
            uuid4(),
            PersonalityProposal(
                relationship_delta=RelationshipDelta(warmth=0.2),
                reason="new window",
            ),
            context=context,
            now=now + timedelta(seconds=601),
        )
        assert fourth.applied is True
        assert fourth.state.traits.relationship.warmth == pytest.approx(0.73)

    asyncio.run(run())


def test_personality_user_edit_history_restore_and_versions() -> None:
    owner_id = uuid4()
    character_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryPersonalityStore(clock=lambda: now)
    engine = PersonalityEngine(store, clock=lambda: now)
    traits = PersonalityTraits(
        tone_tags=("warm",),
        tastes=("재즈",),
        habits=("아침 산책",),
        relationship=RelationshipExpression(warmth=0.7, playfulness=0.4, formality=0.3),
    )

    async def run() -> None:
        initial = await engine.current(owner_id, character_id)
        assert initial.version == 1
        edited = await engine.edit(
            owner_id, character_id, 1, traits, reason="user edit", now=now
        )
        assert edited.version == 2
        assert edited.traits == traits
        repeated = await engine.edit(
            owner_id, character_id, 1, traits, reason="user edit", now=now
        )
        assert repeated.version == 2
        with pytest.raises(PersonalityConflict, match="personality_version_conflict"):
            await engine.edit(
                owner_id,
                character_id,
                1,
                PersonalityTraits(tone_tags=("calm",)),
                now=now,
            )
        history = await engine.history(owner_id, character_id)
        assert [item.version for item in history] == [2, 1]
        restored = await engine.restore(
            owner_id, character_id, 1, 2, now=now + timedelta(seconds=1)
        )
        assert restored.version == 3
        assert restored.traits == PersonalityTraits()
        with pytest.raises(PersonalityConflict, match="personality_version_missing"):
            await engine.restore(owner_id, character_id, 99, 3, now=now)

    asyncio.run(run())


def test_base_history_restore_and_busy_guard() -> None:
    owner_id = uuid4()
    character_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryPersonalityStore(
        base_tone="concise and kind", base_system_prompt="initial", clock=lambda: now
    )
    engine = PersonalityEngine(store, clock=lambda: now)

    async def run() -> None:
        applied = await store.apply_base(
            owner_id,
            character_id,
            1,
            "warm",
            "updated base",
            editor="user",
            reason="edit",
            trace_id=uuid4(),
            now=now,
        )
        assert applied.version == 2
        assert applied.character_version == 2
        history = await engine.base_history(owner_id, character_id)
        assert [item.version for item in history] == [2, 1]
        assert history[0].system_prompt == "updated base"
        restored = await engine.restore_base(
            owner_id, character_id, 1, 2, trace_id=uuid4(), now=now
        )
        assert restored.version == 3
        assert restored.tone == "concise and kind"
        assert restored.system_prompt == "initial"
        assert restored.character_version == 3

        busy_store = InMemoryPersonalityStore(busy=True, clock=lambda: now)
        with pytest.raises(PersonalityConflict, match="conversation_busy"):
            await busy_store.apply_base(
                owner_id,
                character_id,
                1,
                "warm",
                "x",
                editor="user",
                reason="",
                trace_id=uuid4(),
                now=now,
            )

    asyncio.run(run())


def test_neutral_calibration_success_failure_idempotency_and_isolation() -> None:
    owner_id = uuid4()
    character_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryPersonalityStore(
        base_tone="concise", base_system_prompt="original base", clock=lambda: now
    )
    calls: list[str] = []
    emotions: list[tuple] = []
    response = json.dumps(
        {
            "tone": "warm and concise",
            "system_prompt": "A calm archivist who collects stories.",
            "emotion": {"valence": 0.2, "affection": 0.03},
            "reason": "clarified",
        }
    )

    async def caller(prompt: str) -> str:
        calls.append(prompt)
        return response

    async def emotion(event_id, delta, reason):
        emotions.append((event_id, delta, reason))
        return "applied"

    service = CalibrationService(store, caller, emotion=emotion, clock=lambda: now)
    request = NeutralCalibrationRequest(
        expected_version=1,
        tone="warm",
        system_prompt="A librarian from the moon.",
    )
    key = uuid4()

    async def run() -> None:
        record = await service.calibrate(
            owner_id, character_id, request, idempotency_key=key
        )
        assert record.status == "succeeded"
        assert record.proposed_tone == "warm and concise"
        assert record.proposed_system_prompt == "A calm archivist who collects stories."
        assert record.applied_character_version == 2
        assert record.applied_base_version == 2
        assert record.emotion_event_id is not None
        assert len(calls) == 1
        # Only the user draft is sent; no character base, history, emotion or tools.
        assert json.loads(calls[0]) == {
            "system_prompt": "A librarian from the moon.",
            "tone": "warm",
        }
        assert len(emotions) == 1
        history = await store.base_history(owner_id, character_id)
        assert history[0].tone == "warm and concise"
        assert history[0].system_prompt == "A calm archivist who collects stories."
        assert history[0].editor == "neutral_calibration"

        repeated = await service.calibrate(
            owner_id, character_id, request, idempotency_key=key
        )
        assert repeated.id == record.id
        assert len(calls) == 1
        with pytest.raises(PersonalityConflict, match="calibration_request_conflict"):
            await service.calibrate(
                owner_id,
                character_id,
                request.model_copy(update={"tone": "different"}),
                idempotency_key=key,
            )

        # Invalid output preserves the existing base and reports failure.
        async def invalid_caller(prompt: str) -> str:
            return "not json"

        invalid_service = CalibrationService(store, invalid_caller, clock=lambda: now)
        invalid = await invalid_service.calibrate(
            owner_id,
            character_id,
            NeutralCalibrationRequest(expected_version=2, tone="t", system_prompt="s"),
            idempotency_key=uuid4(),
        )
        assert invalid.status == "failed"
        assert invalid.error_code == "invalid_calibration_output"
        unchanged = await store.base_history(owner_id, character_id)
        assert unchanged[0].tone == "warm and concise"

        # Version conflict preserves existing state.
        conflict_service = CalibrationService(store, caller, clock=lambda: now)
        conflict = await conflict_service.calibrate(
            owner_id,
            character_id,
            NeutralCalibrationRequest(
                expected_version=1, tone="stale", system_prompt="stale"
            ),
            idempotency_key=uuid4(),
        )
        assert conflict.status == "failed"
        assert conflict.error_code == "character_version_conflict"
        still = await store.base_history(owner_id, character_id)
        assert still[0].tone == "warm and concise"

        # Caller exception is reported as failure, not a fake success.
        async def broken(prompt: str) -> str:
            raise RuntimeError("provider down")

        broken_service = CalibrationService(store, broken, clock=lambda: now)
        failed = await broken_service.calibrate(
            owner_id,
            character_id,
            NeutralCalibrationRequest(expected_version=2, tone="x", system_prompt="y"),
            idempotency_key=uuid4(),
        )
        assert failed.status == "failed"
        assert failed.error_code == "calibration_call_failed"

        # Emotion failure rolls the just-applied base back to the prior content.
        async def failing_emotion(event_id, delta, reason):
            return "not_owner"

        rollback_store = InMemoryPersonalityStore(
            base_tone="concise", base_system_prompt="original base", clock=lambda: now
        )
        rollback_service = CalibrationService(
            rollback_store,
            caller,
            emotion=failing_emotion,
            clock=lambda: now,
        )
        rolled = await rollback_service.calibrate(
            owner_id,
            character_id,
            NeutralCalibrationRequest(
                expected_version=1, tone="warm", system_prompt="draft"
            ),
            idempotency_key=uuid4(),
        )
        assert rolled.status == "failed"
        assert rolled.error_code == "not_owner"
        rolled_base = await rollback_store.base_history(owner_id, character_id)
        assert rolled_base[0].tone == "concise"
        assert rolled_base[0].system_prompt == "original base"

    asyncio.run(run())


def test_neutral_prompt_parsing_and_caller_contract() -> None:
    proposal = parse_calibration_output(
        '```json\n{"tone":"warm","system_prompt":"base","emotion":{},"reason":"ok"}\n```'
    )
    assert proposal.tone == "warm"
    with pytest.raises(CalibrationInvalid):
        parse_calibration_output('{"tone":""}')
    with pytest.raises(CalibrationInvalid):
        parse_calibration_output("[]")

    prompt = build_neutral_prompt(
        NeutralCalibrationRequest(expected_version=1, tone="t", system_prompt="s")
    )
    assert set(json.loads(prompt)) == {"tone", "system_prompt"}

    captured: list[LLMRequest] = []

    class FakeRoute:
        model = "synthetic-model"

    class FakeRouter:
        primary = FakeRoute()

        async def stream(self, request: LLMRequest):
            captured.append(request)
            yield LLMTextDelta(request.request_id, '{"tone":"warm",')
            yield LLMTextDelta(request.request_id, '"system_prompt":"base"}')
            yield LLMCompleted(request.request_id)

    async def run() -> None:
        caller = NeutralCalibrationCaller(FakeRouter())
        text = await caller('{"tone":"t","system_prompt":"s"}')
        assert text == '{"tone":"warm","system_prompt":"base"}'
        assert len(captured) == 1
        request = captured[0]
        assert request.model == "synthetic-model"
        assert [message.role for message in request.messages] == ["system", "user"]
        assert request.messages[1].text == '{"tone":"t","system_prompt":"s"}'
        assert "neutral personality-editor" in request.messages[0].text

    asyncio.run(run())


def test_neutral_calibration_prompt_manifest_and_hash_are_verified(
    tmp_path: Path,
) -> None:
    root = files("pda_memory").joinpath("prompts", "neutral_calibration")
    manifest = json.loads(root.joinpath("manifest.json").read_text(encoding="utf-8"))
    prompt_bytes = root.joinpath("prompt.md").read_bytes()
    normalized = prompt_bytes.replace(b"\r\n", b"\n")
    prompt_text = normalized.decode("utf-8")

    assert manifest["role"] == "neutral_calibration"
    assert manifest["prompt_version"] == 1
    assert manifest["prompt_file"] == "prompt.md"
    assert manifest["prompt_sha256"] == hashlib.sha256(normalized).hexdigest()
    assert manifest["input_schema"] == "NeutralCalibrationRequest"
    assert manifest["output_schema"] == "NeutralCalibrationProposal"
    assert manifest["allowed_tool_classes"] == []
    assert manifest["execution_mode"] == "llm"
    assert NEUTRAL_SYSTEM_PROMPT == prompt_text
    assert load_neutral_system_prompt() == prompt_text
    assert NEUTRAL_PROMPT_BUNDLE.role == "neutral_calibration"
    assert NEUTRAL_PROMPT_BUNDLE.prompt_version == manifest["prompt_version"]
    assert NEUTRAL_PROMPT_BUNDLE.prompt_file == manifest["prompt_file"]
    assert NEUTRAL_PROMPT_BUNDLE.prompt_sha256 == manifest["prompt_sha256"]
    assert NEUTRAL_PROMPT_BUNDLE.input_schema == "NeutralCalibrationRequest"
    assert NEUTRAL_PROMPT_BUNDLE.output_schema == "NeutralCalibrationProposal"
    assert NEUTRAL_PROMPT_BUNDLE.allowed_tool_classes == ()
    assert NEUTRAL_PROMPT_BUNDLE.execution_mode == "llm"
    assert NEUTRAL_PROMPT_BUNDLE.prompt_text == prompt_text
    assert load_neutral_prompt_bundle() == NEUTRAL_PROMPT_BUNDLE

    def write_case(
        name: str, *, prompt: bytes = prompt_bytes, **changes: object
    ) -> Path:
        directory = tmp_path / name
        directory.mkdir()
        (directory / "prompt.md").write_bytes(prompt)
        data = dict(manifest)
        data.update(changes)
        (directory / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
        return directory

    with pytest.raises(ValueError):
        load_neutral_system_prompt(write_case("bad-hash", prompt_sha256="0" * 64))
    with pytest.raises(ValueError):
        load_neutral_system_prompt(write_case("bad-role", role="main"))
    with pytest.raises(ValueError):
        load_neutral_system_prompt(
            write_case("tools", allowed_tool_classes=["server_read"])
        )
    with pytest.raises(ValueError):
        load_neutral_system_prompt(write_case("traversal", prompt_file="../prompt.md"))
    missing = write_case("missing")
    data = dict(manifest)
    del data["prompt_version"]
    (missing / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_neutral_system_prompt(missing)
