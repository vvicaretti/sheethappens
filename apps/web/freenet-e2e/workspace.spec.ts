import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";

function toneWav(): Buffer {
  const rate = 22050;
  const wav = Buffer.alloc(44 + rate * 2);
  wav.write("RIFF", 0);
  wav.writeUInt32LE(wav.length - 8, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(rate, 24);
  wav.writeUInt32LE(rate * 2, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(rate * 2, 40);
  for (let sample = 0; sample < rate; sample++) {
    const time = sample / rate;
    wav.writeInt16LE(Math.round(18000 * Math.sin(2 * Math.PI * 440 * time) * (1 - time)), 44 + sample * 2);
  }
  return wav;
}

test("the Freenet bundle transcribes locally and reopens its project and score", async ({ page }) => {
  const backendRequests: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) backendRequests.push(request.url());
  });

  await page.goto("/");
  await expect(page.getByRole("heading", { name: /You play/ })).toBeVisible();
  await page.getByRole("textbox", { name: "Project title (optional)" }).fill("Freenet smoke test");
  await page.getByRole("button", { name: "New project" }).click();
  const wav = toneWav();
  await page.locator("#file").setInputFiles({ name: "tone.wav", mimeType: "audio/wav", buffer: wav });
  await expect(page.getByLabel("Listen to the recording")).toBeVisible();
  await page.getByRole("button", { name: "Transcribe", exact: true }).click();
  await expect(page.getByText("Detected 1 notes.", { exact: true })).toBeVisible({ timeout: 35_000 });

  await page.getByRole("button", { name: "Open score editor" }).click();
  await expect(page.getByText("score rendered", { exact: true })).toBeVisible();
  const [exported] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download MusicXML" }).click(),
  ]);
  const xml = await readFile(await exported.path(), "utf8");
  expect(xml).toContain("<step>A</step>");

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download project" }).click(),
  ]);
  const archive = await readFile(await download.path());
  expect(Buffer.from(JSON.parse(archive.toString()).audio.data, "base64")).toEqual(wav);

  await page.reload();
  await page.locator("#landing-open-project").setInputFiles({
    name: "project.json", mimeType: "application/json", buffer: archive,
  });
  await expect(page.getByLabel("Project title", { exact: true })).toHaveValue("Freenet smoke test");
  await expect(page.getByText(/Restored 1 score revisions/)).toBeVisible();
  await page.getByRole("button", { name: "Open score editor" }).click();
  await expect(page.getByText("score rendered", { exact: true })).toBeVisible();
  expect(backendRequests).toEqual([]);
});
