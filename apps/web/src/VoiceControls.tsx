import captureUrl from './voice-worklet.ts?worker&url';
import { useEffect, useRef, useState } from 'react';
import { VoiceSession, voiceFailedMessage } from './voice';

type Capabilities = {
  stt: { available: boolean; supports_language: boolean };
  tts: { available: boolean; voices: string[]; supports_style: boolean; supports_timing: boolean };
};
type ActiveVoice = {
  session: VoiceSession;
  socket: WebSocket;
  context: AudioContext;
  stream?: MediaStream;
  node?: AudioWorkletNode;
  sink?: GainNode;
  timer?: number;
  sources: Set<AudioBufferSourceNode>;
  end: number;
  bytes: number;
  played: boolean;
  outputStopped: boolean;
  outputComplete: boolean;
};

export function VoiceControls({ disabled, cancelSignal = 0 }: { disabled: boolean; cancelSignal?: number }) {
  const [status, setStatus] = useState('중지됨');
  const [recording, setRecording] = useState(false);
  const [muted, setMuted] = useState(false);


  const [capabilities, setCapabilities] = useState<Capabilities | null>(null);


  const current = useRef<ActiveVoice | null>(null);
  const attempt = useRef(0);
  const mute = useRef(false);

  function stopOutput(active: ActiveVoice) {
    active.outputStopped = true;
    active.sources.forEach(source => { try { source.stop(); } catch { /* Already ended. */ } });
    active.sources.clear();
    active.end = active.context.currentTime;
  }

  function stop() {
    attempt.current++;
    const active = current.current;
    current.current = null;
    if (active) {
      active.session.cancel();
      active.socket.close();
      active.stream?.getTracks().forEach(track => track.stop());
      active.node?.disconnect();
      active.sink?.disconnect();
      if (active.node) active.node.port.onmessage = null;
      clearTimeout(active.timer);
      stopOutput(active);
      void active.context.close();
    }
    mute.current = false;
    setMuted(false);
    setRecording(false);
    setStatus('중지됨');
  }

  useEffect(() => {
    const controller = new AbortController();
    void fetch('/api/v1/voice/capabilities', { cache: 'no-store', signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error('Unavailable'); return response.json(); })
      .then((value: Capabilities) => {
        if (!Array.isArray(value.tts?.voices) || typeof value.tts?.available !== 'boolean'
          || typeof value.stt?.available !== 'boolean') return;
        setCapabilities(value);

      }).catch(() => {});
    return () => controller.abort();
  }, []);
  useEffect(() => { if (disabled) stop(); }, [disabled]);
  useEffect(() => { stop(); }, [cancelSignal]);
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

  function play(active: ActiveVoice, audio: string) {
    if (active.outputStopped) return;
    const raw = atob(audio);
    if (!raw.length || raw.length > 32768 || raw.length % 2) return;
    const duration = raw.length / 48000;
    if (Math.max(0, active.end - active.context.currentTime) + duration > 30) {
      stopOutput(active);
      setStatus('음성 버퍼 한도 초과. 텍스트 응답을 확인하세요.');
      return;
    }
    const pcm = new DataView(Uint8Array.from(raw, character => character.charCodeAt(0)).buffer);
    const buffer = active.context.createBuffer(1, raw.length / 2, 24000);
    const output = buffer.getChannelData(0);
    for (let index = 0; index < output.length; index++) output[index] = pcm.getInt16(index * 2, true) / 32768;
    const source = active.context.createBufferSource();
    source.buffer = buffer;
    source.connect(active.context.destination);
    active.sources.add(source);
    source.onended = () => {
      active.sources.delete(source);
      if (current.current === active && active.outputComplete && active.sources.size === 0) setStatus('음성 재생 완료');
    };
    const at = Math.max(active.context.currentTime, active.end);
    source.start(at);
    active.played = true;
    active.end = at + buffer.duration;
    setStatus('AI 생성 음성 재생 중');
  }

  async function start() {
    stop();

    const token = attempt.current;
    let context: AudioContext | undefined;
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
      setStatus('음성을 지원하지 않습니다. 텍스트를 사용하세요.');
      return;
    }
    setStatus('마이크 권한 요청 중');
    try {
      context = new AudioContext({ sampleRate: 24000 });
      await context.resume();
      if (token !== attempt.current) { await context.close(); return; }
      const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/v1/voice/ws`);
      let active: ActiveVoice;
      const session = new VoiceSession(frame => {
        if (socket.readyState === WebSocket.OPEN) socket.send(frame);
      }, () => { setStatus("마이크 중지됨 · 응답 준비 중"); }, (type, payload) => {
        if (current.current !== active) return;
        if (type === 'voice.failed' || type === 'speech.stopped') {
          stopOutput(active);
          setStatus(type === 'voice.failed' ? voiceFailedMessage(payload) : '음성 재생 중지됨');
        } else if (type === 'speech.chunk' && typeof payload.audio === 'string') {
          play(active, payload.audio);
        } else if (type === 'speech.completed' && !active.outputStopped) {
          active.outputComplete = true;
          if (!active.sources.size) {
            setStatus(active.played ? '음성 재생 완료' : '음성 합성 결과가 없습니다.');
          }
        }
      });
      active = { session, socket, context, sources: new Set(), end: 0, bytes: 0, played: false, outputStopped: false, outputComplete: false };
      current.current = active;
      const opened = new Promise<void>((resolve, reject) => {
        const timer = window.setTimeout(() => reject(new Error('Voice connection timeout')), 10000);
        socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
        socket.addEventListener('close', () => { clearTimeout(timer); reject(new Error('Voice connection closed')); }, { once: true });
        socket.addEventListener('error', () => { clearTimeout(timer); reject(new Error('Voice connection failed')); }, { once: true });
      });
      // Capture a rejection even while the permission prompt remains pending.
      void opened.catch(() => {});
      socket.onclose = () => { if (current.current === active) { stop(); setStatus('음성 연결이 끊겼습니다. 텍스트를 사용하세요.'); } };
      socket.onmessage = event => {
        if (current.current === active && typeof event.data === 'string') session.receive(event.data);
      };
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, sampleRate: 24000 } });
      if (current.current !== active) { stream.getTracks().forEach(track => track.stop()); return; }
      active.stream = stream;
      stream.getAudioTracks().forEach(track => track.addEventListener("ended", () => {
        if (current.current === active) { stop(); setStatus("마이크 권한 또는 장치 연결이 종료되었습니다. 텍스트를 사용하세요."); }
      }, { once: true }));
      await context.audioWorklet.addModule(captureUrl);
      await opened;
      if (current.current !== active) return;
      session.start({ sample_rate: 24000 });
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
        setStatus('마이크 거부됨 또는 음성 연결 불가. 텍스트를 사용하세요.');
      }
    }
  }

  return <section className="voice-dock" aria-label="음성 대화">
    {capabilities && !capabilities.tts.available && <span className="voice-feedback" role="alert">TTS가 설정되지 않아 음성을 재생할 수 없습니다. 텍스트로 확인하세요.</span>}
    {recording && <span className={muted ? 'voice-active voice-muted' : 'voice-active'}>{muted ? '음소거됨' : '녹음 중'}</span>}
    <span className={status === '중지됨' || status === '음성 재생 완료' ? 'voice-announcement' : 'voice-feedback'} aria-live="polite">{status} · AI 생성 음성 · 화면이 열린 동안만 사용</span>
    <button type="button" className={recording ? 'voice-recording' : ''} disabled={disabled || !capabilities?.stt.available} aria-label={recording ? '녹음 완료' : status === '마이크 권한 요청 중' ? '마이크 요청 취소' : '음성 녹음 시작'} title={recording ? '녹음 완료' : '음성 녹음 시작 · AI 생성 음성으로 응답합니다'} onClick={() => recording ? finish() : status === '마이크 권한 요청 중' ? stop() : void start()}>{recording ? '■' : '🎙'}</button>
    {recording && <button type="button" className={muted ? 'voice-mute' : ''} aria-label={muted ? '마이크 음소거 해제' : '마이크 음소거'} aria-pressed={muted} title={muted ? '마이크 음소거 해제' : '마이크 음소거'} onClick={toggleMute}>{muted ? '🔇' : '🔈'}</button>}
    <button type="button" aria-label="음성 출력 중지" title="음성 출력 중지" onClick={() => { if (current.current) stopOutput(current.current); setStatus('음성 재생 중지됨'); }}>◼</button>
  </section>;
}


