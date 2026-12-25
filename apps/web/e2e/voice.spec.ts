import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

type AudioStats = { started: number; connectedToDestination: number; ended: number };

test('floating PTT auto-submits with stable composer on desktop and mobile', async ({ page, context }) => {
  const speechEventTypes: string[] = [];
  page.on('websocket', socket => {
    if (!socket.url().includes('/api/v1/events/ws')) return;
    socket.on('framereceived', frame => {
      const raw = typeof frame.payload === 'string' ? frame.payload : String(frame.payload);
      try {
        const parsed = JSON.parse(raw) as { type?: unknown };
        if (typeof parsed.type === 'string'
          && (parsed.type.startsWith('speech.') || parsed.type === 'voice.failed')) {
          speechEventTypes.push(parsed.type);
        }
      } catch {
        // Ignore keepalive or invalid frames.
      }
    });
  });
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', { options: {
    protocol: 'ctap2', transport: 'internal', hasResidentKey: true,
    hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true,
  } });
  await page.goto('/setup');
  await page.getByLabel('Setup Token', { exact: true }).fill('synthetic-browser-setup-token-not-a-real-secret-123456');
  await page.getByRole('button', { name: '소유자 Passkey 등록' }).click();
  await expect(page.getByRole('heading', { name: '초기 설정' })).toBeVisible();
  await page.addInitScript(() => {
    const stats = { started: 0, connectedToDestination: 0, ended: 0 };
    (window as unknown as { __voiceAudio: typeof stats }).__voiceAudio = stats;
    const original = AudioContext.prototype.createBufferSource;
    AudioContext.prototype.createBufferSource = function (this: AudioContext) {
      const source = original.call(this);
      source.addEventListener('ended', () => { stats.ended += 1; });
      const connect = source.connect.bind(source);
      source.connect = ((destination: AudioNode, ...rest: unknown[]) => {
        if (destination === this.destination) stats.connectedToDestination += 1;
        return (connect as (...args: unknown[]) => AudioNode)(destination, ...rest);
      }) as typeof source.connect;
      const start = source.start.bind(source);
      source.start = ((...args: Parameters<typeof source.start>) => {
        stats.started += 1;
        return start(...args);
      }) as typeof source.start;
      return source;
    };
  });
  await page.goto('/app');
  const start = page.getByRole('button', { name: '음성 녹음 시작', exact: true });
  const composer = page.getByLabel('메시지', { exact: true });
  await expect(start).toBeEnabled();
  await expect(page.getByLabel('인식된 음성 (수정 후 전송)')).toHaveCount(0);
  await expect(page.getByLabel('음성 선택', {exact:true})).toHaveCount(0);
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

  // Turning the toggle off stops playback, changes the label, and skips server TTS.
  await page.getByRole('button', { name: '보이스 재생', exact: true }).click();
  await expect(page.getByRole('button', { name: '보이스 생성하지 않음', exact: true }))
    .toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 중지됨');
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
});

async function send(page: Page, text: string) {
  await page.getByRole('textbox', { name: '메시지' }).fill(text);
  await page.getByRole('button', { name: '보내기' }).click();
}
