import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { AvatarAdapterError, preloadAvatarModel } from "@pda/live2d-adapter";
import { USER_AVATAR_MODELS } from "./avatarModels";
import { resolveCharacterAvatarModel } from "./avatarPreferences";
import {
  characterChangedPayloadFromBundle,
  characterIdentityFromBundle,
  normalizeActiveCharacterBundle,
  notifyCharacterChanged,
  useActiveCharacter,
} from "./activeCharacter";
import type { ActiveCharacterBundle } from "./activeCharacter";
import { useAvatarPreferences } from "./useAvatarPreferences";
import { useExpressionIntensity } from "./useExpressionIntensity";
import { chatRequest, ChatRequestError } from "./chat";
import type { Conversation } from "./chat";
import type { CharacterBundle, CharacterCardFill } from "./characters";
import { characterDraft, reconcileCharacterDraft } from "./characterDraft";
import type { CharacterDraft } from "./characterDraft";
import { MemoryPanel } from "./MemoryView";
import { CharacterSpeechPanel } from "./CharacterSpeechPanel";
import { SpeechPreviewPanel } from "./SpeechPreviewPanel";
import { Button } from "./ui/primitives";

type Source = { id: string; provider_key: string; enabled: boolean; capabilities: string[]; voices: string[]; tts_model: string };
type PersonalityTraits = {
  tone_tags: string[];
  tastes: string[];
  habits: string[];
  relationship: { warmth: number; playfulness: number; formality: number };
};
type PersonalityState = { persona_id: string; version: number; traits: PersonalityTraits; updated_at: string };
type PersonalityVersion = { version: number; parent_version: number | null; traits: PersonalityTraits; editor: string; reason: string; created_at: string };
type BasePersonalityVersion = { version: number; parent_version: number | null; tone: string; system_prompt: string; editor: string; reason: string; created_at: string };
type CalibrationRecord = { id: string; status: string; expected_version: number; input_tone: string; input_system_prompt: string; proposed_tone: string | null; proposed_system_prompt: string | null; applied_character_version: number | null; applied_base_version: number | null; error_code: string | null; created_at: string };
const splitItems = (value: string) => value.split(",").map((item) => item.trim()).filter(Boolean);

const CUSTOM_MODEL = "__custom__";
const MODEL_ID_PATTERN = /^[a-z0-9][a-z0-9-]{0,63}$/;
const RIG_PATH_PATTERN = /^\/models\/[a-zA-Z0-9_-]+\/[a-zA-Z0-9_-]+\.json$/;
const BUNDLED_MODEL_IDS = USER_AVATAR_MODELS.map((model) => model.id);
const FOCUSABLE_SELECTOR = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Modal focus management: focus the close button on open, trap Tab, close on Escape, restore focus on close. */
function useModalDialog(
  open: boolean,
  containerRef: { current: HTMLElement | null },
  closeButtonRef: { current: HTMLButtonElement | null },
  onClose: () => void,
) {
  const onCloseRef = useRef(onClose);
  useEffect(() => { onCloseRef.current = onClose; }, [onClose]);
  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButtonRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); onCloseRef.current(); return; }
      if (event.key !== "Tab") return;
      const container = containerRef.current;
      if (!container) return;
      const focusables = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
      if (focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => { window.removeEventListener("keydown", onKeyDown); opener?.focus(); };
  }, [open, containerRef, closeButtonRef]);
}

function isBundledModelId(modelId: string): boolean {
  return BUNDLED_MODEL_IDS.includes(modelId);
}

function defaultRigPath(modelId: string): string {
  return `/models/${modelId}/rig.json`;
}

function modelCredit(modelId: string): string {
  const model = USER_AVATAR_MODELS.find((item) => item.id === modelId);
  return model ? `${model.name} · ${model.attribution} · ${model.license}` : `${modelId} · 사용자 설정 캐릭터팩`;
}

function thumbnailUrl(character: CharacterBundle): string | undefined {
  return USER_AVATAR_MODELS.find((model) => model.id === character.live2d.model_id)?.avatarUrl;
}

function failureMessage(reason: unknown): string {
  return reason instanceof ChatRequestError ? `${reason.code}: ${reason.message}` : "설정을 불러오지 못했습니다.";
}

function CharacterThumbnail({ character }: { character: CharacterBundle }) {
  const url = thumbnailUrl(character);
  const [failed, setFailed] = useState(false);
  if (!url || failed) {
    return <span className="character-thumb-placeholder" aria-hidden="true">{character.name.slice(0, 1)}</span>;
  }
  return <img src={url} alt="" className="character-thumb-image" loading="lazy" onError={() => setFailed(true)} />;
}

export function CharacterSettings() {
  const { reducedMotion, setReducedMotion } = useAvatarPreferences();
  const { intensity, setIntensity, saving, error: expressionError } = useExpressionIntensity();
  const activeCharacterState = useActiveCharacter(true);
  const activeId = activeCharacterState.bundle?.id;
  const [items, setItems] = useState<CharacterBundle[]>([]);
  const [sources, setSources] = useState<Source[]>([]);
  const [legacy, setLegacy] = useState<Conversation>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [modalError, setModalError] = useState("");
  const [filling, setFilling] = useState<"create" | "edit" | null>(null);
  const [createFeedback, setCreateFeedback] = useState("");
  const [feedback, setFeedback] = useState("");
  const [traitsFeedback, setTraitsFeedback] = useState("");
  const [calibrating, setCalibrating] = useState(false);
  const [detail, setDetail] = useState<CharacterBundle>();
  const [editingId, setEditingId] = useState<string>();

  const [editOpen, setEditOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const editDialogRef = useRef<HTMLElement>(null);
  const editCloseButtonRef = useRef<HTMLButtonElement>(null);
  const createDialogRef = useRef<HTMLElement>(null);
  const createCloseButtonRef = useRef<HTMLButtonElement>(null);

  const [name, setName] = useState("");
  const [modelId, setModelId] = useState("hanaka-haru");
  const [customModelId, setCustomModelId] = useState("");
  const [createRigPath, setCreateRigPath] = useState("");
  const [tone, setTone] = useState("concise and kind");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [providerId, setProviderId] = useState("");
  const [voice, setVoice] = useState("");
  const [voiceStyle, setVoiceStyle] = useState("");
  const [mapLegacy, setMapLegacy] = useState(false);
  const [updatePath, setUpdatePath] = useState("");
  const [updateModel, setUpdateModel] = useState("hanaka-haru");
  const [customUpdateModel, setCustomUpdateModel] = useState("");
  const [pathTouched, setPathTouched] = useState(false);
  const [editTone, setEditTone] = useState("");
  const [editSystemPrompt, setEditSystemPrompt] = useState("");
  const [editProviderId, setEditProviderId] = useState("");
  const [editVoice, setEditVoice] = useState("");
  const [editVoiceStyle, setEditVoiceStyle] = useState("");
  const [traitsState, setTraitsState] = useState<PersonalityState>();
  const [traitsHistory, setTraitsHistory] = useState<PersonalityVersion[]>([]);
  const [baseHistory, setBaseHistory] = useState<BasePersonalityVersion[]>([]);
  const [calibrations, setCalibrations] = useState<CalibrationRecord[]>([]);
  const [editTags, setEditTags] = useState("");
  const [editTastes, setEditTastes] = useState("");
  const [editHabits, setEditHabits] = useState("");
  const [editWarmth, setEditWarmth] = useState(0.5);
  const [editPlayfulness, setEditPlayfulness] = useState(0.3);
  const [editFormality, setEditFormality] = useState(0.5);
  const registration = useRef<{ body: string; key: string } | null>(null);
  const activation = useRef<{ targetId: string; body: string; key: string } | null>(null);
  const conversationIdRef = useRef<string | undefined>(undefined);
  const detailRef = useRef<CharacterBundle | undefined>(undefined);
  useEffect(() => { detailRef.current = detail; }, [detail]);

  const locked = busy || filling !== null;
  const failure = (reason: unknown) => setError(failureMessage(reason));
  const currentDraft = (): CharacterDraft => ({
    tone: editTone, systemPrompt: editSystemPrompt, modelId: resolvedUpdateModel(), rigPath: updatePath,
    providerId: editProviderId, voice: editVoice, style: editVoiceStyle,
  });
  const updateUsesCustom = !isBundledModelId(updateModel);
  const createUsesCustom = modelId === CUSTOM_MODEL;
  function loadBundle(item: CharacterBundle, draft = characterDraft(item)) {
    setDetail(item); setEditTone(draft.tone); setEditSystemPrompt(draft.systemPrompt);
    setUpdatePath(draft.rigPath);
    if (isBundledModelId(draft.modelId)) {
      setUpdateModel(draft.modelId);
      setCustomUpdateModel("");
    } else {
      setUpdateModel(CUSTOM_MODEL);
      setCustomUpdateModel(draft.modelId);
    }
    setPathTouched(false);
    setEditProviderId(draft.providerId); setEditVoice(draft.voice); setEditVoiceStyle(draft.style);
  }
  function changeUpdateModel(next: string) {
    setUpdateModel(next);
    if (next !== CUSTOM_MODEL && !pathTouched) setUpdatePath(defaultRigPath(next));
  }
  function changeUpdatePath(next: string) {
    setUpdatePath(next);
    setPathTouched(true);
  }
  function resolvedUpdateModel(): string {
    return updateUsesCustom ? customUpdateModel.trim() : updateModel;
  }
  function resolvedCreateModel(): string {
    return createUsesCustom ? customModelId.trim() : modelId;
  }
  function validateModelInput(
    modelIdValue: string,
    rigPathValue: string,
    rigPathMode: "optional" | "required",
  ): string {
    if (!MODEL_ID_PATTERN.test(modelIdValue)) {
      return "모델 ID는 소문자·숫자·하이픈 형식(^[a-z0-9][a-z0-9-]{0,63}$, 최대 64자)으로 입력해 주세요.";
    }
    const rigPathInvalid = rigPathMode === "required"
      ? !RIG_PATH_PATTERN.test(rigPathValue)
      : Boolean(rigPathValue) && !RIG_PATH_PATTERN.test(rigPathValue);
    if (rigPathInvalid) {
      return "리깅 경로는 /models/<모델>/<파일>.json 형식이어야 합니다.";
    }
    return "";
  }
  async function loadPersonality(id: string) {
    const [state, traitsPage, basePage, calibrationPage] = await Promise.all([
      chatRequest<PersonalityState>(`/characters/${id}/personality/traits`),
      chatRequest<{ items: PersonalityVersion[] }>(`/characters/${id}/personality/traits/history`),
      chatRequest<{ items: BasePersonalityVersion[] }>(`/characters/${id}/personality/base/history`),
      chatRequest<{ items: CalibrationRecord[] }>(`/characters/${id}/personality/calibrations`),
    ]);
    setTraitsState(state);
    setEditTags(state.traits.tone_tags.join(", "));
    setEditTastes(state.traits.tastes.join(", "));
    setEditHabits(state.traits.habits.join(", "));
    setEditWarmth(state.traits.relationship.warmth);
    setEditPlayfulness(state.traits.relationship.playfulness);
    setEditFormality(state.traits.relationship.formality);
    setTraitsHistory(traitsPage.items);
    setBaseHistory(basePage.items);
    setCalibrations(calibrationPage.items);
  }
  async function refresh() {
    void activeCharacterState.refresh();
    const [characters, conversation, providers] = await Promise.all([
      chatRequest<CharacterBundle[]>("/characters"),
      chatRequest<Conversation>("/conversations/active"),
      chatRequest<{ items: (Omit<Source, "voices" | "tts_model"> & { capability: { voices?: string[] }; capability_models?: Record<string, string> })[] }>("/providers"),
    ]);
    conversationIdRef.current = conversation.id;
    setItems(characters);
    setLegacy(conversation.character_id ? undefined : conversation);
    setSources(providers.items
      .filter((p) => p.enabled && p.capabilities.includes("tts"))
      .map((p) => ({
        id: p.id, provider_key: p.provider_key, enabled: p.enabled,
        capabilities: p.capabilities, voices: p.capability.voices ?? [],
        tts_model: p.capability_models?.tts ?? "",
      })));
    const selected = characters.find((item) => item.id === detailRef.current?.id)
      ?? characters.find((item) => item.id === conversation.character_id) ?? characters[0];
    if (selected) {
      const reconciled = reconcileCharacterDraft(detailRef.current, selected, currentDraft());
      loadBundle(selected, reconciled);
      void loadPersonality(selected.id).catch(failure);
      const saved = characterDraft(selected);
      if (Object.keys(saved).some((key) => reconciled[key as keyof CharacterDraft] !== saved[key as keyof CharacterDraft])) {
        setFeedback("최신 설정을 불러왔습니다. 저장하지 않은 입력은 유지했습니다. 내용을 확인한 뒤 저장해 주세요.");
      }
    }
  }
  useEffect(() => { void refresh().catch(failure); }, []);

  useModalDialog(editOpen, editDialogRef, editCloseButtonRef, closeEdit);
  useModalDialog(createOpen, createDialogRef, createCloseButtonRef, closeCreate);

  function closeEdit() {
    setEditOpen(false);
    setEditingId(undefined);
    setModalError("");
    setCreateFeedback("");
  }
  function openCreate() {
    setModalError(""); setError(""); setCreateFeedback("");
    setCreateOpen(true);
  }
  function closeCreate() {
    setCreateOpen(false);
    setModalError("");
  }
  async function openEditFor(id: string) {
    if (locked) return;
    setBusy(true);
    try {
      const item = await chatRequest<CharacterBundle>(`/characters/${id}`);
      loadBundle(item);
      await loadPersonality(id);
      setModalError(""); setError(""); setFeedback("");
      setEditingId(item.id);
      setEditOpen(true);
    } catch (reason) { failure(reason); } finally { setBusy(false); }
  }
  async function create(event: FormEvent) {
    event.preventDefault();
    const createModel = resolvedCreateModel();
    const createRig = createUsesCustom ? createRigPath.trim() : "";
    const validation = validateModelInput(createModel, createRig, "optional");
    if (validation) { setModalError(validation); return; }
    setBusy(true); setModalError("");
    try {
      const body = JSON.stringify({
        name, model_id: createModel, tone, system_prompt: systemPrompt,
        ...(createUsesCustom && createRig ? { rig_path: createRig } : {}),
        provider_id: providerId || null,
        voice: providerId && voice.trim() ? voice.trim() : null,
        style: providerId && voiceStyle.trim() ? voiceStyle.trim() : null,
        legacy_persona_id: mapLegacy ? legacy?.persona_id : null,
      });
      if (registration.current?.body !== body) registration.current = { body, key: crypto.randomUUID() };
      const item = await chatRequest<CharacterBundle>("/characters", { method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": registration.current.key }, body });
      setName(""); setMapLegacy(false); setCreateFeedback(""); registration.current = null;
      setCustomModelId(""); setCreateRigPath("");
      await refresh(); await loadPersonality(item.id).catch(failure);
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setBusy(false); }
  }
  async function updateModelSettings(event: FormEvent) {
    event.preventDefault(); if (!detail) return;
    const nextModel = resolvedUpdateModel();
    if (!MODEL_ID_PATTERN.test(nextModel)) {
      setModalError("모델 ID는 소문자·숫자·하이픈 형식(^[a-z0-9][a-z0-9-]{0,63}$, 최대 64자)으로 입력해 주세요.");
      return;
    }
    const nextPath = updatePath.trim() || defaultRigPath(nextModel);
    const validation = validateModelInput(nextModel, nextPath, "required");
    if (validation) { setModalError(validation); return; }
    setBusy(true); setModalError("");
    try {
      const item = await chatRequest<CharacterBundle>(`/characters/${detail.id}/model`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ expected_version: detail.version, model_id: nextModel, rig_path: nextPath }) });
      loadBundle(item, { ...reconcileCharacterDraft(detail, item, currentDraft()), modelId: item.live2d.model_id, rigPath: item.live2d.rig_path });
      setItems((previous) => previous.map((entry) => entry.id === item.id ? item : entry));
      void activeCharacterState.refresh();
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setBusy(false); }
  }
  async function activateCharacter() {
    if (!detail) return;
    const target = detail;
    const expectedActive = activeCharacterState.bundle;
    setBusy(true); setModalError(""); setFeedback("");
    try {
      await preloadAvatarModel(resolveCharacterAvatarModel(target));
    } catch (reason) {
      setModalError(
        reason instanceof AvatarAdapterError
          ? `아바타를 미리 불러오지 못했습니다. (${reason.code})`
          : "아바타를 미리 불러오지 못했습니다.",
      );
      setBusy(false);
      return;
    }
    try {
      const body = JSON.stringify({
        expected_version: expectedActive?.active.version ?? 1,
        expected_epoch: expectedActive?.active.epoch ?? 1,
        expected_bundle_version: target.version,
      });
      if (!activation.current || activation.current.targetId !== target.id || activation.current.body !== body) {
        activation.current = { targetId: target.id, body, key: crypto.randomUUID() };
      }
      const idempotencyKey = activation.current.key;
      const response = await chatRequest<ActiveCharacterBundle>(`/characters/${target.id}/activate`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
        body,
      });
      activation.current = null;
      const normalized = normalizeActiveCharacterBundle(response);
      if (normalized) {
        notifyCharacterChanged(characterChangedPayloadFromBundle(
          normalized,
          expectedActive ? characterIdentityFromBundle(expectedActive) : null,
          0,
          conversationIdRef.current ?? "",
        ));
      }
      try {
        await activeCharacterState.refresh();
        await refresh();
      } catch {
        // A post-switch refresh failure must not be reported as an activation failure.
      }
      setFeedback("활성 캐릭터로 설정했습니다. 대화 화면에서 새 캐릭터가 표시됩니다.");
    } catch (reason) {
      if (reason instanceof ChatRequestError) {
        if (reason.status === 400) {
          activation.current = null;
          setModalError(failureMessage(reason));
        } else if (reason.status === 409) {
          activation.current = null;
          await activeCharacterState.refresh();
          await refresh().catch(() => {});
          setModalError(failureMessage(reason));
        } else {
          setModalError(failureMessage(reason));
        }
      } else {
        setModalError("전환 결과를 확인할 수 없습니다. 다시 시도해 주세요.");
      }
    } finally { setBusy(false); }
  }
  async function fillFromCard(target: "create" | "edit") {
    const card = target === "create" ? systemPrompt : editSystemPrompt;
    if (!card.trim()) return;
    setFilling(target); setError(""); setFeedback(""); setCreateFeedback("");
    try {
      const result = await chatRequest<CharacterCardFill>("/characters/card-fill", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ character_card: card }),
      }, 120000);
      if (target === "create") {
        setTone(result.tone);
        setCreateFeedback("캐릭터 카드로 성격 말투를 채웠습니다. 내용을 확인한 뒤 저장해 주세요.");
      } else {
        setEditTone(result.tone);
        setFeedback("캐릭터 카드로 성격 말투를 채웠습니다. 내용을 확인한 뒤 각 설정을 저장해 주세요.");
      }
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setFilling(null); }
  }
  async function updatePersonality(event: FormEvent) {
    event.preventDefault(); if (!detail) return; setBusy(true); setModalError("");
    try {
      const item = await chatRequest<CharacterBundle>(`/characters/${detail.id}/personality`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ expected_version: detail.version, tone: editTone, system_prompt: editSystemPrompt }) });
      loadBundle(item, { ...reconcileCharacterDraft(detail, item, currentDraft()), tone: item.personality.tone, systemPrompt: item.personality.system_prompt ?? "" });
      setItems((previous) => previous.map((entry) => entry.id === item.id ? item : entry));
      setFeedback("성격 설정을 저장했습니다.");
      void activeCharacterState.refresh();
      void loadPersonality(item.id).catch(failure);
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setBusy(false); }
  }
  async function updateVoice(event: FormEvent) {
    event.preventDefault(); if (!detail) return; setBusy(true); setModalError("");
    try {
      const item = await chatRequest<CharacterBundle>(`/characters/${detail.id}/voice`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
        expected_version: detail.version,
        provider_id: editProviderId || null,
        voice: editProviderId && editVoice.trim() ? editVoice.trim() : null,
        style: editProviderId && editVoiceStyle.trim() ? editVoiceStyle.trim() : null,
      }) });
      loadBundle(item, {
        ...reconcileCharacterDraft(detail, item, currentDraft()),
        providerId: item.voice.provider_id ?? "",
        voice: item.voice.voice ?? "",
        style: item.voice.style ?? "",
      });
      setItems((previous) => previous.map((entry) => entry.id === item.id ? item : entry));
      setFeedback("음성 설정을 저장했습니다.");
      void activeCharacterState.refresh();
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setBusy(false); }
  }
  async function saveTraits(event: FormEvent) {
    event.preventDefault(); if (!detail || !traitsState) return; setBusy(true); setModalError(""); setTraitsFeedback("");
    try {
      const state = await chatRequest<PersonalityState>(`/characters/${detail.id}/personality/traits`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          expected_version: traitsState.version,
          traits: {
            tone_tags: splitItems(editTags),
            tastes: splitItems(editTastes),
            habits: splitItems(editHabits),
            relationship: { warmth: editWarmth, playfulness: editPlayfulness, formality: editFormality },
          },
          reason: "user edit",
        }),
      });
      setTraitsState(state);
      await loadPersonality(detail.id);
      setTraitsFeedback("성격 변화를 저장했습니다.");
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setBusy(false); }
  }
  async function restoreTraits(version: number) {
    if (!detail || !traitsState) return; setBusy(true); setModalError(""); setTraitsFeedback("");
    try {
      await chatRequest<PersonalityState>(`/characters/${detail.id}/personality/traits/history/${version}/restore`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_version: traitsState.version }),
      });
      await loadPersonality(detail.id);
      setTraitsFeedback(`성격 변화 v${version}을 복원했습니다.`);
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setBusy(false); }
  }
  async function restoreBase(version: number) {
    if (!detail) return; setBusy(true); setModalError(""); setTraitsFeedback("");
    try {
      await chatRequest<BasePersonalityVersion>(`/characters/${detail.id}/personality/base/history/${version}/restore`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_version: detail.version }),
      });
      await refresh();
      setTraitsFeedback(`베이스 v${version}을 복원했습니다.`);
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setBusy(false); }
  }
  async function calibratePersonality() {
    if (!detail) return; setBusy(true); setCalibrating(true); setModalError(""); setTraitsFeedback("");
    try {
      const record = await chatRequest<CalibrationRecord>(`/characters/${detail.id}/personality/calibrate`, {
        method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({ expected_version: detail.version, tone: editTone, system_prompt: editSystemPrompt }),
      });
      await refresh();
      setTraitsFeedback(record.proposed_tone ? `중립 보정을 적용했습니다: ${record.proposed_tone}` : "중립 보정을 적용했습니다.");
    } catch (reason) { setModalError(failureMessage(reason)); } finally { setBusy(false); setCalibrating(false); }
  }
  function changeEditProvider(next: string) {
    if (next === editProviderId) return;
    setEditProviderId(next);
    setEditVoice("");
    setEditVoiceStyle("");
  }
  function changeCreateProvider(next: string) {
    if (next === providerId) return;
    setProviderId(next);
    setVoice("");
    setVoiceStyle("");
  }
  const editSource = sources.find((source) => source.id === editProviderId);
  const createSource = sources.find((source) => source.id === providerId);
  const activeCharacter = items.find((item) => item.id === activeId);
  return <div className="character-settings">
    <div className="settings-grid">
    <section className="provider-section settings-grid-span" aria-label="등록된 캐릭터">
      <div className="provider-section-header">
        <h2>캐릭터</h2>
        <Button type="button" variant="primary" size="sm" className="provider-add-button" disabled={locked} onClick={openCreate} aria-label="새 캐릭터 등록" title="새 캐릭터 등록">+</Button>
      </div>
      {error && <p role="alert">{error}</p>}
      <Button type="button" size="sm" hug disabled={locked} onClick={() => { setBusy(true); void refresh().catch(failure).finally(() => setBusy(false)); }}>새로고침</Button>
      <ul className="character-grid">{items.map((item) => <li key={item.id} className="character-card">
        <button type="button" className="character-card-button" disabled={locked} onClick={() => void openEditFor(item.id)} aria-label={`${item.name} 수정`}>
          <span className="character-thumb">
            <CharacterThumbnail character={item} />
            {activeId === item.id && <span className="character-active-dot" aria-label="활성" role="img" />}
            <span className="character-thumb-overlay">{item.name} (v{item.version})</span>
          </span>
        </button>
      </li>)}</ul>
      {detail && <span hidden data-character-id={detail.id} data-bundle-version={detail.version} />}
    </section>

    <section className="provider-section character-active-summary" aria-label="전역 활성 캐릭터">
      <div className="provider-section-header">
        <h2>전역 활성 캐릭터</h2>
      </div>
      {activeCharacter ? (
        <>
          <p className="character-active-name">
            <strong>{activeCharacter.name}</strong>{" "}
            <span className="provider-meta">v{activeCharacter.version}</span>
          </p>
          <p className="provider-meta">성격 말투: {activeCharacter.personality.tone}</p>
          <p className="provider-meta">Live2D: {modelCredit(activeCharacter.live2d.model_id)}</p>
          <p className="provider-meta">
            캐릭터 카드:{" "}
            {activeCharacter.personality.system_prompt
              ? activeCharacter.personality.system_prompt.slice(0, 160)
              : "설정하지 않음"}
          </p>
          <Button
            size="sm"
            variant="ghost"
            hug
            disabled={locked}
            onClick={() => void openEditFor(activeCharacter.id)}
          >
            활성 캐릭터 편집
          </Button>
        </>
      ) : (
        <p className="provider-meta">활성 캐릭터가 없습니다. 캐릭터를 등록하고 활성화해 주세요.</p>
      )}
    </section>

    {activeCharacter && !editOpen && (
      <section
        className="provider-section settings-grid-span"
        aria-label="활성 캐릭터 음성"
      >
        <h2>음성 · 표현</h2>
        <CharacterSpeechPanel
          key={`speech-page-${activeCharacter.id}`}
          characterId={activeCharacter.id}
          disabled={locked}
        />
        <SpeechPreviewPanel
          key={`preview-page-${activeCharacter.id}`}
          characterId={activeCharacter.id}
          disabled={locked}
        />
      </section>
    )}

    {createOpen && <div className="provider-modal-backdrop" role="presentation" onClick={(event) => { if (event.target === event.currentTarget) closeCreate(); }}>
      <section ref={createDialogRef} className="provider-modal character-modal" role="dialog" aria-modal="true" aria-labelledby="character-create-title">
        <div className="provider-modal-header">
          <h2 id="character-create-title">캐릭터 등록</h2>
          <Button ref={createCloseButtonRef} type="button" size="sm" className="chip" onClick={closeCreate} aria-label="캐릭터 등록 닫기">닫기</Button>
        </div>
        {modalError && <p role="alert">{modalError}</p>}
        <form className="character-create-form" onSubmit={(event) => void create(event)}>
          <label>이름<input required disabled={locked} maxLength={128} value={name} onChange={(e) => setName(e.target.value)} /></label>
          <label>Live2D 모델<select aria-label="Live2D 모델" disabled={locked} value={modelId} onChange={(e) => setModelId(e.target.value)}>
            {USER_AVATAR_MODELS.map((m) => <option key={m.id} value={m.id}>{modelCredit(m.id)}</option>)}
            <option value={CUSTOM_MODEL}>-- 직접 입력 (신규 캐릭터팩) --</option>
          </select></label>
          {createUsesCustom && <label>캐릭터팩 모델 ID<input aria-label="캐릭터팩 모델 ID" disabled={locked} value={customModelId} onChange={(e) => setCustomModelId(e.target.value)} placeholder="예: custom-pack-01" maxLength={64} /></label>}
          {createUsesCustom && <label>리깅 경로 (선택)<input aria-label="리깅 경로" disabled={locked} value={createRigPath} onChange={(e) => setCreateRigPath(e.target.value)} placeholder={defaultRigPath(resolvedCreateModel() || "model-id")} /></label>}
          <p className="provider-meta">모델 ID는 소문자·숫자·하이픈 형식(^[a-z0-9][a-z0-9-]&#123;0,63&#125;$, 최대 64자)입니다. 리깅 경로는 /models/&lt;모델&gt;/&lt;파일&gt;.json 형식이며 비워두면 /models/&lt;모델 ID&gt;/rig.json을 사용합니다. 번들 외 캐릭터팩도 등록·설정 후 즉시 사용할 수 있습니다.</p>
          <label>성격 말투<input required disabled={locked} maxLength={500} value={tone} onChange={(e) => setTone(e.target.value)} /></label>
          <label>캐릭터 카드<textarea disabled={locked} rows={8} maxLength={16000} value={systemPrompt} onChange={(e) => setSystemPrompt(e.target.value)} placeholder="캐릭터의 배경스토리, 초기 설정과 기본 성격을 입력하세요." /></label>
          <Button type="button" size="sm" hug disabled={locked || !systemPrompt.trim()} onClick={() => void fillFromCard("create")}>{filling === "create" ? "채우는 중…" : "캐릭터 카드로 성격 말투 채우기"}</Button>
          <p className="provider-meta">캐릭터 카드는 이 캐릭터 Personality의 베이스로 저장됩니다. 캐릭터 카드 내용을 바탕으로 성격 말투를 채울 수 있으며, 채운 값은 저장 전에 확인·수정할 수 있습니다. 말하기 스타일은 provider별 적용 방법 연구가 완료될 때까지 자동 채움에서 제외되므로 직접 입력해 주세요.</p>
          {createFeedback && <p role="status">{createFeedback}</p>}
          <label>음성 Provider<select disabled={locked} value={providerId} onChange={(e) => changeCreateProvider(e.target.value)}><option value="">음성 미설정</option>{sources.map((s) => <option key={s.id} value={s.id}>{s.provider_key}</option>)}</select></label>
          <label>음성 ID<input disabled={locked || !providerId} list="character-create-voices" maxLength={200} placeholder="비워두면 백엔드 기본 보이스" value={voice} onChange={(e) => setVoice(e.target.value)} /></label>
          <datalist id="character-create-voices">{createSource?.voices.map((item) => <option key={item} value={item} />)}</datalist>
          <label>말하기 스타일<input disabled={locked || !providerId} maxLength={200} placeholder="비워두면 스타일 미지정" value={voiceStyle} onChange={(e) => setVoiceStyle(e.target.value)} /></label>
          <p className="provider-meta">음성과 말하기 스타일은 캐릭터에 저장됩니다.{createSource ? ` 캐시된 보이스 ${createSource.voices.length}개.` : ""}</p>
          {legacy && <label><input type="checkbox" checked={mapLegacy} disabled={locked} onChange={(e) => setMapLegacy(e.target.checked)} />기존 대화의 인격 {legacy.persona_id}를 이 캐릭터에 연결합니다. 기존 말투와 일치해야 하며, 대화·경험은 그대로 유지됩니다.</label>}
          <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{busy ? "저장 중…" : "캐릭터 저장"}</Button>
        </form>
      </section>
    </div>}

    {editOpen && detail && editingId === detail.id && <div className="provider-modal-backdrop" role="presentation" onClick={(event) => { if (event.target === event.currentTarget) closeEdit(); }}>
      <section ref={editDialogRef} className="provider-modal character-modal" role="dialog" aria-modal="true" aria-labelledby="character-edit-title">
        <div className="provider-modal-header">
          <h2 id="character-edit-title">캐릭터 수정 · {detail.name} (v{detail.version})</h2>
          <Button ref={editCloseButtonRef} type="button" size="sm" className="chip" onClick={closeEdit} aria-label="캐릭터 수정 닫기">닫기</Button>
        </div>
        {modalError && <p role="alert">{modalError}</p>}
        <div className="character-activate-row">
          <Button type="button" variant="primary" size="sm" disabled={locked || activeId === detail.id} onClick={() => void activateCharacter()}>
            {activeId === detail.id ? "현재 활성 캐릭터" : "활성 캐릭터로 설정"}
          </Button>
          <p className="provider-meta">활성 캐릭터는 하나이며, 대화 화면에 표시되는 캐릭터가 이 캐릭터로 바뀝니다. 대기·실행 중인 대화가 있으면 전환할 수 없습니다.</p>
        </div>
        <dl className="character-meta"><dt>고정 ID</dt><dd>{detail.id}</dd><dt>Live2D</dt><dd>{modelCredit(detail.live2d.model_id)}<br />{detail.live2d.rig_path}</dd><dt>성격</dt><dd>{detail.personality.tone} · core v{detail.personality.core_version}</dd><dt>캐릭터 카드</dt><dd className="personality-base-text">{detail.personality.system_prompt || "설정하지 않음"}</dd><dt>음성</dt><dd>{sources.find((source) => source.id === detail.voice.provider_id)?.provider_key ?? detail.voice.provider_id ?? "음성 미설정"} · {detail.voice.voice ?? "소스 기본 음성"} · 말하기 스타일 {detail.voice.style ?? "미설정"}</dd><dt>인격 ID</dt><dd>{detail.persona_id}</dd></dl>
        <form className="character-create-form" aria-label="성격 설정 수정" onSubmit={(event) => void updatePersonality(event)}>
          <h3>성격 설정 수정</h3>
          <label>성격 말투 수정<input required disabled={locked} maxLength={500} value={editTone} onChange={(e) => setEditTone(e.target.value)} /></label>
          <label>캐릭터 카드 수정<textarea disabled={locked} rows={8} maxLength={16000} value={editSystemPrompt} onChange={(e) => setEditSystemPrompt(e.target.value)} /></label>
          <Button type="button" size="sm" hug disabled={locked || !editSystemPrompt.trim()} onClick={() => void fillFromCard("edit")}>{filling === "edit" ? "채우는 중…" : "캐릭터 카드로 성격 말투 채우기"}</Button>
          <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{busy ? "저장 중…" : "성격 설정 저장"}</Button>
          <p className="provider-meta">저장한 설정은 다음 대화부터 사용됩니다. 대기·실행 중인 대화가 있으면 종료 후 저장해 주세요. 캐릭터 카드로 채운 값은 저장 전에 확인·수정할 수 있습니다.</p>
          <Button type="button" size="sm" hug disabled={locked || calibrating} onClick={() => void calibratePersonality()}>{calibrating ? "중립 보정 중…" : "중립 컨텍스트로 보정 실행"}</Button>
          <p className="provider-meta">보정은 기존 등록 LLM을 분리된 중립 컨텍스트로 호출하며 캐릭터 프롬프트·대화 이력·감정/성격 엔진·도구를 사용하지 않습니다. 실패·버전 경합 시 기존 설정을 유지합니다.</p>
          {feedback && <p role="status">{feedback}</p>}
        </form>
        <section className="character-create-form" aria-label="성격 변화 이력">
          <h3>성격 변화 이력 · 편집/복원</h3>
          {traitsFeedback && <p role="status">{traitsFeedback}</p>}
          {traitsState && <form onSubmit={(event) => void saveTraits(event)}>
            <label>말투 태그<input disabled={locked} placeholder="쉼표로 구분 (예: warm, calm)" value={editTags} onChange={(e) => setEditTags(e.target.value)} /></label>
            <label>취향<input disabled={locked} placeholder="쉼표로 구분" value={editTastes} onChange={(e) => setEditTastes(e.target.value)} /></label>
            <label>습관<input disabled={locked} placeholder="쉼표로 구분" value={editHabits} onChange={(e) => setEditHabits(e.target.value)} /></label>
            <div className="character-motion-row">
              <label>온기<input type="number" min={0} max={1} step={0.05} disabled={locked} value={editWarmth} onChange={(e) => setEditWarmth(Number(e.target.value))} /></label>
              <label>장난기<input type="number" min={0} max={1} step={0.05} disabled={locked} value={editPlayfulness} onChange={(e) => setEditPlayfulness(Number(e.target.value))} /></label>
              <label>격식<input type="number" min={0} max={1} step={0.05} disabled={locked} value={editFormality} onChange={(e) => setEditFormality(Number(e.target.value))} /></label>
            </div>
            <Button type="submit" variant="primary" size="sm" hug disabled={locked}>성격 변화 저장 (현재 v{traitsState.version})</Button>
            <p className="provider-meta">핵심 인격·정책은 바뀌지 않으며 일반 대화 경험에서 말투·취향·습관·관계 표현만 한도 내에서 점진적으로 변합니다.</p>
          </form>}
          <h4>변화 이력</h4>
          <ul>{traitsHistory.map((item) => <li key={item.version}>v{item.version} · {item.editor} · {item.reason || "사유 없음"} · 태그 {item.traits.tone_tags.join(", ") || "없음"} · 취향 {item.traits.tastes.join(", ") || "없음"} · 습관 {item.traits.habits.join(", ") || "없음"} <Button type="button" variant="ghost" size="sm" disabled={busy || !traitsState || item.version === traitsState.version} onClick={() => void restoreTraits(item.version)}>이 버전 복원</Button></li>)}</ul>
          <h4>베이스 이력</h4>
          <ul>{baseHistory.map((item) => <li key={item.version}>v{item.version} · {item.editor} · {item.reason || "사유 없음"} · {item.tone} · {item.system_prompt ? `${item.system_prompt.slice(0, 80)}${item.system_prompt.length > 80 ? "…" : ""}` : "System prompt 없음"} <Button type="button" variant="ghost" size="sm" disabled={locked} onClick={() => void restoreBase(item.version)}>이 버전 복원</Button></li>)}</ul>
          <h4>보정 이력</h4>
          <ul>{calibrations.map((item) => <li key={item.id}>{item.status} · v{item.expected_version} · 입력 {item.input_tone} → {item.proposed_tone ?? "없음"} · {item.error_code ?? `적용 v${item.applied_character_version ?? "-"}`}</li>)}</ul>
        </section>
        <form className="character-create-form" aria-label="음성 설정 수정" onSubmit={(event) => void updateVoice(event)}>
          <h3>음성 설정 수정</h3>
          <label>음성 Provider<select disabled={locked} value={editProviderId} onChange={(e) => changeEditProvider(e.target.value)}><option value="">음성 미설정</option>{sources.map((s) => <option key={s.id} value={s.id}>{s.provider_key}</option>)}</select></label>
          <label>음성 ID<input disabled={locked || !editProviderId} list="character-edit-voices" maxLength={200} placeholder="비워두면 백엔드 기본 보이스" value={editVoice} onChange={(e) => setEditVoice(e.target.value)} /></label>
          <datalist id="character-edit-voices">{editSource?.voices.map((item) => <option key={item} value={item} />)}</datalist>
          <label>말하기 스타일<input disabled={locked || !editProviderId} maxLength={200} placeholder="비워두면 스타일 미지정" value={editVoiceStyle} onChange={(e) => setEditVoiceStyle(e.target.value)} /></label>
          <p className="provider-meta">음성과 말하기 스타일은 이 캐릭터에 저장됩니다. 말하기 스타일은 선택한 TTS 모델이 지원하는 경우에만 적용됩니다. 단어 타이밍은 현재 지원하지 않습니다.{editSource ? ` 캐시된 보이스 ${editSource.voices.length}개.` : ""}</p>
          <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{busy ? "저장 중…" : "음성 설정 저장"}</Button>
        </form>
        <CharacterSpeechPanel key={`speech-${detail.id}`} characterId={detail.id} disabled={locked} sources={sources} />
        <SpeechPreviewPanel key={`preview-${detail.id}`} characterId={detail.id} disabled={locked} />
        <form className="character-create-form" aria-label="모델 업데이트" onSubmit={(event) => void updateModelSettings(event)}>
          <h3>모델 업데이트</h3>
          <label>업데이트 모델<select aria-label="업데이트 모델" disabled={locked} value={updateModel} onChange={(e) => changeUpdateModel(e.target.value)}>
            {USER_AVATAR_MODELS.map((m) => <option key={m.id} value={m.id}>{modelCredit(m.id)}</option>)}
            <option value={CUSTOM_MODEL}>-- 직접 입력 (신규 캐릭터팩) --</option>
          </select></label>
          {updateUsesCustom && <label>캐릭터팩 모델 ID<input aria-label="업데이트 캐릭터팩 모델 ID" disabled={locked} value={customUpdateModel} onChange={(e) => setCustomUpdateModel(e.target.value)} placeholder="예: custom-pack-01" maxLength={64} /></label>}
          {updateUsesCustom && <p className="provider-meta">모델 ID는 소문자·숫자·하이픈 형식(^[a-z0-9][a-z0-9-]&#123;0,63&#125;$, 최대 64자)입니다.</p>}
          <label>모델 경로<input aria-label="모델 경로" disabled={locked} value={updatePath} onChange={(e) => changeUpdatePath(e.target.value)} placeholder={defaultRigPath(resolvedUpdateModel() || "model-id")} /></label>
          <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{busy ? "저장 중…" : "모델 업데이트"}</Button>
          <p className="provider-meta">리깅 경로는 /models/&lt;모델&gt;/&lt;파일&gt;.json 형식이며 비워두면 /models/&lt;모델 ID&gt;/rig.json을 사용합니다.</p>
          <p>같은 캐릭터의 모델 업데이트는 ID와 대화를 보존합니다. 번들 외 캐릭터팩도 등록·설정 후 즉시 사용할 수 있습니다. 대기·실행 중 대화가 있으면 업데이트할 수 없습니다.</p>
        </form>
        <section className="character-memory-section" aria-label="캐릭터 기억">
          <MemoryPanel scope={{ kind: "character", characterId: detail.id, characterName: detail.name }} />
        </section>
      </section>
    </div>}

    <section className="provider-section" aria-label="모션 설정"><h2>모션 설정</h2><Button type="button" size="sm" hug className="chip" aria-pressed={reducedMotion} onClick={() => setReducedMotion(!reducedMotion)}>{reducedMotion ? "모션 감소 켜짐" : "모션 감소"}</Button><p className="provider-meta">OS의 모션 감소 설정을 기본으로 따릅니다.</p></section>
    <section className="provider-section" aria-label="표현 설정"><h2>표현 설정</h2>
      <label htmlFor="expression-intensity">표현 강도</label>
      <div className="character-motion-row">
        <input id="expression-intensity" type="range" min={0} max={100} step={5} value={Math.round(intensity * 100)} aria-valuetext={`${Math.round(intensity * 100)}%`} onChange={(event) => setIntensity(Number(event.target.value) / 100)} />
        <span>{Math.round(intensity * 100)}%</span>
      </div>
      <p className="provider-meta">대화 맥락에 따른 아바타 표정과 음성 스타일의 강도를 조절합니다.{saving ? " 저장 중…" : expressionError ? " 서버에 저장하지 못했습니다. 로컬 설정을 유지합니다." : ""}</p>
    </section>
    <section className="provider-section settings-grid-span" aria-label="공통 기억">
      <h2>공통 기억</h2>
      <MemoryPanel scope={{ kind: "shared" }} />
    </section>
    </div>
  </div>;
}
