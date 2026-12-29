// CF-WO-002 R1-02 浏览器验证 步骤11：单条页面活动轮询链。
// 同一页面/对象连续多次直接运行与确认后，固定窗口内的活动查询次数不得随
// 操作次数增长（允许每次操作一次即时刷新）；切对象及回来、找回与实际确认
// 仍然可用。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  let activityRequests = 0;
  page.on("request", (req) => {
    if (req.url().includes("/api/pages/") && req.url().includes("/runs")) activityRequests += 1;
  });
  const measure = async (ms) => {
    const start = activityRequests;
    await page.waitForTimeout(ms);
    return activityRequests - start;
  };

  await page.goto(origin + "/list", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("row", { name: /002/ }).click();
  if (!await page.getByTestId("page-run-read_document").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-read_document").waitFor();
  await page.waitForTimeout(1000); // 轮询稳定
  const baseline = await measure(2000);
  check(baseline >= 2 && baseline <= 8, `R1-02 基线轮询速率正常（2 秒 ${baseline} 次）`);

  // 同一对象连续 5 次直接运行（每次允许一次即时刷新）
  for (let i = 0; i < 5; i++) {
    if (!await page.getByTestId("page-run-read_document").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
    await page.getByTestId("page-run-read_document").click();
    await page.waitForTimeout(350);
  }
  await page.waitForTimeout(1200); // 运行与即时刷新收敛
  const afterRuns = await measure(2000);
  check(afterRuns <= baseline + 3,
        `R1-02 连续 5 次直接运行后轮询不累积（基线 ${baseline}，之后 ${afterRuns}；修复前约 ${baseline}+20）`);

  // 候选 + 确认/不采用（每次操作允许一次即时刷新）
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await page.waitForTimeout(800);
  const baselineDoc = await measure(2000);
  for (let i = 0; i < 2; i++) {
    if (!await page.getByTestId("page-run-suggest_note").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
    await page.getByTestId("page-run-suggest_note").click();
    await page.waitForFunction(() =>
      document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
    await page.getByTestId(i === 0 ? "activity-confirm" : "activity-reject").first().click();
    if (i !== 0) await page.getByRole("button", { name: "确认不采用", exact: true }).first().click();
    await page.waitForTimeout(500);
  }
  await page.waitForTimeout(1200);
  const afterDecisions = await measure(2000);
  check(afterDecisions <= baselineDoc + 3,
        `R1-02 确认/不采用后轮询不累积（基线 ${baselineDoc}，之后 ${afterDecisions}）`);

  // 功能保持：切对象再回来，待确认候选可找回并处理
  if (!await page.getByTestId("page-run-suggest_note").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-suggest_note").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.getByRole("row", { name: /002/ }).click();
  await page.waitForTimeout(700);
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'),
    undefined, { timeout: 10000 });
  check(true, "R1-02 切页再回来后待确认候选仍可找回");
  const beforeReject = await page.request.get(origin + "/api/business/documents/001").then((r) => r.json());
  await page.getByTestId("activity-reject").first().click();
  await page.getByRole("button", { name: "确认不采用", exact: true }).first().click();
  await page.waitForTimeout(600);
  const formal = await page.request.get(origin + "/api/business/documents/001").then((r) => r.json());
  check(formal.version === beforeReject.version && formal.note === beforeReject.note,
        "R1-02 不采用后正式数据不变（领域服务回读）");
  const final = await measure(2000);
  check(final <= baselineDoc + 3, `R1-02 全部操作后轮询仍为单链（2 秒 ${final} 次）`);

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  console.log("counts: " + JSON.stringify({ baseline, afterRuns, baselineDoc, afterDecisions, final }));
  return result;
}
