import { expect } from "@playwright/test";
import type { Page } from "@playwright/test";

/** 에이전트 응답 자막은 캔버스 위, 사용자 발화 자막은 캔버스 아래에 있는지 검사. */
export async function assertSubtitlePlacement(page: Page): Promise<void> {
  const response = await page.getByRole("region", { name: "에이전트 응답" }).boundingBox();
  const avatar = await page.locator(".avatar-canvas").boundingBox();
  const user = await page.getByRole("region", { name: "내 발화" }).boundingBox();
  if (!response || !avatar || !user) throw new Error("Both subtitles and the character must be visible");
  expect(response.y + response.height).toBeLessThanOrEqual(avatar.y + 1);
  expect(user.y).toBeGreaterThanOrEqual(avatar.y + avatar.height - 1);
}

/** 메시지 입력이 아바타 스테이지(장면) 안에 완전히 보이는지 검사. */
export async function assertInputInsideScene(page: Page): Promise<void> {
  const stage = await page.locator(".avatar-stage").boundingBox();
  const input = await page.getByRole("textbox", { name: "메시지" }).boundingBox();
  expect(stage).not.toBeNull();
  expect(input).not.toBeNull();
  if (!stage || !input) throw new Error("Character and input must be visible");
  expect(input.x).toBeGreaterThanOrEqual(stage.x);
  expect(input.y).toBeGreaterThanOrEqual(stage.y);
  expect(input.x + input.width).toBeLessThanOrEqual(stage.x + stage.width + 1);
  expect(input.y + input.height).toBeLessThanOrEqual(stage.y + stage.height + 1);
}
