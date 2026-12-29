// 第二轮整改验证 步骤6（R2-04）：异步交错不抢占用户当前工作。
// A：详情页确认他对象候选时，人为延迟详情回读并在期间输入——迟到回读不得覆盖新草稿；
// B：一次性"回到原页面/对象"定位后，手动切对象并输入；确认他对象候选后
//    数据刷新不得把选中对象切回旧目标、不得丢当前草稿。
// 同时回归：同对象 D2 保留、跨页来源与找回入口。
// 在 review-lab 实例页面执行（alice 已登录）。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const api = async (path, options) => {
    const response = await page.request[options?.method === "POST" ? "post" : "get"](origin + path, options?.body ? { data: options.body } : {});
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };
  const uid = () => "r2-" + Math.random().toString(16).slice(2) + Date.now().toString(16);
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const proposeScore = async (reportId, score, version) => {
    const response = await api(`/api/sessions/${sessionId}/turns`, { method: "POST", body: {
      request_id: uid(), scene_id: "review_lab.suggest_score", prompt: `R2-04 ${reportId} 候选`,
      delay_ms: 10,
      page: { page_id: "review_lab.analysis",
              object: { type: "review_lab.report", id: reportId, version },
              draft: { score }, draft_base_version: version },
    } });
    for (let i = 0; i < 200; i++) {
      const run = await api(`/api/runs/${response.id}`);
      if (run.status === "waiting_action") return run;
      await page.waitForTimeout(50);
    }
    throw new Error("候选未就绪");
  };
  const activeReport = () => page.evaluate(() => {
    const el = [...document.querySelectorAll("[data-testid^=report-]")]
      .find((item) => item.className === "save");
    return el ? el.getAttribute("data-testid") : null;
  });

  // ---- A：延迟回读不得覆盖回读等待期间输入的新草稿（资料详情页）
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  const report2 = await api("/api/business/reports/002");
  await proposeScore("002", 85, report2.version);
  await page.getByTestId("crosspage-card").waitFor();
  // 人为延迟详情回读（固定延迟窗口，在窗口内完成输入）
  await page.route("**/api/business/documents/001", async (route) => {
    await page.waitForTimeout(800);
    await route.continue();
  });
  await page.getByTestId("crosspage-confirm").click();
  await page.waitForTimeout(200); // 回读已触发但处于 800ms 延迟窗口内
  await page.getByTestId("note-draft").fill("延迟回读期间新输入的草稿");
  // 等本次回读实际完成后再取消路由（避免在途 handler 被提前释放）
  await page.waitForResponse((response) => response.url().includes("/api/business/documents/001"));
  await page.unroute("**/api/business/documents/001");
  await page.waitForTimeout(400);
  const keptNote = await page.getByTestId("note-draft").inputValue();
  check(keptNote === "延迟回读期间新输入的草稿",
        "R2-04-A 迟到回读不覆盖用户新输入的草稿（当前：" + keptNote + "）");

  // ---- B：一次性定位后，确认他对象候选不抢占当前选择与草稿（审阅分析页）
  await page.getByRole("button", { name: "审阅分析", exact: true }).click();
  await page.getByTestId("report-001").waitFor();
  const report2b = await api("/api/business/reports/002");
  await proposeScore("002", 88, report2b.version);
  // 用找回入口一次性定位到 002
  await page.getByTestId("crosspage-locate").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="report-002"]')?.className === "save");
  check(true, "R2-04-B 定位入口一次性跳转到原对象 002");
  // 手动切回 001 并输入 63
  await page.getByTestId("report-001").click();
  await page.getByTestId("score-draft").fill("63");
  // 确认 002 的候选（会话卡片，此时为非当前对象的恢复卡片）
  await page.getByTestId("crosspage-card").waitFor();
  await page.getByTestId("crosspage-confirm").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="report-002"]')?.textContent.includes("v"));
  await page.waitForTimeout(800); // 等待确认引发的数据刷新完成
  const selected = await activeReport();
  check(selected === "report-001",
        "R2-04-B 确认他对象后不抢占手动选择的对象（当前选中：" + selected + "）");
  const keptDraft = await page.getByTestId("score-draft").inputValue();
  check(keptDraft === "63", "R2-04-B 当前对象草稿保持（当前：" + keptDraft + "）");
  const after2 = await api("/api/business/reports/002");
  check(after2.version !== report2b.version, "R2-04-B 002 候选已确认保存（v" + after2.version + "）");

  // ---- 回归：同对象 D2 保留与跨页来源
  await page.getByTestId("report-001").click();
  const report1 = await api("/api/business/reports/001");
  await page.getByTestId("score-draft").fill("85");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_score");
  await page.locator('textarea[aria-label="工作请求"]').fill("R2-04 回归 D1");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="pending-card"] button.confirm'));
  await page.getByTestId("score-draft").fill("95");
  await page.locator('[data-testid="pending-card"] button.confirm').click();
  const expectedV1 = Number(report1.version) + 1;
  await page.waitForFunction((expected) =>
    document.querySelector('[data-testid="report-001"]')?.textContent.includes("v" + expected),
    expectedV1);
  const d2 = await page.getByTestId("score-draft").inputValue();
  check(d2 === "95", "回归：同对象确认后 D2 草稿保留（当前：" + d2 + "）");
  const origins = await page.getByTestId("msg-origin").allInnerTexts();
  check(origins.some((text) => text.includes("002")), "回归：跨页消息保留对象来源标注");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
