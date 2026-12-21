import test from 'node:test';
import assert from 'node:assert/strict';
import { VoiceSession, voiceFailedMessage } from '../src/voice.ts';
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
test('voice failure messages distinguish empty transcripts from other STT failures', () => {
 assert.equal(
  voiceFailedMessage({stage: 'stt', code: 'empty_transcript'}),
  '음성을 인식하지 못했습니다. 다시 말씀해 주세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'stt', code: 'timeout'}),
  '음성 처리 실패 (stt). 텍스트 응답을 확인하세요.',
 );
 assert.equal(
  voiceFailedMessage({stage: 'tts', code: 'empty_transcript'}),
  '음성 처리 실패 (tts). 텍스트 응답을 확인하세요.',
 );
});
