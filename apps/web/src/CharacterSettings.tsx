import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { preloadAvatarModel } from "@pda/live2d-adapter";
import { USER_AVATAR_MODELS, resolveCharacterDisplayName } from "./avatarModels";
import { resolveCharacterAvatarModel } from "./avatarPreferences";
import { t as translate, useI18n } from "./i18n/store.ts";
import type { I18n } from "./i18n/store.ts";
import type { SupportedLocale } from "./i18n/types.ts";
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
import { applyCardFillDraft, characterDraft, copyTextToClipboard, reconcileCharacterDraft } from "./characterDraft";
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

function modelCredit(modelId: string, t: I18n["t"], locale: SupportedLocale): string {
  const model = USER_AVATAR_MODELS.find((item) => item.id === modelId);
  return model
    ? `${resolveCharacterDisplayName(model.name, { modelId: model.id, locale })} · ${model.attribution} · ${model.license}`
    : t("character.model.customPack", { modelId });
}

function thumbnailUrl(character: CharacterBundle): string | undefined {
  return USER_AVATAR_MODELS.find((model) => model.id === character.live2d.model_id)?.avatarUrl;
}

function failureMessage(reason: unknown, t: I18n["t"]): string {
  return reason instanceof ChatRequestError && reason.message
    ? reason.message
    : t("character.error.loadFallback");
}

export function calibrationStatusLabel(
  status: string,
  t: I18n["t"] = translate,
): string {
  if (status === "applied") return t("personality.calibration.status.applied");
  if (status === "succeeded") return t("personality.calibration.status.succeeded");
  if (status === "failed" || status === "error") return t("personality.calibration.status.failed");
  if (status === "pending" || status === "running") return t("personality.calibration.status.running");
  return t("personality.calibration.status.processed");
}

function CharacterThumbnail({ character }: { character: CharacterBundle }) {
  const { locale } = useI18n();
  const displayName = resolveCharacterDisplayName(character.name, {
    modelId: character.live2d.model_id,
    locale,
  });
  const url = thumbnailUrl(character);
  const [failed, setFailed] = useState(false);
  if (!url || failed) {
    return <span className="character-thumb-placeholder" aria-hidden="true">{displayName.slice(0, 1)}</span>;
  }
  return <img src={url} alt="" className="character-thumb-image" loading="lazy" onError={() => setFailed(true)} />;
}

export function CharacterSettings() {
  const { t, locale } = useI18n();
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
  const [voiceStyleDescription, setVoiceStyleDescription] = useState("");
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
  const [editVoiceStyleDescription, setEditVoiceStyleDescription] = useState("");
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
  const displayName = (item: Pick<CharacterBundle, "name" | "live2d">) =>
    resolveCharacterDisplayName(item.name, { modelId: item.live2d.model_id, locale });
  const failure = (reason: unknown) => setError(failureMessage(reason, t));
  const currentDraft = (): CharacterDraft => ({
    tone: editTone, systemPrompt: editSystemPrompt, modelId: resolvedUpdateModel(), rigPath: updatePath,
    providerId: editProviderId, voice: editVoice, style: editVoiceStyle,
    voiceStyleDescription: editVoiceStyleDescription,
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
    setEditVoiceStyleDescription(draft.voiceStyleDescription);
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
      return t("character.validation.modelId");
    }
    const rigPathInvalid = rigPathMode === "required"
      ? !RIG_PATH_PATTERN.test(rigPathValue)
      : Boolean(rigPathValue) && !RIG_PATH_PATTERN.test(rigPathValue);
    if (rigPathInvalid) {
      return t("character.validation.modelPath");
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
        setFeedback(t("character.feedback.refreshed"));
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
        voice_style_description: voiceStyleDescription.trim() || null,
        legacy_persona_id: mapLegacy ? legacy?.persona_id : null,
      });
      if (registration.current?.body !== body) registration.current = { body, key: crypto.randomUUID() };
      const item = await chatRequest<CharacterBundle>("/characters", { method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": registration.current.key }, body });
      setName(""); setMapLegacy(false); setCreateFeedback(""); registration.current = null;
      setCustomModelId(""); setCreateRigPath(""); setVoiceStyleDescription("");
      await refresh(); await loadPersonality(item.id).catch(failure);
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setBusy(false); }
  }
  async function updateModelSettings(event: FormEvent) {
    event.preventDefault(); if (!detail) return;
    const nextModel = resolvedUpdateModel();
    if (!MODEL_ID_PATTERN.test(nextModel)) {
      setModalError(t("character.validation.modelId"));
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
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setBusy(false); }
  }
  async function activateCharacter() {
    if (!detail) return;
    const target = detail;
    const expectedActive = activeCharacterState.bundle;
    setBusy(true); setModalError(""); setFeedback("");
    try {
      await preloadAvatarModel(resolveCharacterAvatarModel(target));
    } catch {
      setModalError(t("character.error.avatarPreload"));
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
      setFeedback(t("character.feedback.activated"));
    } catch (reason) {
      if (reason instanceof ChatRequestError) {
        if (reason.status === 400) {
          activation.current = null;
          setModalError(failureMessage(reason, t));
        } else if (reason.status === 409) {
          activation.current = null;
          await activeCharacterState.refresh();
          await refresh().catch(() => {});
          setModalError(failureMessage(reason, t));
        } else {
          setModalError(failureMessage(reason, t));
        }
      } else {
        setModalError(t("character.error.activationUnknown"));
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
        const next = applyCardFillDraft({ tone, voiceStyleDescription }, result);
        setTone(next.tone);
        setVoiceStyleDescription(next.voiceStyleDescription);
        setCreateFeedback(t("personality.feedback.cardFilledCreate"));
      } else {
        const next = applyCardFillDraft(
          { tone: editTone, voiceStyleDescription: editVoiceStyleDescription },
          result,
        );
        setEditTone(next.tone);
        setEditVoiceStyleDescription(next.voiceStyleDescription);
        setFeedback(t("personality.feedback.cardFilledEdit"));
      }
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setFilling(null); }
  }
  async function copyVoiceStyleDescription(value: string, target: "create" | "edit") {
    const outcome = await copyTextToClipboard(value);
    if (outcome === "empty") return;
    if (outcome === "failed") {
      setModalError(t("character.error.copyFailed"));
      return;
    }
    if (target === "create") setCreateFeedback(t("character.feedback.voiceStyleDescriptionCopied"));
    else setFeedback(t("character.feedback.voiceStyleDescriptionCopied"));
  }
  async function updatePersonality(event: FormEvent) {
    event.preventDefault(); if (!detail) return; setBusy(true); setModalError("");
    try {
      const item = await chatRequest<CharacterBundle>(`/characters/${detail.id}/personality`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ expected_version: detail.version, tone: editTone, system_prompt: editSystemPrompt, voice_style_description: editVoiceStyleDescription.trim() || null }) });
      loadBundle(item, { ...reconcileCharacterDraft(detail, item, currentDraft()), tone: item.personality.tone, systemPrompt: item.personality.system_prompt ?? "", voiceStyleDescription: item.voice.voice_style_description ?? "" });
      setItems((previous) => previous.map((entry) => entry.id === item.id ? item : entry));
      setFeedback(t("personality.feedback.saved"));
      void activeCharacterState.refresh();
      void loadPersonality(item.id).catch(failure);
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setBusy(false); }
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
      setFeedback(t("character.feedback.voiceSaved"));
      void activeCharacterState.refresh();
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setBusy(false); }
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
      setTraitsFeedback(t("personality.feedback.traitsSaved"));
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setBusy(false); }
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
      setTraitsFeedback(t("personality.feedback.traitsRestored", { version }));
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setBusy(false); }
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
      setTraitsFeedback(t("personality.feedback.baseRestored", { version }));
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setBusy(false); }
  }
  async function calibratePersonality() {
    if (!detail) return; setBusy(true); setCalibrating(true); setModalError(""); setTraitsFeedback("");
    try {
      const record = await chatRequest<CalibrationRecord>(`/characters/${detail.id}/personality/calibrate`, {
        method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({ expected_version: detail.version, tone: editTone, system_prompt: editSystemPrompt }),
      });
      await refresh();
      setTraitsFeedback(record.proposed_tone ? t("personality.feedback.calibratedWithTone", { tone: record.proposed_tone }) : t("personality.feedback.calibrated"));
    } catch (reason) { setModalError(failureMessage(reason, t)); } finally { setBusy(false); setCalibrating(false); }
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
    <section className="provider-section settings-grid-span" aria-label={t("character.list.aria")}>
      <div className="provider-section-header">
        <h2>{t("character.title")}</h2>
        <Button type="button" variant="primary" size="sm" className="provider-add-button" disabled={locked} onClick={openCreate} aria-label={t("character.create.open")} title={t("character.create.open")}>+</Button>
      </div>
      {error && <p role="alert">{error}</p>}
      <Button type="button" size="sm" hug disabled={locked} onClick={() => { setBusy(true); void refresh().catch(failure).finally(() => setBusy(false)); }}>{t("character.refresh")}</Button>
      <ul className="character-grid">{items.map((item) => <li key={item.id} className="character-card">
        <button type="button" className="character-card-button" disabled={locked} onClick={() => void openEditFor(item.id)} aria-label={t("character.edit.aria", { name: displayName(item) })}>
          <span className="character-thumb">
            <CharacterThumbnail character={item} />
            {activeId === item.id && <span className="character-active-dot" aria-label={t("character.badge.active")} role="img" />}
            <span className="character-thumb-overlay">{t("character.list.versionLabel", { name: displayName(item), version: item.version })}</span>
          </span>
        </button>
      </li>)}</ul>
      {detail && <span hidden data-character-id={detail.id} data-bundle-version={detail.version} />}
    </section>

    <section className="provider-section character-active-summary" aria-label={t("character.active.title")}>
      <div className="provider-section-header">
        <h2>{t("character.active.title")}</h2>
      </div>
      {activeCharacter ? (
        <>
          <p className="character-active-name">
            <strong>{displayName(activeCharacter)}</strong>{" "}
            <span className="provider-meta">v{activeCharacter.version}</span>
          </p>
          <p className="provider-meta">{t("character.active.tone", { tone: activeCharacter.personality.tone })}</p>
          <p className="provider-meta">{t("character.active.avatar", { avatar: modelCredit(activeCharacter.live2d.model_id, t, locale) })}</p>
          <p className="provider-meta">
            {t("character.active.cardLabel")}{" "}
            {activeCharacter.personality.system_prompt
              ? activeCharacter.personality.system_prompt.slice(0, 160)
              : t("character.value.unset")}
          </p>
          <Button
            size="sm"
            variant="ghost"
            hug
            disabled={locked}
            onClick={() => void openEditFor(activeCharacter.id)}
          >
            {t("character.active.edit")}
          </Button>
        </>
      ) : (
        <p className="provider-meta">{t("character.active.empty")}</p>
      )}
    </section>

    {activeCharacter && !editOpen && (
      <section
        className="provider-section settings-grid-span"
        aria-label={t("character.active.speechAria")}
      >
        <h2>{t("character.speech.title")}</h2>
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
          <h2 id="character-create-title">{t("character.create.title")}</h2>
          <Button ref={createCloseButtonRef} type="button" size="sm" className="chip" onClick={closeCreate} aria-label={t("character.create.closeAria")}>{t("character.close")}</Button>
        </div>
        {modalError && <p role="alert">{modalError}</p>}
        <form className="character-create-form" onSubmit={(event) => void create(event)}>
          <label>{t("character.field.name")}<input required disabled={locked} maxLength={128} value={name} onChange={(e) => setName(e.target.value)} /></label>
          <label>{t("character.field.avatarModel")}<select aria-label={t("character.field.avatarModel")} disabled={locked} value={modelId} onChange={(e) => setModelId(e.target.value)}>
            {USER_AVATAR_MODELS.map((m) => <option key={m.id} value={m.id}>{modelCredit(m.id, t, locale)}</option>)}
            <option value={CUSTOM_MODEL}>{t("character.model.customOption")}</option>
          </select></label>
          {createUsesCustom && <label>{t("character.field.packModelId")}<input aria-label={t("character.field.packModelId")} disabled={locked} value={customModelId} onChange={(e) => setCustomModelId(e.target.value)} placeholder={t("character.placeholder.modelIdExample")} maxLength={64} /></label>}
          {createUsesCustom && <label>{t("character.field.modelPathOptional")}<input aria-label={t("character.field.modelPath")} disabled={locked} value={createRigPath} onChange={(e) => setCreateRigPath(e.target.value)} placeholder={defaultRigPath(resolvedCreateModel() || "model-id")} /></label>}
          <p className="provider-meta">{t("character.create.modelNote")}</p>
          <label>{t("character.field.tone")}<input required disabled={locked} maxLength={500} value={tone} onChange={(e) => setTone(e.target.value)} /></label>
          <label>{t("character.field.characterCard")}<textarea disabled={locked} rows={8} maxLength={16000} value={systemPrompt} onChange={(e) => setSystemPrompt(e.target.value)} placeholder={t("character.placeholder.characterCard")} /></label>
          <Button type="button" size="sm" hug disabled={locked || !systemPrompt.trim()} onClick={() => void fillFromCard("create")}>{filling === "create" ? t("personality.button.filling") : t("personality.button.fillFromCard")}</Button>
          <p className="provider-meta">{t("personality.cardFill.note")}</p>
          {createFeedback && <p role="status">{createFeedback}</p>}
          <div className="character-field">
            <div className="character-field-header">
              <label htmlFor="character-create-voice-style-description">{t("character.field.voiceStyleDescription")}</label>
              <Button type="button" variant="secondary" size="sm" hug aria-label={t("character.button.copyVoiceStyleDescriptionAria")} disabled={locked || !voiceStyleDescription.trim()} onClick={() => void copyVoiceStyleDescription(voiceStyleDescription, "create")}>{t("character.button.copyVoiceStyleDescription")}</Button>
            </div>
            <textarea id="character-create-voice-style-description" rows={4} maxLength={2000} disabled={locked} value={voiceStyleDescription} onChange={(e) => setVoiceStyleDescription(e.target.value)} placeholder={t("character.placeholder.voiceStyleDescription")} />
          </div>
          <label>{t("character.field.voiceSource")}<select disabled={locked} value={providerId} onChange={(e) => changeCreateProvider(e.target.value)}><option value="">{t("character.value.voiceUnset")}</option>{sources.map((s) => <option key={s.id} value={s.id}>{s.provider_key}</option>)}</select></label>
          <label>{t("character.field.voiceId")}<input disabled={locked || !providerId} list="character-create-voices" maxLength={200} placeholder={t("character.placeholder.voiceId")} value={voice} onChange={(e) => setVoice(e.target.value)} /></label>
          <datalist id="character-create-voices">{createSource?.voices.map((item) => <option key={item} value={item} />)}</datalist>
          <label>{t("character.field.speakingStyle")}<input disabled={locked || !providerId} maxLength={200} placeholder={t("character.placeholder.speakingStyle")} value={voiceStyle} onChange={(e) => setVoiceStyle(e.target.value)} /></label>
          <p className="provider-meta">{t("character.voice.note")}{createSource ? ` ${t("character.voice.cachedCount", { count: createSource.voices.length })}` : ""}</p>
          {legacy && <label><input type="checkbox" checked={mapLegacy} disabled={locked} onChange={(e) => setMapLegacy(e.target.checked)} />{t("character.legacy.map", { personaId: legacy.persona_id ?? "" })}</label>}
          <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{busy ? t("character.button.saving") : t("character.button.create")}</Button>
        </form>
      </section>
    </div>}

    {editOpen && detail && editingId === detail.id && <div className="provider-modal-backdrop" role="presentation" onClick={(event) => { if (event.target === event.currentTarget) closeEdit(); }}>
      <section ref={editDialogRef} className="provider-modal character-modal" role="dialog" aria-modal="true" aria-labelledby="character-edit-title">
        <div className="provider-modal-header">
          <h2 id="character-edit-title">{t("character.edit.title", { name: displayName(detail), version: detail.version })}</h2>
          <Button ref={editCloseButtonRef} type="button" size="sm" className="chip" onClick={closeEdit} aria-label={t("character.edit.closeAria")}>{t("character.close")}</Button>
        </div>
        {modalError && <p role="alert">{modalError}</p>}
        <div className="character-activate-row">
          <Button type="button" variant="primary" size="sm" disabled={locked || activeId === detail.id} onClick={() => void activateCharacter()}>
            {activeId === detail.id ? t("character.active.current") : t("character.active.set")}
          </Button>
          <p className="provider-meta">{t("character.active.note")}</p>
        </div>
        <dl className="character-meta"><dt>{t("character.detail.fixedId")}</dt><dd>{detail.id}</dd><dt>{t("character.detail.avatar")}</dt><dd>{modelCredit(detail.live2d.model_id, t, locale)}</dd><dt>{t("character.field.tone")}</dt><dd>{detail.personality.tone}</dd><dt>{t("character.field.characterCard")}</dt><dd className="personality-base-text">{detail.personality.system_prompt || t("character.value.unset")}</dd><dt>{t("character.detail.voice")}</dt><dd>{sources.find((source) => source.id === detail.voice.provider_id)?.provider_key ?? t("character.value.voiceUnset")} · {detail.voice.voice ?? t("character.value.sourceDefaultVoice")} · {t("character.detail.speakingStyle", { style: detail.voice.style ?? t("character.value.notSet") })}</dd><dt>{t("character.detail.personaId")}</dt><dd>{detail.persona_id}</dd></dl>
        <form className="character-create-form" aria-label={t("personality.title")} onSubmit={(event) => void updatePersonality(event)}>
          <h3>{t("personality.title")}</h3>
          <label>{t("personality.toneLabel")}<input required disabled={locked} maxLength={500} value={editTone} onChange={(e) => setEditTone(e.target.value)} /></label>
          <label>{t("personality.cardLabel")}<textarea disabled={locked} rows={8} maxLength={16000} value={editSystemPrompt} onChange={(e) => setEditSystemPrompt(e.target.value)} /></label>
          <Button type="button" size="sm" hug disabled={locked || !editSystemPrompt.trim()} onClick={() => void fillFromCard("edit")}>{filling === "edit" ? t("personality.button.filling") : t("personality.button.fillFromCard")}</Button>
          <div className="character-field">
            <div className="character-field-header">
              <label htmlFor="character-edit-voice-style-description">{t("character.field.voiceStyleDescription")}</label>
              <Button type="button" variant="secondary" size="sm" hug aria-label={t("character.button.copyVoiceStyleDescriptionAria")} disabled={locked || !editVoiceStyleDescription.trim()} onClick={() => void copyVoiceStyleDescription(editVoiceStyleDescription, "edit")}>{t("character.button.copyVoiceStyleDescription")}</Button>
            </div>
            <textarea id="character-edit-voice-style-description" rows={4} maxLength={2000} disabled={locked} value={editVoiceStyleDescription} onChange={(e) => setEditVoiceStyleDescription(e.target.value)} placeholder={t("character.placeholder.voiceStyleDescription")} />
          </div>
          <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{busy ? t("character.button.saving") : t("personality.button.save")}</Button>
          <p className="provider-meta">{t("personality.note")}</p>
          <Button type="button" size="sm" hug disabled={locked || calibrating} onClick={() => void calibratePersonality()}>{calibrating ? t("personality.button.calibrating") : t("personality.button.calibrate")}</Button>
          <p className="provider-meta">{t("personality.calibration.note")}</p>
          {feedback && <p role="status">{feedback}</p>}
        </form>
        <section className="character-create-form" aria-label={t("personality.history.aria")}>
          <h3>{t("personality.history.title")}</h3>
          {traitsFeedback && <p role="status">{traitsFeedback}</p>}
          {traitsState && <form onSubmit={(event) => void saveTraits(event)}>
            <label>{t("personality.traits.toneTags")}<input disabled={locked} placeholder={t("personality.placeholder.toneTags")} value={editTags} onChange={(e) => setEditTags(e.target.value)} /></label>
            <label>{t("personality.traits.tastes")}<input disabled={locked} placeholder={t("personality.placeholder.commaSeparated")} value={editTastes} onChange={(e) => setEditTastes(e.target.value)} /></label>
            <label>{t("personality.traits.habits")}<input disabled={locked} placeholder={t("personality.placeholder.commaSeparated")} value={editHabits} onChange={(e) => setEditHabits(e.target.value)} /></label>
            <div className="character-motion-row">
              <label>{t("personality.traits.warmth")}<input type="number" min={0} max={1} step={0.05} disabled={locked} value={editWarmth} onChange={(e) => setEditWarmth(Number(e.target.value))} /></label>
              <label>{t("personality.traits.playfulness")}<input type="number" min={0} max={1} step={0.05} disabled={locked} value={editPlayfulness} onChange={(e) => setEditPlayfulness(Number(e.target.value))} /></label>
              <label>{t("personality.traits.formality")}<input type="number" min={0} max={1} step={0.05} disabled={locked} value={editFormality} onChange={(e) => setEditFormality(Number(e.target.value))} /></label>
            </div>
            <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{t("personality.button.traitsSave", { version: traitsState.version })}</Button>
          </form>}
          <h4>{t("personality.history.traitsTitle")}</h4>
          <ul>{traitsHistory.map((item) => <li key={item.version}>v{item.version} · {item.editor} · {item.reason || t("personality.history.noReason")} · {t("personality.history.tagsLabel")} {item.traits.tone_tags.join(", ") || t("character.value.none")} · {t("personality.history.tastesLabel")} {item.traits.tastes.join(", ") || t("character.value.none")} · {t("personality.history.habitsLabel")} {item.traits.habits.join(", ") || t("character.value.none")} <Button type="button" variant="ghost" size="sm" disabled={busy || !traitsState || item.version === traitsState.version} onClick={() => void restoreTraits(item.version)}>{t("personality.button.restoreVersion")}</Button></li>)}</ul>
          <h4>{t("personality.history.baseTitle")}</h4>
          <ul>{baseHistory.map((item) => <li key={item.version}>v{item.version} · {item.editor} · {item.reason || t("personality.history.noReason")} · {item.tone} · {item.system_prompt ? `${item.system_prompt.slice(0, 80)}${item.system_prompt.length > 80 ? "…" : ""}` : t("personality.history.noCard")} <Button type="button" variant="ghost" size="sm" disabled={locked} onClick={() => void restoreBase(item.version)}>{t("personality.button.restoreVersion")}</Button></li>)}</ul>
          <h4>{t("personality.history.calibrationsTitle")}</h4>
          <ul>{calibrations.map((item) => <li key={item.id}>{calibrationStatusLabel(item.status, t)} · v{item.expected_version} · {t("personality.calibration.input")} {item.input_tone} → {item.proposed_tone ?? t("character.value.none")} · {item.error_code ? t("personality.calibration.notApplied") : t("personality.calibration.appliedVersion", { version: item.applied_character_version ?? "-" })}</li>)}</ul>
        </section>
        <form className="character-create-form" aria-label={t("character.voice.title")} onSubmit={(event) => void updateVoice(event)}>
          <h3>{t("character.voice.title")}</h3>
          <label>{t("character.field.voiceSource")}<select disabled={locked} value={editProviderId} onChange={(e) => changeEditProvider(e.target.value)}><option value="">{t("character.value.voiceUnset")}</option>{sources.map((s) => <option key={s.id} value={s.id}>{s.provider_key}</option>)}</select></label>
          <label>{t("character.field.voiceId")}<input disabled={locked || !editProviderId} list="character-edit-voices" maxLength={200} placeholder={t("character.placeholder.voiceId")} value={editVoice} onChange={(e) => setEditVoice(e.target.value)} /></label>
          <datalist id="character-edit-voices">{editSource?.voices.map((item) => <option key={item} value={item} />)}</datalist>
          <label>{t("character.field.speakingStyle")}<input disabled={locked || !editProviderId} maxLength={200} placeholder={t("character.placeholder.speakingStyle")} value={editVoiceStyle} onChange={(e) => setEditVoiceStyle(e.target.value)} /></label>
          <p className="provider-meta">{t("character.voice.editNote")}{editSource ? ` ${t("character.voice.cachedCount", { count: editSource.voices.length })}` : ""}</p>
          <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{busy ? t("character.button.saving") : t("character.button.voiceSave")}</Button>
        </form>
        <CharacterSpeechPanel key={`speech-${detail.id}`} characterId={detail.id} disabled={locked} sources={sources} />
        <SpeechPreviewPanel key={`preview-${detail.id}`} characterId={detail.id} disabled={locked} />
        <form className="character-create-form" aria-label={t("character.model.title")} onSubmit={(event) => void updateModelSettings(event)}>
          <h3>{t("character.model.title")}</h3>
          <label>{t("character.model.updateModel")}<select aria-label={t("character.model.updateModel")} disabled={locked} value={updateModel} onChange={(e) => changeUpdateModel(e.target.value)}>
            {USER_AVATAR_MODELS.map((m) => <option key={m.id} value={m.id}>{modelCredit(m.id, t, locale)}</option>)}
            <option value={CUSTOM_MODEL}>{t("character.model.customOption")}</option>
          </select></label>
          {updateUsesCustom && <label>{t("character.field.packModelId")}<input aria-label={t("character.model.updatePackModelIdAria")} disabled={locked} value={customUpdateModel} onChange={(e) => setCustomUpdateModel(e.target.value)} placeholder={t("character.placeholder.modelIdExample")} maxLength={64} /></label>}
          {updateUsesCustom && <p className="provider-meta">{t("character.validation.modelId")}</p>}
          <label>{t("character.field.modelPath")}<input aria-label={t("character.field.modelPath")} disabled={locked} value={updatePath} onChange={(e) => changeUpdatePath(e.target.value)} placeholder={defaultRigPath(resolvedUpdateModel() || "model-id")} /></label>
          <Button type="submit" variant="primary" size="sm" hug disabled={locked}>{busy ? t("character.button.saving") : t("character.button.modelUpdate")}</Button>
          <p className="provider-meta">{t("character.model.pathNote")}</p>
          <p>{t("character.model.note")}</p>
        </form>
        <section className="character-memory-section" aria-label={t("character.memory.aria")}>
          <MemoryPanel scope={{ kind: "character", characterId: detail.id, characterName: displayName(detail) }} />
        </section>
      </section>
    </div>}

    <section className="provider-section" aria-label={t("character.motion.title")}><h2>{t("character.motion.title")}</h2><Button type="button" size="sm" hug className="chip" aria-pressed={reducedMotion} onClick={() => setReducedMotion(!reducedMotion)}>{reducedMotion ? t("character.motion.reducedOn") : t("character.motion.reducedOff")}</Button><p className="provider-meta">{t("character.motion.note")}</p></section>
    <section className="provider-section" aria-label={t("character.expression.title")}><h2>{t("character.expression.title")}</h2>
      <label htmlFor="expression-intensity">{t("character.expression.intensity")}</label>
      <div className="character-motion-row">
        <input id="expression-intensity" type="range" min={0} max={100} step={5} value={Math.round(intensity * 100)} aria-valuetext={`${Math.round(intensity * 100)}%`} onChange={(event) => setIntensity(Number(event.target.value) / 100)} />
        <span>{Math.round(intensity * 100)}%</span>
      </div>
      <p className="provider-meta">{t("character.expression.note")}{saving ? ` ${t("character.button.saving")}` : expressionError ? ` ${t("character.expression.saveError")}` : ""}</p>
    </section>
    <section className="provider-section settings-grid-span" aria-label={t("character.memory.sharedTitle")}>
      <h2>{t("character.memory.sharedTitle")}</h2>
      <MemoryPanel scope={{ kind: "shared" }} />
    </section>
    </div>
  </div>;
}
