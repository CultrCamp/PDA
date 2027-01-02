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
import { useI18n } from './i18n/store.ts';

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
  onRecordingChange,
}: {
  disabled: boolean;
  cancelSignal?: number;
  speechEnabled: boolean;
  mode?: ChatMode;
  status: string;
  onStatus: (status: string) => void;
  onRecordingChange?: (recording: boolean) => void;
}) {
  const { t } = useI18n();
  const [recording, setRecording] = useState(false);
  const [muted, setMuted] = useState(false);
  const onRecordingChangeRef = useRef(onRecordingChange);
  onRecordingChangeRef.current = onRecordingChange;
  const recordingRef = useRef(false);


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
    setStatus(t('voice.status.stopped'));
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
      if (hadPlayback) setStatus(t('speech.performance.stopped'));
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

  useEffect(() => {
    recordingRef.current = recording;
    onRecordingChangeRef.current?.(recording);
  }, [recording]);
  useEffect(() => () => {
    if (recordingRef.current) {
      recordingRef.current = false;
      onRecordingChangeRef.current?.(false);
    }
  }, []);

  function toggleMute() {
    const next = !mute.current;
    mute.current = next;
    setMuted(next);
    current.current?.session.setMuted(next);
    if (recording) setStatus(next ? t('voice.status.mutedRecording') : t('voice.status.recording'));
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
      setStatus(t('voice.status.noAudio'));
      return;
    }
    active.session.commit();
    setRecording(false);
    setStatus(t('voice.status.transcribing'));
  }

  async function start() {
    stop();

    const token = attempt.current;
    let context: AudioContext | undefined;
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
      setStatus(t('voice.error.unsupported', { hint: voiceFallbackHint(mode) }));
      return;
    }
    setStatus(t('voice.status.requestingPermission'));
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
      }, () => { setStatus(t('voice.status.preparingResponse')); }, (type, payload) => {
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
      socket.onclose = () => { if (current.current === active) { stop(); setStatus(t('voice.error.disconnected', { hint: voiceFallbackHint(mode) })); } };
      socket.onmessage = event => {
        if (current.current === active && typeof event.data === 'string') session.receive(event.data);
      };
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, sampleRate: 24000 } });
      if (current.current !== active) { stream.getTracks().forEach(track => track.stop()); return; }
      active.stream = stream;
      stream.getAudioTracks().forEach(track => track.addEventListener("ended", () => {
        if (current.current === active) { stop(); setStatus(t('voice.error.micEnded', { hint: voiceFallbackHint(mode) })); }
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
      setStatus(t('voice.status.recording'));
      active.timer = window.setTimeout(finish, 60000);
    } catch {
      if (token === attempt.current) {
        stop();
        if (context && context.state !== 'closed') void context.close();
        setStatus(t('voice.error.micDenied', { hint: voiceFallbackHint(mode) }));
      }
    }
  }

  const permissionRequesting = status === t('voice.status.requestingPermission');
  return <section className="voice-dock" aria-label={t('voice.dock.aria')}>
    {mode === 'voice' && capabilities && !capabilities.stt.available && (
      <span className="voice-feedback" role="alert">
        {t('voice.error.sttUnavailable')}
      </span>
    )}
    {capabilities && !capabilities.tts.available && (
      <span className="voice-feedback" role="alert">
        {mode === 'voice'
          ? t('voice.error.ttsUnavailableVoice')
          : t('voice.error.ttsUnavailableNormal')}
      </span>
    )}
    <span className={`voice-float${recording ? ' voice-float-active' : ''}`}>
      {recording && <span className={muted ? 'voice-active voice-muted' : 'voice-active'}>{muted ? t('voice.mic.muted') : t('voice.mic.recording')}</span>}
      <span className={status === t('voice.status.stopped') || status === t('speech.performance.complete') ? 'voice-announcement' : 'voice-feedback'} aria-live="polite">{status}</span>
      {recording && <button type="button" className={muted ? 'voice-mute' : ''} aria-label={muted ? t('voice.mic.unmute') : t('voice.mic.mute')} aria-pressed={muted} title={muted ? t('voice.mic.unmute') : t('voice.mic.mute')} onClick={toggleMute}>{muted ? '🔇' : '🔈'}</button>}
    </span>
    <button type="button" className={`ui-button ui-button-ghost ui-button-sm voice-start${recording ? ' voice-recording' : ''}`} disabled={disabled || !capabilities?.stt.available} aria-label={recording ? t('voice.mic.finish') : permissionRequesting ? t('voice.mic.cancelRequest') : t('voice.mic.start')} title={recording ? t('voice.mic.finish') : t('voice.mic.start')} onClick={() => recording ? finish() : permissionRequesting ? stop() : void start()}>
      <MicIcon />
      <span className="voice-start-label">{recording ? '■' : t('voice.mic.label')}</span>
    </button>
  </section>;
}
