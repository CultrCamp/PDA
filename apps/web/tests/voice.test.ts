import test from 'node:test';
import assert from 'node:assert/strict';
import { VoiceSession } from '../src/voice.ts';
test('cancel invalidates a generation and rejects late transcript', () => {
 const frames: string[] = []; const transcripts: string[] = [];
 const voice = new VoiceSession(frame => frames.push(frame), text => transcripts.push(text));
 const id = voice.start(); voice.cancel();
 voice.receive(JSON.stringify({schema_version:1,stream_id:id,type:'voice.transcript',payload:{text:'late'}}));
 assert.deepEqual(transcripts, []);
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

