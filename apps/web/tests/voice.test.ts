import test from 'node:test';
import assert from 'node:assert/strict';
import { VoiceSession, speechChunkAudio, voiceFailedMessage, voiceFallbackHint } from '../src/voice.ts';
test('cancel invalidates a generation and rejects late transcript status', () => {
 const frames: string[] = []; let statuses = 0;
 const voice = new VoiceSession(frame => frames.push(frame), () => { statuses++; });
 const id = voice.start();
 voice.receive(JSON.stringify({schema_version:1,stream_id:id,seq:1,type:'voice.transcript',payload:{text:'now'}}));
 assert.equal(statuses, 1);
 voice.cancel();
 voice.receive(JSON.stringify({schema_version:1,stream_id:id,seq:2,type:'voice.transcript',payload:{text:'late'}}));
 assert.equal(statuses, 1);
 assert.equal(JSON.parse(frames[1]).type, 'voice.cancel');
});
test('out of order and unsupported audio frames never reach playback', () => {
 const frames: string[] = [];
 const events: string[] = [];
 const voice = new VoiceSession(frame => frames.push(frame), () => {}, type => events.push(type));
 const id = voice.start();
 const event = (seq:number, payload:object) => JSON.stringify({schema_version:1,stream_id:id,seq,type:'speech.chunk',payload});
 voice.receive(event(1,{audio:'AAA=',format:'mp3',sample_rate:24000}));
 voice.receive(event(2,{audio:'AAA=',format:'pcm_s16le',sample_rate:24000}));
 voice.receive(event(1,{audio:'AAA=',format:'pcm_s16le',sample_rate:24000}));
 assert.deepEqual(events,['speech.chunk']);
});
test('speech chunk audio accepts 24kHz and 32kHz and rejects unsupported or missing rates', () => {
 const base = { audio: 'AAA=', format: 'pcm_s16le' };
 assert.deepEqual(speechChunkAudio({ ...base, sample_rate: 24000 }), { audio: 'AAA=', sampleRate: 24000 });
 assert.deepEqual(speechChunkAudio({ ...base, sample_rate: 32000 }), { audio: 'AAA=', sampleRate: 32000 });
 assert.equal(speechChunkAudio({ ...base, sample_rate: 48000 }), null);
 assert.equal(speechChunkAudio(base), null);
});
test('muted session replaces frames with equal-length silence and restores audio after unmute', () => {
 const frames: string[] = [];
 const voice = new VoiceSession(frame => frames.push(frame), () => {});
 voice.start();
 const audio = 'AQIDBA==';
 voice.audio(audio);
 const beforeMute = JSON.parse(frames.at(-1)!);
 assert.equal(beforeMute.type, 'voice.audio');
 assert.equal(beforeMute.payload.audio, audio);
 voice.setMuted(true);
 voice.audio(audio);
 const muted = JSON.parse(frames.at(-1)!);
 assert.equal(muted.type, 'voice.audio');
 assert.equal(muted.payload.audio, 'AAAAAA==');
 assert.equal(Buffer.from(muted.payload.audio, 'base64').length,
   Buffer.from(audio, 'base64').length);
 assert.deepEqual(Buffer.from(muted.payload.audio, 'base64'), Buffer.alloc(4));
 assert.equal(muted.seq, beforeMute.seq + 1);
 voice.setMuted(false);
 voice.audio(audio);
 const unmuted = JSON.parse(frames.at(-1)!);
 assert.equal(unmuted.type, 'voice.audio');
 assert.equal(unmuted.payload.audio, audio);
 assert.equal(unmuted.seq, muted.seq + 1);
 voice.setMuted(true);
 voice.audio(audio);
 assert.equal(JSON.parse(frames.at(-1)!).payload.audio, 'AAAAAA==');
 voice.start();
 voice.audio(audio);
 assert.equal(JSON.parse(frames.at(-1)!).payload.audio, audio);
});
test('voice failure messages distinguish empty transcripts and TTS failure codes without raw codes', () => {
 assert.equal(
  voiceFailedMessage({stage: 'stt', code: 'empty_transcript'}),
  '음성을 인식하지 못했습니다. 다시 말씀해 주세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'stt', code: 'timeout'}),
  '음성 처리에 실패했습니다. 텍스트 응답을 확인하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'not_configured'}),
  '음성 합성에 실패했습니다. (음성 합성이 설정되지 않았습니다) 텍스트로 확인하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'unsupported_model'}),
  '음성 합성에 실패했습니다. (설정된 음성 모델을 사용할 수 없습니다) 텍스트로 확인하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'invalid_request'}),
  '음성 합성에 실패했습니다. (음성 합성 요청이 거부되었습니다) 텍스트로 확인하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'authentication'}),
  '음성 합성에 실패했습니다. (음성 인증에 실패했습니다) 텍스트로 확인하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'quota_unavailable'}),
  '음성 합성에 실패했습니다. (사용량 정책으로 음성 합성을 사용할 수 없습니다) 텍스트로 확인하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'quota_exhausted'}),
  '음성 합성에 실패했습니다. (음성 합성 사용량을 모두 사용했습니다) 텍스트로 확인하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'unsupported_format'}),
  '음성 합성에 실패했습니다. (음성 응답 형식이 지원되지 않습니다) 텍스트로 확인하세요.',
 );
 const unknown = voiceFailedMessage({stage: 'tts', code: 'unexpected_code'});
 assert.equal(unknown, '음성 합성에 실패했습니다. (알 수 없는 오류) 텍스트로 확인하세요.');
 assert.ok(!unknown.includes('unexpected_code'));
 assert.ok(!unknown.includes('코드:'));
});
test('voice assistant mode failure messages point to Normal mode text input', () => {
 assert.equal(
  voiceFallbackHint('voice'),
  'Normal 모드에서 텍스트를 사용하세요.',
 );
 assert.equal(voiceFallbackHint('normal'), '텍스트를 사용하세요.');
 assert.equal(
  voiceFailedMessage({stage: 'stt', code: 'timeout'}, 'voice'),
  '음성 처리에 실패했습니다. Normal 모드에서 텍스트를 사용하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'stt', code: 'empty_transcript'}, 'voice'),
  '음성을 인식하지 못했습니다. 다시 말씀해 주세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'not_configured'}, 'voice'),
  '음성 합성에 실패했습니다. (음성 합성이 설정되지 않았습니다) 응답 텍스트는 대화 영역에서 확인할 수 있습니다.',
 );
});
test('event handler failures are reported to console without payload data', () => {
 const logged: unknown[][] = [];
 const original = console.error;
 console.error = (...args: unknown[]) => { logged.push(args); };
 try {
  const voice = new VoiceSession(() => {}, () => {}, () => {
   throw new Error('private user text');
  });
  const id = voice.start();
  voice.receive(JSON.stringify({schema_version:1,stream_id:id,seq:1,
   type:'voice.transcript',payload:{text:'private user text'}}));
 } finally {
  console.error = original;
 }
 assert.equal(logged.length, 1);
 assert.equal(logged[0][0], '[voice] event handler failed');
 assert.equal(logged[0][1], 'voice.transcript');
 assert.ok(!JSON.stringify(logged).includes('private user text'));
});
