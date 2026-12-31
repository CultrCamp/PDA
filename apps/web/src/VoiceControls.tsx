import captureUrl from './voice-worklet.ts?worker&url';
import { useEffect, useRef, useState } from 'react';
import { authenticatedFetch } from './authApi.ts';
import { MicIcon } from './ui/icons';
import { VoiceSession, voiceFallbackHint } from './voice';
import { VoicePlayer } from './voicePlayer';
import { SpeechPerformance } from './speechPerformance';
import { subscribeCharacterChanged } from './activeCharacter';
import { toServerChatMode } from './devicePrefs';
import type { ChatMode } from './devicePrefs';
import { expireSession, isSessionExpiredStatus } from './sessionExpiry';

type Capabilities = {
  stt: { available: boolean; supports_language: boolean };
  tts: { available: boolean; voices: string[]; supports_style: boolean; supports_timing: boolean };
};
type ActiveVoice = {
  session: VoiceSession;
  socket: WebSocket;
  context: AudioContext;
  player: VoicePlayer;
  performance: SpeechPerformance;
  generationId?: string;
  stream?: MediaStream;
  node?: AudioWorkletNode;
  sink?: GainNode;
  timer?: number;
  bytes: number;
};

export function VoiceControls({
  disabled,
  cancelSignal = 0,
  speechEnabled,
  mode = 'normal',
  status,
  onStatus: setStatus,
}: {
  disabled: boolean;
  cancelSignal?: number;
  speechEnabled: boolean;
  mode?: ChatMode;
  status: string;
  onStatus: (status: string) => void;
}) {
  const [recording, setRecording] = useState(false);
  const [muted, setMuted] = useState(false);


  const [capabilities, setCapabilities] = useState<Capabilities | null>(null);


  const current = useRef<ActiveVoice | null>(null);
  const attempt = useRef(0);
  const mute = useRef(false);
  const speechEnabledRef = useRef(speechEnabled);
  speechEnabledRef.current = speechEnabled;
  const characterGenerationRef = useRef<{ id: string | null; epoch: number | null }>({
    id: null,
    epoch: null,
  });

  function stop() {
    attempt.current++;
    const active = current.current;
    current.current = null;
    if (active) {
      // Emit barge-in playback feedback while the session listener and socket
      // are still active, then cancel the session and close the socket.
      active.performance.abort('stopped');
      active.session.cancel();
      active.socket.close();
      active.stream?.getTracks().forEach(track => track.stop());
      active.node?.disconnect();
      active.sink?.disconnect();
      if (active.node) active.node.port.onmessage = null;
      clearTimeout(active.timer);
      void active.context.close();
    }
    mute.current = false;
    setMuted(false);
    setRecording(false);
    setStatus('중지됨');
  }

  useEffect(() => {
    const controller = new AbortController();
    void authenticatedFetch('/api/v1/voice/capabilities', { cache: 'no-store', signal: controller.signal })
      .then(response => {
        if (isSessionExpiredStatus(response.status)) expireSession();
        if (!response.ok) throw new Error('Unavailable');
        return response.json();
      })
      .then((value: Capabilities) => {
        if (!Array.isArray(value.tts?.voices) || typeof value.tts?.available !== 'boolean'
          || typeof value.stt?.available !== 'boolean') return;
        setCapabilities(value);

      }).catch(() => {});
    return () => controller.abort();
  }, []);
  useEffect(() => { if (disabled) stop(); }, [disabled]);
  useEffect(() => { stop(); }, [cancelSignal]);
  useEffect(() => subscribeCharacterChanged(payload => {
    characterGenerationRef.current = { id: payload.generation_id, epoch: payload.epoch };
    stop();
  }), []);
  useEffect(() => {
    const active = current.current;
    if (!active) return;
    active.session.setSpeech(speechEnabled);
    if (!speechEnabled) {
      const hadPlayback = active.performance.suppress('speech_disabled');
      if (hadPlayback) setStatus('음성 재생 중지됨');
    } else if (active.generationId) {
      active.performance.resume();
      active.performance.beginGeneration(active.generationId);
    } else {
      active.performance.resume();
    }
  }, [speechEnabled]);
  useEffect(() => {
    const hide = () => { if (document.hidden) stop(); };
    window.addEventListener('offline', stop);
    document.addEventListener('visibilitychange', hide);
    return () => {
      stop();
      window.removeEventListener('offline', stop);
      document.removeEventListener('visibilitychange', hide);
    };
  }, []);

  function toggleMute() {
    const next = !mute.current;
    mute.current = next;
    setMuted(next);
    current.current?.session.setMuted(next);
    if (recording) setStatus(next ? '마이크 음소거됨 · 녹음 중' : '마이크 허용됨 · 녹음 중');
  }

  function finish() {
    const active = current.current;
    if (!active?.node) return;
    active.stream?.getTracks().forEach(track => track.stop());
    active.node.disconnect();
    active.sink?.disconnect();
    active.node.port.onmessage = null;
    clearTimeout(active.timer);
    mute.current = false;
    setMuted(false);
    if (active.bytes === 0) {
      stop();
      setStatus('녹음된 오디오가 없어 전송하지 않았습니다.');
      return;
    }
    active.session.commit();
    setRecording(false);
    setStatus('마이크 중지됨 · 인식 중');
  }

  async function start() {
    stop();

    const token = attempt.current;
    let context: AudioContext | undefined;
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
      setStatus(`음성을 지원하지 않습니다. ${voiceFallbackHint(mode)}`);
      return;
    }
    setStatus('마이크 권한 요청 중');
    try {
      context = new AudioContext({ sampleRate: 24000 });
      await context.resume();
      if (token !== attempt.current) { await context.close(); return; }
      const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/v1/voice/ws`);
      let active: ActiveVoice;
      let generationId: string | undefined;
      const player = new VoicePlayer(statusText => {
        if (current.current === active) setStatus(statusText);
      }, context);
      const performance = new SpeechPerformance({
        player,
        owner: 'voice',
        failureMode: mode,
        onStatus: statusText => {
          if (current.current === active) setStatus(statusText);
        },
      });
      const characterGeneration = characterGenerationRef.current;
      if (characterGeneration.id !== null || characterGeneration.epoch !== null) {
        performance.setCharacterGeneration(
          characterGeneration.id,
          characterGeneration.epoch,
        );
        player.begin();
      }
      const session = new VoiceSession(frame => {
        if (socket.readyState === WebSocket.OPEN) socket.send(frame);
      }, () => { setStatus("마이크 중지됨 · 응답 준비 중"); }, (type, payload) => {
        if (current.current !== active) return;
        performance.handleEvent({ type, payload, generationId });
      });
      active = { session, socket, context, player, performance, bytes: 0 };
      current.current = active;
      const opened = new Promise<void>((resolve, reject) => {
        const timer = window.setTimeout(() => reject(new Error('Voice connection timeout')), 10000);
        socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
        socket.addEventListener('close', () => { clearTimeout(timer); reject(new Error('Voice connection closed')); }, { once: true });
        socket.addEventListener('error', () => { clearTimeout(timer); reject(new Error('Voice connection failed')); }, { once: true });
      });
      // Capture a rejection even while the permission prompt remains pending.
      void opened.catch(() => {});
      socket.onclose = () => { if (current.current === active) { stop(); setStatus(`음성 연결이 끊겼습니다. ${voiceFallbackHint(mode)}`); } };
      socket.onmessage = event => {
        if (current.current === active && typeof event.data === 'string') session.receive(event.data);
      };
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, sampleRate: 24000 } });
      if (current.current !== active) { stream.getTracks().forEach(track => track.stop()); return; }
      active.stream = stream;
      stream.getAudioTracks().forEach(track => track.addEventListener("ended", () => {
        if (current.current === active) { stop(); setStatus(`마이크 권한 또는 장치 연결이 종료되었습니다. ${voiceFallbackHint(mode)}`); }
      }, { once: true }));
      await context.audioWorklet.addModule(captureUrl);
      await opened;
      if (current.current !== active) return;
      generationId = session.start({
        sample_rate: 24000,
        speech: speechEnabledRef.current,
        mode: toServerChatMode(mode),
      });
      active.generationId = generationId;
      performance.beginGeneration(generationId);
      const node = new AudioWorkletNode(context, 'voice-capture');
      active.node = node;
      node.port.onmessage = event => {
        if (current.current !== active) return;
        const bytes = new Uint8Array(event.data);
        active.bytes += bytes.length;
        if (active.bytes > 2880000) { finish(); return; }
        session.audio(btoa(String.fromCharCode(...bytes)));
      };
      context.createMediaStreamSource(stream).connect(node);
      // A gain-0 sink keeps the worklet graph processing without monitoring
      // microphone input on the speakers.
      const sink = context.createGain();
      sink.gain.value = 0;
      active.sink = sink;
      node.connect(sink);
      sink.connect(context.destination);
      setRecording(true);
      setStatus('마이크 허용됨 · 녹음 중');
      active.timer = window.setTimeout(finish, 60000);
    } catch {
      if (token === attempt.current) {
        stop();
        if (context && context.state !== 'closed') void context.close();
        setStatus(`마이크 거부됨 또는 음성 연결 불가. ${voiceFallbackHint(mode)}`);
      }
    }
  }

  return <section className="voice-dock" aria-label="음성 대화">
    {mode === 'voice' && capabilities && !capabilities.stt.available && (
      <span className="voice-feedback" role="alert">
        음성 인식을 사용할 수 없습니다. Normal 모드에서 텍스트를 사용하세요.
      </span>
    )}
    {capabilities && !capabilities.tts.available && (
      <span className="voice-feedback" role="alert">
        {mode === 'voice'
          ? '음성 합성이 설정되지 않아 음성을 재생할 수 없습니다. 응답 텍스트는 대화 영역에서 확인할 수 있습니다.'
          : '음성 합성이 설정되지 않아 음성을 재생할 수 없습니다. 텍스트로 확인하세요.'}
      </span>
    )}
    <span className={`voice-float${recording ? ' voice-float-active' : ''}`}>
      {recording && <span className={muted ? 'voice-active voice-muted' : 'voice-active'}>{muted ? '음소거됨' : '녹음 중'}</span>}
      <span className={status === '중지됨' || status === '음성 재생 완료' ? 'voice-announcement' : 'voice-feedback'} aria-live="polite">{status}</span>
      {recording && <button type="button" className={muted ? 'voice-mute' : ''} aria-label={muted ? '마이크 음소거 해제' : '마이크 음소거'} aria-pressed={muted} title={muted ? '마이크 음소거 해제' : '마이크 음소거'} onClick={toggleMute}>{muted ? '🔇' : '🔈'}</button>}
    </span>
    <button type="button" className={`ui-button ui-button-ghost ui-button-sm voice-start${recording ? ' voice-recording' : ''}`} disabled={disabled || !capabilities?.stt.available} aria-label={recording ? '녹음 완료' : status === '마이크 권한 요청 중' ? '마이크 요청 취소' : '음성 녹음 시작'} title={recording ? '녹음 완료' : '음성 녹음 시작'} onClick={() => recording ? finish() : status === '마이크 권한 요청 중' ? stop() : void start()}>
      <MicIcon />
      <span className="voice-start-label">{recording ? '■' : '음성'}</span>
    </button>
  </section>;
}
