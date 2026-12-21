import { test, expect } from '@playwright/test';

type AudioStats = { started: number; connectedToDestination: number; ended: number };

test('floating PTT auto-submits with stable composer on desktop and mobile', async ({ page, context }) => {
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', { options: {
    protocol: 'ctap2', transport: 'internal', hasResidentKey: true,
    hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true,
  } });
  await page.goto('/setup');
  await page.getByLabel('Setup Token', { exact: true }).fill('synthetic-browser-setup-token-not-a-real-secret-123456');
  await page.getByRole('button', { name: '소유자 Passkey 등록' }).click();
  await expect(page.getByRole('heading', { name: '보안 설정' })).toBeVisible();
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
  await page.getByRole('button',{name:'음성 출력 중지',exact:true}).click();
  await expect(page.locator('.voice-dock [aria-live]')).toContainText('음성 재생 중지됨');
});
