// CF-WO-002 浏览器验证 步骤10：pricing-lab 无对象看板页直接运行只读场景（tab 1）。
// 报价编辑页：直接运行候选场景，切报价对象后待确认事项不串对象，切回可找回并确认。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const api = async (path) => {
    const response = await page.request.get(origin + path);
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };

  await page.goto(origin + "/board", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  if (!await page.getByTestId("page-run-board_summary").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-board_summary").waitFor();
  if (!await page.getByTestId("page-run-board_summary").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-board_summary").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="succeeded"]'));
  check(true, "S02 报价看板（无对象页面）直接运行只读场景成功");

  // 报价编辑页：候选 + 切对象隔离 + 切回找回 + 确认
  await page.getByRole("button", { name: "报价编辑", exact: true }).click();
  await page.getByTestId("quote-select").waitFor();
  await page.getByTestId("quote-select").selectOption("Q101");
  const before = await api("/api/business/quotes/Q101");
  await page.getByTestId("discount-draft").fill("15");
  if (!await page.getByTestId("page-run-suggest_discount").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-suggest_discount").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  check(true, "S02 报价页直接发起折扣候选");
  await page.getByTestId("quote-select").selectOption("Q102");
  await page.waitForTimeout(700);
  check((await page.locator('[data-testid="page-run-card"]').count()) === 0
        || (await page.locator('[data-testid="page-run-card"]').allInnerTexts())
             .every((text) => !text.includes("suggest_discount")),
        "S02 切到 Q102 后不显示 Q101 的待确认候选");
  await page.getByTestId("quote-select").selectOption("Q101");
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  check(true, "S02 切回 Q101 后待确认候选按原页面/对象找回");
  await page.getByTestId("activity-confirm").first().click();
  await page.waitForFunction((version) => {
    const el = document.querySelector('[data-testid="formal-quote"]');
    return el && el.textContent.includes("折扣 15%")
      && el.textContent.includes(`v${Number(version) + 1}`);
  }, before.version);
  const after = await api("/api/business/quotes/Q101");
  check(after.discount === 15 && after.version === String(Number(before.version) + 1),
        "S02 报价候选确认后按领域规则保存并回读：" + JSON.stringify(after));

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
