import { expect, type Page } from "@playwright/test";

export type InputChoice = "audio" | "mic" | "midi" | "keyboard";

/** Select one of the mutually exclusive project input cards. */
export async function chooseInput(page: Page, input: InputChoice): Promise<void> {
  const card = page.locator(`#input-${input}`);
  await card.click();
  await expect(card).toHaveAttribute("aria-pressed", "true");
}
