import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { USER_AVATAR_MODELS } from "./avatarModels";
import { useAvatarPreferences } from "./useAvatarPreferences";
import { chatRequest, ChatRequestError } from "./chat";
import type { Conversation } from "./chat";
import type { CharacterBundle } from "./characters";

type Source = { id: string; provider_key: string; enabled: boolean; capabilities: string[] };

function modelCredit(modelId: string): string {
  const model = USER_AVATAR_MODELS.find((item) => item.id === modelId);
  return model ? `${model.name} · ${model.attribution} · ${model.license}` : modelId;
}

export function CharacterSettings() {
  const { reducedMotion, setReducedMotion } = useAvatarPreferences();
  const [items, setItems] = useState<CharacterBundle[]>([]);
  const [detail, setDetail] = useState<CharacterBundle>();
  const [sources, setSources] = useState<Source[]>([]);
  const [legacy, setLegacy] = useState<Conversation>();
  const [activeId, setActiveId] = useState<string>();
  const [name, setName] = useState("");
  const [modelId, setModelId] = useState("hanaka-haru");
  const [tone, setTone] = useState("concise and kind");
  const [providerId, setProviderId] = useState("");
  const [voice, setVoice] = useState("");
  const [mapLegacy, setMapLegacy] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [updatePath, setUpdatePath] = useState("");
  const [updateModel, setUpdateModel] = useState("hanaka-haru");
  const registration = useRef<{ body: string; key: string } | null>(null);

  const failure = (reason: unknown) => setError(reason instanceof ChatRequestError ? `${reason.code}: ${reason.message}` : "설정을 불러오지 못했습니다.");
  async function refresh() {
    const [characters, conversation, providers] = await Promise.all([
      chatRequest<CharacterBundle[]>("/characters"),
      chatRequest<Conversation>("/conversations/active"),
      chatRequest<{ items: Source[] }>("/providers"),
    ]);
    setItems(characters);
    setLegacy(conversation.character_id ? undefined : conversation);
    setActiveId(conversation.character_id ?? undefined);
    setSources(providers.items.filter((p) => p.enabled && p.capabilities.includes("tts")));
  }
  useEffect(() => { void refresh().catch(failure); }, []);
  async function select(id: string) {
    try {
      const item = await chatRequest<CharacterBundle>(`/characters/${id}`);
      setDetail(item); setUpdatePath(item.live2d.rig_path); setUpdateModel(item.live2d.model_id); setError("");
    } catch (reason) { failure(reason); }
  }
  async function create(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError("");
    try {
      const body = JSON.stringify({
        name, model_id: modelId, tone, provider_id: providerId || null, voice: providerId && voice ? voice : null,
        legacy_persona_id: mapLegacy ? legacy?.persona_id : null,
      });
      if (registration.current?.body !== body) registration.current = { body, key: crypto.randomUUID() };
      const item = await chatRequest<CharacterBundle>("/characters", { method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": registration.current.key }, body });
      setName(""); setMapLegacy(false); registration.current = null;
      await refresh(); await select(item.id);
    } catch (reason) { failure(reason); } finally { setBusy(false); }
  }
  async function update(event: FormEvent) {
    event.preventDefault(); if (!detail) return; setBusy(true); setError("");
    try {
      await chatRequest(`/characters/${detail.id}/model`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ expected_version: detail.version, model_id: updateModel, rig_path: updatePath }) });
      await refresh(); await select(detail.id);
    } catch (reason) { failure(reason); } finally { setBusy(false); }
  }
  return <div className="character-settings">
    <section className="provider-section" aria-label="등록된 캐릭터">
      <h2>캐릭터</h2>
      <p>캐릭터마다 외형·성격·음성을 함께 보관합니다. 활성 캐릭터는 하나이며, 새 등록은 활성 구성을 전환하지 않습니다.</p>
      {error && <p role="alert">{error}</p>}
      <button type="button" disabled={busy} onClick={() => void refresh().catch(failure)}>새로고침</button>
      <ul>{items.map((item) => <li key={item.id}><button type="button" onClick={() => void select(item.id)}>{item.name} · v{item.version}{activeId === item.id ? " · 활성" : ""}</button></li>)}</ul>
      {detail && <article aria-label="캐릭터 상세" data-character-id={detail.id} data-bundle-version={detail.version}>
        <h3>{detail.name} · v{detail.version}</h3>
        <dl className="character-meta"><dt>고정 ID</dt><dd>{detail.id}</dd><dt>Live2D</dt><dd>{modelCredit(detail.live2d.model_id)}<br />{detail.live2d.rig_path}</dd><dt>성격</dt><dd>{detail.personality.tone} · core v{detail.personality.core_version}</dd><dt>음성 소스 참조</dt><dd>{detail.voice.provider_id ?? "음성 미설정"} · {detail.voice.voice ?? "소스 기본 음성"}</dd><dt>인격 ID</dt><dd>{detail.persona_id}</dd></dl>
        <form onSubmit={(event) => void update(event)}>
          <label>업데이트 모델<select value={updateModel} onChange={(e) => setUpdateModel(e.target.value)}>{USER_AVATAR_MODELS.map((m) => <option key={m.id} value={m.id}>{modelCredit(m.id)}</option>)}</select></label>
          <label>모델 경로<input required value={updatePath} onChange={(e) => setUpdatePath(e.target.value)} /></label>
          <button disabled={busy}>모델 업데이트</button>
          <p>같은 캐릭터의 모델 업데이트는 ID와 대화를 보존합니다. 대기·실행 중 대화가 있으면 업데이트할 수 없습니다.</p>
        </form>
      </article>}
    </section>
    <section className="provider-section"><h2>캐릭터 등록</h2>
      <form className="character-create-form" onSubmit={(event) => void create(event)}>
        <label>이름<input required maxLength={128} value={name} onChange={(e) => setName(e.target.value)} /></label>
        <label>Live2D 모델<select aria-label="Live2D 모델" value={modelId} onChange={(e) => setModelId(e.target.value)}>{USER_AVATAR_MODELS.map((m) => <option key={m.id} value={m.id}>{modelCredit(m.id)}</option>)}</select></label>
        <label>성격 말투<input required maxLength={500} value={tone} onChange={(e) => setTone(e.target.value)} /></label>
        <label>음성 소스<select value={providerId} onChange={(e) => setProviderId(e.target.value)}><option value="">음성 미설정</option>{sources.map((s) => <option key={s.id} value={s.id}>{s.provider_key}</option>)}</select></label>
        <label>음성 ID<input disabled={!providerId} maxLength={128} value={voice} onChange={(e) => setVoice(e.target.value)} /></label>
        {legacy && <label><input type="checkbox" checked={mapLegacy} onChange={(e) => setMapLegacy(e.target.checked)} />기존 대화의 인격 {legacy.persona_id}를 이 캐릭터에 연결합니다. 기존 말투와 일치해야 하며, 대화·경험은 그대로 유지됩니다.</label>}
        <button disabled={busy}>{busy ? "저장 중…" : "캐릭터 저장"}</button>
      </form>
    </section>
    <section className="provider-section"><h2>모션 설정</h2><button type="button" className="chip" aria-pressed={reducedMotion} onClick={() => setReducedMotion(!reducedMotion)}>{reducedMotion ? "모션 감소 켜짐" : "모션 감소"}</button><p>OS의 모션 감소 설정을 기본으로 따릅니다.</p></section>
  </div>;
}
