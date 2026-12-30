import type { ChildProcess } from 'node:child_process';
import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import {
  prepareOwnerAndProvider,
  startRealServerHarness,
  startScriptedProvider,
  stopRealServerHarness,
} from './real-server';
import type { RealServerMeta, ScriptedProvider } from './real-server';

let scriptedProvider: ScriptedProvider | undefined;

test.beforeAll(async () => {
  scriptedProvider = await startScriptedProvider();
});

test.afterAll(() => {
  scriptedProvider?.stop();
});

type AudioStats = {
  started: number;
  connectedToDestination: number;
  ended: number;
  active: number;
  stopped: number;
};

type SpeechEventRecord = {
  type: string;
  payload: Record<string, unknown>;
  source: 'events' | 'voice';
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isSpeechFrameType(type: string): boolean {
  return type.startsWith('speech.') || type === 'voice.failed' || type === 'voice.plan';
}

function matchingPlanAndChunk(events: SpeechEventRecord[]): {
  plan: SpeechEventRecord;
  chunk: SpeechEventRecord;
} {
  const plans = events.filter(event => event.type === 'voice.plan');
  const chunks = events.filter(event => event.type === 'speech.chunk');
  expect(plans.length).toBeGreaterThan(0);
  expect(chunks.length).toBeGreaterThan(0);
  const plan = plans[0]!;
  expect(isRecord(plan.payload.plan)).toBe(true);
  const chunk = chunks.find(candidate =>
    candidate.payload.generation_id === plan.payload.generation_id
    && candidate.payload.utterance_id === plan.payload.utterance_id
    && candidate.payload.segment_id === plan.payload.segment_id,
  );
  expect(chunk).toBeTruthy();
  expect(chunk!.payload.segment_index).toBe(plan.payload.segment_index);
  return { plan, chunk: chunk! };
}

test('floating PTT auto-submits with stable composer on desktop and mobile', async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
  const harness = await startRealServerHarness();
  child = harness.child;
  meta = harness.meta;
  await prepareOwnerAndProvider(page, meta, {
    endpoint: scriptedProvider!.endpoint,
    capabilities: ['llm', 'stt', 'tts'],
    capabilityModels: {
      llm: 'synthetic-chat',
      stt: 'synthetic-stt',
      tts: 'synthetic-tts',
    },
  });
  const speechEventTypes: string[] = [];
  const textSpeechEvents: SpeechEventRecord[] = [];
  const voiceSpeechEvents: SpeechEventRecord[] = [];
  page.on('websocket', socket => {
    const isEventsSocket = socket.url().includes('/api/v1/events/ws');
    const isVoiceSocket = socket.url().includes('/api/v1/voice/ws');
    if (!isEventsSocket && !isVoiceSocket) return;
    socket.on('framereceived', frame => {
      const raw = typeof frame.payload === 'string' ? frame.payload : String(frame.payload);
      try {
        const parsed = JSON.parse(raw) as { type?: unknown; payload?: unknown };
        if (typeof parsed.type !== 'string' || !isSpeechFrameType(parsed.type)) return;
        const payload = isRecord(parsed.payload) ? parsed.payload : {};
        if (isEventsSocket) {
          speechEventTypes.push(parsed.type);
          textSpeechEvents.push({ type: parsed.type, payload, source: 'events' });
        } else {
          voiceSpeechEvents.push({ type: parsed.type, payload, source: 'voice' });
        }
      } catch {
        // Ignore keepalive or invalid frames.
      }
    });
  });
  await page.addInitScript(() => {
    const stats = { started: 0, connectedToDestination: 0, ended: 0, active: 0, stopped: 0 };
    (window as unknown as { __voiceAudio: typeof stats }).__voiceAudio = stats;
    const original = AudioContext.prototype.createBufferSource;
    AudioContext.prototype.createBufferSource = function (this: AudioContext) {
      const source = original.call(this);
      source.addEventListener('ended', () => {
        stats.ended += 1;
        stats.active = Math.max(0, stats.active - 1);
      });
      const connect = source.connect.bind(source);
      source.connect = ((destination: AudioNode, ...rest: unknown[]) => {
        if (destination === this.destination) stats.connectedToDestination += 1;
        return (connect as (...args: unknown[]) => AudioNode)(destination, ...rest);
      }) as typeof source.connect;
      const start = source.start.bind(source);
      source.start = ((...args: Parameters<typeof source.start>) => {
        stats.started += 1;
        stats.active += 1;
        const slow = (window as unknown as { __voiceSlowPlayback?: boolean }).__voiceSlowPlayback;
        if (slow) {
          try {
            source.playbackRate.value = 0.05;
          } catch {
            // Ignore playback-rate failures in the synthetic harness.
          }
        }
        return start(...args);
      }) as typeof source.start;
      const stop = source.stop.bind(source);
      source.stop = ((...args: Parameters<typeof source.stop>) => {
        stats.stopped += 1;
        return stop(...args);
      }) as typeof source.stop;
      return source;
    };
  });
  await page.goto(`${meta.origin}/app`);
  const start = page.getByRole('button', { name: '음성 녹음 시작', exact: true });
  const composer = page.getByLabel('메시지', { exact: true });
  await expect(start).toBeEnabled();
  await expect(page.getByLabel('인식된 음성 (수정 후 전송)')).toHaveCount(0);
  await expect(page.getByLabel('음성 선택', {exact:true})).toHaveCount(0);
  for (const removedMode of ['Assistant', 'Dashboard', 'Mini', 'Ambient']) {
    await expect(page.getByRole('button', { name: removedMode, exact: true })).toHaveCount(0);
  }
  const before = await composer.boundingBox();
  await start.click();
  await expect(page.getByText('녹음 중', { exact: true })).toBeVisible();
  await page.waitForTimeout(150);
  await page.getByRole('button', { name: '마이크 음소거', exact: true }).click();
  await expect(page.getByText('음소거됨', { exact: true })).toBeVisible();
  await page.waitForTimeout(250);
  await page.getByRole('button', { name: '마이크 음소거 해제', exact: true }).click();
  await expect(page.getByText('녹음 중', { exact: true })).toBeVisible();
  await page.waitForTimeout(150);
  await page.getByRole('button', { name: '녹음 완료', exact: true }).click();
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('합성 음성 입력');
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 완료');
  await page.waitForFunction(() => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.started >= 1
      && stats.connectedToDestination >= 1 && stats.ended >= 1;
  });
  const audioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  expect(audioStats.started).toBeGreaterThanOrEqual(1);
  expect(audioStats.connectedToDestination).toBeGreaterThanOrEqual(1);
  expect(audioStats.ended).toBeGreaterThanOrEqual(1);
  const voicePhrase = matchingPlanAndChunk(voiceSpeechEvents);
  expect(voicePhrase.plan.payload.plan).toBeTruthy();
  expect(voicePhrase.chunk.payload.audio).toBeTruthy();
  await start.click();
  await expect(page.getByText('녹음 중', { exact: true })).toBeVisible();
  await page.waitForTimeout(150);
  await page.getByRole('button', { name: '마이크 음소거', exact: true }).click();
  await expect(page.getByText('음소거됨', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '녹음 완료', exact: true }).click();
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('합성 음성 입력');
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 완료');
  await start.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByText('녹음 중', {exact:true})).toBeVisible();
  expect((await composer.boundingBox())?.y).toBe(before?.y);
  await page.screenshot({path:'test-results/voice-recording.png',fullPage:true});
  await page.waitForTimeout(150);
  await page.getByRole('button', {name:'녹음 완료',exact:true}).click();
  await expect(page.getByRole('region', {name:'내 발화'})).toContainText('합성 음성 입력');
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 완료');
  const after = await composer.boundingBox();
  expect(after?.y).toBe(before?.y);
  await page.screenshot({path:'test-results/voice-desktop.png',fullPage:true});
  await page.setViewportSize({width:390,height:844});
  await start.click();
  await expect(page.getByText('녹음 중',{exact:true})).toBeVisible();
  await page.waitForTimeout(150);
  await page.getByRole('button',{name:'녹음 완료',exact:true}).click();
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 완료');
  await page.screenshot({path:'test-results/voice-mobile.png',fullPage:true});

  // Text turns play TTS through the same realtime stream while the toggle is on.
  const beforeText: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  await send(page, '텍스트 보이스 재생 확인');
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('텍스트 보이스 재생 확인');
  await page.waitForFunction(previous => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.started > previous.started;
  }, beforeText);
  await page.waitForFunction(previous => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.ended > previous.ended;
  }, beforeText);
  await expect(page.locator('main')).toHaveAttribute('data-reply-state', 'final');
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 완료');
  await expect.poll(() => speechEventTypes.filter(type => type === 'speech.completed').length)
    .toBeGreaterThan(0);
  expect(speechEventTypes).toContain('speech.chunk');
  const textPhrase = matchingPlanAndChunk(textSpeechEvents);
  expect(textPhrase.plan.payload.plan).toBeTruthy();
  expect(textPhrase.chunk.payload.audio).toBeTruthy();

  // Turning the toggle off stops active playback, changes the label, and skips server TTS.
  const terminalSpeechEventsBeforeTurn = speechEventTypes.filter(
    type => type === 'speech.completed' || type === 'speech.stopped',
  ).length;
  await page.evaluate(() => {
    (window as unknown as { __voiceSlowPlayback?: boolean }).__voiceSlowPlayback = true;
  });
  await send(page, '보이스 중지 확인');
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('보이스 중지 확인');
  await page.waitForFunction(() => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.active >= 1;
  });
  const statsBeforeToggleOff: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  await page.getByRole('button', { name: '보이스 재생', exact: true }).click();
  await expect(page.getByRole('button', { name: '보이스 생성하지 않음', exact: true }))
    .toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 중지됨');
  await page.waitForFunction(previous => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.stopped > previous.stopped && stats.active === 0;
  }, statsBeforeToggleOff);
  await expect.poll(
    () => speechEventTypes.filter(
      type => type === 'speech.completed' || type === 'speech.stopped',
    ).length,
  ).toBeGreaterThan(terminalSpeechEventsBeforeTurn);
  await expect(page.locator('main')).toHaveAttribute('data-reply-state', 'final');
  await page.evaluate(() => {
    (window as unknown as { __voiceSlowPlayback?: boolean }).__voiceSlowPlayback = false;
  });
  const speechEventsBeforeOff = speechEventTypes.length;
  const statsBeforeOff: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  await send(page, '보이스 끄고 텍스트만');
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('보이스 끄고 텍스트만');
  await expect(page.locator('main')).toHaveAttribute('data-reply-state', 'final');
  await page.waitForTimeout(500);
  expect(speechEventTypes.length).toBe(speechEventsBeforeOff);
  const statsAfterOff: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  expect(statsAfterOff.started).toBe(statsBeforeOff.started);

  // --- Issue #49 (CSI-06): SFW stops playback, unmounts Live2D, skips TTS ---
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.getByRole('button', { name: '보이스 생성하지 않음', exact: true }).click();
  await expect(page.getByRole('button', { name: '보이스 재생', exact: true }))
    .toHaveAttribute('aria-pressed', 'true');
  await page.evaluate(() => {
    (window as unknown as { __voiceSlowPlayback?: boolean }).__voiceSlowPlayback = true;
  });
  const beforeSfwEvents = textSpeechEvents.length;
  const beforeSfwStats: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  await send(page, 'SFW 전환 전 재생 확인');
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('SFW 전환 전 재생 확인');
  await expect(page.locator('main')).toHaveAttribute('data-reply-state', 'final');
  await expect.poll(() =>
    textSpeechEvents.slice(beforeSfwEvents).some(event => event.type === 'speech.completed'),
  ).toBe(true);
  matchingPlanAndChunk(textSpeechEvents.slice(beforeSfwEvents));
  await page.waitForFunction(() => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.active >= 1;
  });

  await page.getByRole('group', { name: '화면 모드' })
    .getByRole('button', { name: 'SFW', exact: true }).click();
  await expect(page.locator('.chat-workspace')).toHaveAttribute('data-mode', 'sfw');
  await expect(page.locator('.avatar-pane')).toHaveCount(0);
  await expect(page.locator('.avatar-stage')).toHaveCount(0);
  await expect(page.locator('.avatar-canvas')).toHaveCount(0);
  await expect(page.getByRole('button', { name: '음성 녹음 시작', exact: true })).toBeDisabled();
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('중지됨');
  await page.waitForFunction(previous => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.stopped > previous.stopped && stats.active === 0;
  }, beforeSfwStats);
  await expect(page.getByText('TTS 대기 · 립싱크 준비')).toHaveCount(0);
  await expect(page.getByText(/Valence|Energy/)).toHaveCount(0);
  await page.screenshot({ path: 'test-results/voice-sfw.png', fullPage: true });

  // In SFW the server skips TTS synthesis: no voice.plan or speech.chunk.
  await page.waitForTimeout(400);
  const sfwEventBaseline = textSpeechEvents.length;
  const sfwVoiceBaseline = voiceSpeechEvents.length;
  const sfwStatsBaseline: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  await send(page, 'SFW 텍스트 합성 생략');
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('SFW 텍스트 합성 생략');
  await expect(page.locator('main')).toHaveAttribute('data-reply-state', 'final');
  await page.waitForTimeout(500);
  expect(textSpeechEvents.length).toBe(sfwEventBaseline);
  expect(voiceSpeechEvents.length).toBe(sfwVoiceBaseline);
  const sfwStatsAfter: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  expect(sfwStatsAfter.started).toBe(sfwStatsBaseline.started);
  expect(sfwStatsAfter.stopped).toBe(sfwStatsBaseline.stopped);
  await expect(page.locator('.avatar-pane')).toHaveCount(0);

  // Returning to Normal restores Live2D rendering and playback/stop contracts.
  await page.evaluate(() => {
    (window as unknown as { __voiceSlowPlayback?: boolean }).__voiceSlowPlayback = false;
  });
  await page.getByRole('group', { name: '화면 모드' })
    .getByRole('button', { name: 'Normal', exact: true }).click();
  await expect(page.locator('.chat-workspace')).toHaveAttribute('data-mode', 'normal');
  await expect(page.locator('.avatar-pane')).toBeVisible();
  await expect(page.locator('.avatar-stage')).toBeVisible();
  await expect(page.getByRole('button', { name: '음성 녹음 시작', exact: true })).toBeEnabled();
  await expect(page.getByText('TTS 대기 · 립싱크 준비')).toHaveCount(0);
  await expect(page.getByText(/Valence|Energy/)).toHaveCount(0);
  await page.screenshot({ path: 'test-results/voice-normal-return.png', fullPage: true });

  const normalEventsBefore = textSpeechEvents.length;
  const normalStatsBefore: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  await send(page, 'Normal 복귀 재생 확인');
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('Normal 복귀 재생 확인');
  await expect(page.locator('main')).toHaveAttribute('data-reply-state', 'final');
  await expect.poll(() =>
    textSpeechEvents.slice(normalEventsBefore).filter(event => event.type === 'voice.plan').length,
  ).toBeGreaterThan(0);
  matchingPlanAndChunk(textSpeechEvents.slice(normalEventsBefore));
  await page.waitForFunction(previous => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.started > previous.started;
  }, normalStatsBefore);
  await page.waitForFunction(previous => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.ended > previous.ended;
  }, normalStatsBefore);
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 완료');

  // Turning speech output off stops active playback and skips server TTS.
  const normalOffTurnBaseline = textSpeechEvents.length;
  await page.evaluate(() => {
    (window as unknown as { __voiceSlowPlayback?: boolean }).__voiceSlowPlayback = true;
  });
  await send(page, 'Normal 복귀 중지 확인');
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('Normal 복귀 중지 확인');
  await page.waitForFunction(() => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.active >= 1;
  });
  const normalOffStats: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  await page.getByRole('button', { name: '보이스 재생', exact: true }).click();
  await expect(page.getByRole('button', { name: '보이스 생성하지 않음', exact: true }))
    .toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 중지됨');
  await page.waitForFunction(previous => {
    const stats = (window as unknown as { __voiceAudio?: AudioStats }).__voiceAudio;
    return stats !== undefined && stats.stopped > previous.stopped && stats.active === 0;
  }, normalOffStats);
  await expect.poll(() =>
    textSpeechEvents.slice(normalOffTurnBaseline).some(
      event => event.type === 'speech.completed' || event.type === 'speech.stopped',
    ),
  ).toBe(true);
  await expect(page.locator('main')).toHaveAttribute('data-reply-state', 'final');
  await page.evaluate(() => {
    (window as unknown as { __voiceSlowPlayback?: boolean }).__voiceSlowPlayback = false;
  });
  const normalOffBaseline = textSpeechEvents.length;
  await send(page, 'Normal 복귀 끄고 텍스트만');
  await expect(page.getByRole('region', { name: '내 발화' })).toContainText('Normal 복귀 끄고 텍스트만');
  await expect(page.locator('main')).toHaveAttribute('data-reply-state', 'final');
  await page.waitForTimeout(500);
  expect(textSpeechEvents.length).toBe(normalOffBaseline);
  const normalOffAfter: AudioStats = await page.evaluate(
    () => (window as unknown as { __voiceAudio: AudioStats }).__voiceAudio,
  );
  expect(normalOffAfter.started).toBe(normalOffStats.started);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test('voice assistant mode runs PTT with TTS and hides other inputs', async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta, {
      endpoint: scriptedProvider!.endpoint,
      capabilities: ['llm', 'stt', 'tts'],
      capabilityModels: {
        llm: 'synthetic-chat',
        stt: 'synthetic-stt',
        tts: 'synthetic-tts',
      },
    });
    await page.goto(`${meta.origin}/app`);
    await page.getByRole('button', { name: '음성 어시스턴트 모드', exact: true }).click();
    await expect(page.locator('.chat-workspace')).toHaveAttribute('data-mode', 'voice');
    await expect(page.getByRole('textbox', { name: '메시지' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: '첨부', exact: true })).toHaveCount(0);
    await expect(page.getByRole('button', { name: '화면 공유', exact: true })).toHaveCount(0);
    const start = page.getByRole('button', { name: '음성 녹음 시작', exact: true });
    await expect(start).toBeEnabled();
    await start.click();
    await expect(page.getByText('녹음 중', { exact: true })).toBeVisible();
    await page.waitForTimeout(150);
    await page.getByRole('button', { name: '녹음 완료', exact: true }).click();
    await expect(page.getByRole('region', { name: '내 발화' })).toContainText('합성 음성 입력');
    await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 완료');
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

async function send(page: Page, text: string) {
  await page.getByRole('textbox', { name: '메시지' }).fill(text);
  await page.getByRole('button', { name: '전송' }).click();
}
