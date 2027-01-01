import { test, expect } from "@playwright/test";
test.use({
  launchOptions: { channel: process.env.DII_BROWSER || "chrome" },
  viewport: { width: 1380, height: 920 },
});
test.skip(
  !process.env.DII_MOCK_URL,
  "Requires tests.ui_hybrid server with fake provider",
);
test("Hybrid mode, receipts, evidence, sandbox remediation, approval and replay", async ({
  page,
}) => {
  test.setTimeout(150000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(process.env.DII_MOCK_URL!);
  await expect(
    page.getByRole("button", { name: "Offline", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Live AI", exact: true }).click();
  await expect(page.locator("select option[value=timeout]")).toHaveCount(0);
  await expect(page.locator(".billing")).toContainText("$0.06");
  await page.getByRole("button", { name: "Start Live AI run" }).click();
  await expect(page.locator(".telemetry")).toContainText("4 / 8", {
    timeout: 30000,
  });
  await expect(page.locator(".verification")).toContainText(
    "SQL replay and cited evidence agree",
    { timeout: 15000 },
  );
  await expect(page.locator(".telemetry")).toContainText("140");
  await expect(page.locator(".telemetry")).toContainText("$0.000360");
  await expect(page.locator("[data-kind=evidence_handoff]")).toHaveCount(1);
  await expect(page.locator("[data-kind=llm_completed]")).toHaveCount(4);
  await expect(
    page.locator("[data-kind=checkpoint_saved]").first(),
  ).toBeVisible();
  await expect(page.getByText("60 of 788 source rows affected")).toBeVisible();
  await expect(page.getByText(/QR hint/).first()).toBeVisible();
  for (const [name, extension] of [
    ["ODCS", "yaml"],
    ["OpenLineage", "json"],
  ]) {
    const download = page.waitForEvent("download");
    await page.getByRole("link", { name: new RegExp(name) }).click();
    expect((await download).suggestedFilename()).toMatch(
      new RegExp(extension + "$"),
    );
  }
  await page.reload();
  await expect(page.locator(".telemetry")).toContainText("$0.000360");
  await expect(page.locator("[data-kind=llm_completed]")).toHaveCount(4);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  await page.setViewportSize({ width: 1380, height: 920 });
  await page.getByRole("button", { name: "Replay" }).click();
  await expect(page.getByText("Stored replay · no new calls")).toBeVisible();
  await page.getByRole("link", { name: /Original run/ }).click();
  await page.getByRole("button", { name: "Validate correction" }).click();
  await expect(page.getByText("SQL diff")).toBeVisible({ timeout: 105000 });
  await expect(page.getByText("AST · Join.on")).toBeVisible();
  await expect(page.locator("[data-kind=sandbox_check]").first()).toBeVisible();
  await page.getByLabel("Reviewer name").fill("Hybrid UI reviewer");
  await page
    .getByRole("button", { name: "Approve correction", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Confirm approval", exact: true })
    .click();
  const patch = page.waitForEvent("download");
  await page.getByText("Download Git patch").click();
  expect((await patch).suggestedFilename()).toBe("0001-dii.patch");
  expect(errors).toEqual([]);
});
