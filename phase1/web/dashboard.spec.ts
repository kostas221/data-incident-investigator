import { test, expect } from "@playwright/test";
test.use({
  launchOptions: { channel: process.env.DII_BROWSER || "chrome" },
  viewport: { width: 1380, height: 920 },
});
const base = process.env.DII_TEST_URL;
test.skip(!base, "Point DII_TEST_URL at a disposable local service");
test("investigate, inspect evidence, review and export", async ({ page }) => {
  test.setTimeout(150000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const shot = async (name: string) => {
    await page.evaluate(() => window.scrollTo(0, 0));
    if (process.env.DII_SCREENSHOTS)
      await page.screenshot({
        path: process.env.DII_SCREENSHOTS + "/" + name + ".png",
        fullPage: true,
      });
  };
  const click = async (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await page.goto(base!);
  await expect(page.getByText("Daily net revenue").first()).toBeVisible();
  await page.getByRole("button", { name: /Invoices/ }).click();
  await expect(page.getByText("€415").first()).toBeVisible();
  await page.getByRole("button", { name: /Shop/ }).click();
  await click("Start investigation");
  await expect(page.getByText("recheck", { exact: true })).toBeVisible({
    timeout: 20000,
  });
  await expect(page.getByText("o0000805")).toBeVisible();
  await click("Next");
  await expect(page.getByText("9–16 of 60")).toBeVisible();
  await click("Previous");
  await shot("investigation");
  await click("Source");
  await expect(page.getByText("€93,000")).toBeVisible();
  await click("SQL");
  await expect(page.locator("pre").last()).toContainText("store_code");
  await click("Validate correction");
  await expect(page.getByText("SQL diff")).toBeVisible({ timeout: 105000 });
  await expect(page.getByText("AST · Join.on")).toBeVisible();
  const lines = page.locator("pre").first().locator("span");
  expect((await lines.last().boundingBox())!.y).toBeGreaterThan(
    (await lines.first().boundingBox())!.y,
  );
  await shot("review");
  for (const [suffix, button] of [
    [".sql", "Download singular test"],
    [".yml", "Download unit test"],
  ]) {
    await page.locator("summary").filter({ hasText: suffix }).click();
    const dl = page.waitForEvent("download");
    await page.getByText(button).click();
    expect((await dl).suggestedFilename()).toMatch(new RegExp(suffix + "$"));
  }
  await page.getByLabel("Reviewer name").fill("UI test reviewer");
  await click("Approve correction");
  await click("Confirm approval");
  await expect(page.getByText("Download Git patch")).toBeVisible();
  const patch = page.waitForEvent("download");
  await page.getByText("Download Git patch").click();
  expect((await patch).suggestedFilename()).toBe("0001-dii.patch");
  if (process.env.DII_SCREENSHOTS)
    await page
      .getByText("Git export", { exact: true })
      .scrollIntoViewIfNeeded();
  await shot("export");
  await expect(page.getByText("Download approved diff")).toBeVisible();
  await page.reload();
  await expect(page.getByText("Download approved diff")).toBeVisible();
  await page.getByText("Incidents", { exact: true }).first().click();
  await expect(page.locator("tbody tr").first()).toBeVisible();
  await shot("dashboard");
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  await shot("mobile");
  expect(errors).toEqual([]);
});

test("partial report keeps verified effects and prevents review", async ({
  page,
}) => {
  await page.goto(base!);
  await page.getByLabel("Agent routing").selectOption("timeout");
  await page.getByText("Start investigation").click();
  await expect(page.getByText(/Unresolved -€11,000/)).toBeVisible({
    timeout: 15000,
  });
  await expect(page.getByText("Validate correction")).toHaveCount(0);
});
test("loading, empty history and closed states", async ({ page }) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/v1/projects", async (route) => {
    await gate;
    await route.continue();
  });
  await page.route("**/v1/runs?*", (route) => route.fulfill({ json: [] }));
  await page.goto(base!);
  await expect(page.getByText("Loading projects…")).toBeVisible();
  release();
  await expect(page.getByText(/No runs yet/)).toBeVisible();
  for (const state of ["failed", "cancelled", "rejected", "stale"]) {
    const id = "test-" + state;
    await page.route("**/v1/runs/" + id, (route) =>
      route.fulfill({
        json: {
          id,
          state,
          kind: "proposal",
          options: { route: "team" },
          incident: { case_id: "sample", preset: "shop" },
          allowed_actions: [],
        },
      }),
    );
    await page.route("**/v1/runs/" + id + "/events*", (route) =>
      route.fulfill({ json: { events: [], terminal: true } }),
    );
    await page.goto(base + "/#run/" + id);
    await expect(page.locator(".badge")).toHaveText(state);
    await expect(page.getByText("Approve correction")).toHaveCount(0);
  }
});
test("approval and draft request are separate actions", async ({ page }) => {
  test.skip(
    process.env.DII_FAKE_TARGET !== "1",
    "Disposable configuration required",
  );
  test.setTimeout(150000);
  await page.goto(base!);
  await page.getByRole("button", { name: /Invoices/ }).click();
  await page.getByText("Start investigation").click();
  await page.getByText("Validate correction").click({ timeout: 30000 });
  await page
    .getByLabel("Reviewer name")
    .fill("UI test reviewer", { timeout: 90000 });
  await expect(page.getByText("Request draft PR")).toHaveCount(0);
  await page.getByText("Approve correction").click();
  await page.getByRole("button", { name: "Confirm approval" }).click();
  await page.getByText("Request draft PR").click();
  await page.getByText("Confirm draft request").click();
  await expect(
    page.getByText(/Waiting for the separate publisher/),
  ).toBeVisible();
  await expect(page.getByText("Open draft PR")).toHaveCount(0);
});
