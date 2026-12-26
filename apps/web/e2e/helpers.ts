import { expect } from "@playwright/test";
import type { Page } from "@playwright/test";

/** 에이전트 응답과 사용자 발화는 대화 패널 안에, 입력줄은 패널 하단에 배치된다. */
export async function assertSubtitlePlacement(page: Page): Promise<void> {
  const response = await page.getByRole("region", { name: "에이전트 응답" }).boundingBox();
  const user = await page.getByRole("region", { name: "내 발화" }).boundingBox();
  const workspace = await page.locator(".chat-workspace").boundingBox();
  if (!response || !user || !workspace) {
    throw new Error("Both messages and the chat workspace must be visible");
  }
  // Long messages scroll inside the drawer; use the scroll viewport as the clip
  // region so overflowing text is checked where it is actually visible.
  const clip = await page.locator(".chat-drawer").evaluate((drawer) => {
    let node: HTMLElement | null = drawer;
    while (node) {
      const style = window.getComputedStyle(node);
      const scrolls =
        (style.overflowY === "auto" || style.overflowY === "scroll") &&
        node.scrollHeight > node.clientHeight + 1;
      if (scrolls) {
        const rect = node.getBoundingClientRect();
        return { x: rect.x, y: rect.y, width: rect.width, height: rect.height };
      }
      node = node.parentElement;
    }
    const rect = drawer.getBoundingClientRect();
    return { x: rect.x, y: rect.y, width: rect.width, height: rect.height };
  });
  for (const box of [response, user]) {
    expect(box.x).toBeGreaterThanOrEqual(workspace.x - 1);
    expect(box.x + box.width).toBeLessThanOrEqual(workspace.x + workspace.width + 1);
    expect(box.x).toBeGreaterThanOrEqual(clip.x - 1);
    expect(box.x + box.width).toBeLessThanOrEqual(clip.x + clip.width + 1);
  }
  expect(clip.y).toBeGreaterThanOrEqual(workspace.y - 1);
  expect(clip.y + clip.height).toBeLessThanOrEqual(workspace.y + workspace.height + 1);
  expect(user.y).toBeLessThanOrEqual(response.y + response.height + 1);
}

/** 메시지 입력줄이 현재 뷰포트 안에 완전히 보이는지 검사한다. */
export async function assertInputInsideScene(page: Page): Promise<void> {
  const workspace = await page.locator(".chat-workspace").boundingBox();
  const input = await page.getByRole("textbox", { name: "메시지" }).boundingBox();
  const viewport = page.viewportSize();
  expect(workspace).not.toBeNull();
  expect(input).not.toBeNull();
  if (!workspace || !input || !viewport) throw new Error("Chat workspace and input must be visible");
  expect(input.x).toBeGreaterThanOrEqual(workspace.x - 1);
  expect(input.x + input.width).toBeLessThanOrEqual(workspace.x + workspace.width + 1);
  expect(input.y).toBeGreaterThanOrEqual(0);
  expect(input.y + input.height).toBeLessThanOrEqual(viewport.height + 1);
}
