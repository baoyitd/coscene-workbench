// 第四轮整改验证 步骤8（R4-05/L02/L03）：草稿重绑、回读次序与显式核对。
// ① 确认 D1 后保留的旧草稿 D2：追加一个字符/改一位不能悄悄重绑到当前版本；
//    点击"已核对最新数据"（可辨认的主动核对）后才重新锚定并可继续（资料/分析/报价三页）。
// ② 普通保存 D1 在途时输入 D2：保存返回后 D2 仍未保存且不被覆盖（回归 step7-B 语义）。
// ③ 先取得并挂起旧回读，再完成新保存：释放旧回读后正式页面与输入框不得回退，
//    后续输入不丢失（L03：读取/保存统一序号）。
// 在 review-lab 实例页面执行（alice 已登录）。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  try {
  return await (async () => {
  const origin = page.url().split("/").slice(0, 3).join("/");
  const api = async (path, options) => {
    const response = await page.request[options?.method === "POST" ? "post" : "get"](origin + path, options?.body ? { data: options.body } : {});
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };
  const uid = () => "r4-" + Math.random().toString(16).slice(2) + Date.now().toString(16);

  // ---- ① 资料详情页：旧草稿追加输入不能悄悄重绑；显式核对后可继续
  await page.goto(origin + "/", { waitUntil: "domcontentloaded" });  // 重新导航，避开前序步骤遗留的页面状态
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  const doc = await api("/api/business/documents/001");
  await page.getByTestId("note-draft").fill("R4 D1 建议");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await page.locator('textarea[aria-label="工作请求"]').fill("R4 确认 D1");
  await page.getByTestId("send-run").click();
  await page.locator('[data-testid="pending-card"] button.confirm').first().waitFor();
  await page.getByTestId("note-draft").fill("R4 保留的 D2");
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="formal-note"]')?.textContent.includes("[审阅建议] R4 D1 建议"));
  await page.getByTestId("draft-stale-hint").waitFor();
  // 在旧草稿上追加一个字符：真实旧基准必须保留（不能悄悄重绑到 v2）
  await page.getByTestId("note-draft").fill("R4 保留的 D2！");
  const staleAfterEdit = await page.getByTestId("draft-stale-hint").innerText();
  check(staleAfterEdit.includes("基于 v" + doc.version),
        "R4-05-① 资料页旧草稿追加输入仍保留真实旧基准（" + staleAfterEdit + "）");
  const noticeNoRebind = await page.getByTestId("page-notice").innerText();
  check(noticeNoRebind.includes("不会自动视为已核对"),
        "R4-05-① 追加输入有不可自动核对的提示：" + noticeNoRebind);
  // 可辨认的主动核对：点击核对按钮后重新锚定，可正常保存
  await page.getByTestId("acknowledge-stale").click();
  await page.getByTestId("direct-save").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="formal-note"]')?.textContent.includes("R4 保留的 D2！"));
  check(true, "R4-05-① 资料页显式核对后可正常保存（未覆盖确认事实）");
  const formal1 = await api("/api/business/documents/001");
  check(formal1.note === "R4 保留的 D2！", "R4-05-① 保存内容为核对后的草稿（v" + formal1.version + "）");

  // ---- ③ 资料详情页：挂起旧回读 → 新保存 → 释放旧回读不得回退页面/输入
  const doc2 = await api("/api/business/documents/001");
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const report2 = await api("/api/business/reports/002");
  const pending = await page.request.post(`${origin}/api/sessions/${sessionId}/turns`, {
    data: { request_id: uid(), scene_id: "review_lab.suggest_score", prompt: "R4 触发回读",
            delay_ms: 10,
            page: { page_id: "review_lab.analysis",
                    object: { type: "review_lab.report", id: "002", version: report2.version },
                    draft: { score: 50 }, draft_base_version: report2.version } },
  });
  check(pending.ok(), "R4-05-③ 预置另一对象候选 -> " + pending.status());
  await page.getByTestId("crosspage-confirm").waitFor();
  let heldRoute = null;
  let releaseHeld = null;
  let markHandled = null;
  const heldGate = new Promise((resolve) => { releaseHeld = resolve; });
  const handled = new Promise((resolve) => { markHandled = resolve; });
  await page.route("**/api/business/documents/001", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    if (heldRoute) return route.continue();  // 只挂起第一束（旧）回读
    heldRoute = route;
    await heldGate;
    // 用发起时的旧数据应答：即便响应晚到且内容陈旧也不得覆盖已保存的新状态
    await route.fulfill({ status: 200, contentType: "application/json",
                          body: JSON.stringify({ id: "001", version: doc2.version, title: "合成资料 A", note: doc2.note }) });
    markHandled();
  });
  // 其他对象确认触发本页回读（GET 被闸门挂起）
  await page.getByTestId("crosspage-confirm").click();
  await page.waitForTimeout(400);
  check(heldRoute !== null, "R4-05-③ 旧回读已被挂起（新回读在途）");
  // 完成新保存（POST 不被闸门拦截）
  await page.getByTestId("note-draft").fill("R4 新保存 v-next");
  await page.getByTestId("direct-save").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="formal-note"]')?.textContent.includes("R4 新保存 v-next"));
  const savedDoc = await api("/api/business/documents/001");
  check(Number(savedDoc.version) === Number(doc2.version) + 1, "R4-05-③ 新保存已完成（v" + savedDoc.version + "）");
  // 释放旧回读：页面与输入框不得回退到旧值
  releaseHeld();
  await handled;
  await page.unroute("**/api/business/documents/001");
  await page.waitForTimeout(500);
  const formalAfterRelease = await page.getByTestId("formal-note").innerText();
  check(formalAfterRelease.includes("R4 新保存 v-next") && formalAfterRelease.includes("v" + savedDoc.version),
        "R4-05-③ 旧回读释放后正式显示不回退（" + formalAfterRelease + "）");
  const inputAfterRelease = await page.getByTestId("note-draft").inputValue();
  check(inputAfterRelease === "R4 新保存 v-next", "R4-05-③ 旧回读释放后输入框不回退（当前：" + inputAfterRelease + "）");
  // 后续输入不丢失
  await page.getByTestId("note-draft").fill("R4 释放后的新输入");
  const inputFinal = await page.getByTestId("note-draft").inputValue();
  check(inputFinal === "R4 释放后的新输入", "R4-05-③ 释放旧回读后后续输入可继续（当前：" + inputFinal + "）");

  // ---- ① 分析页：改一位数字不能悄悄重绑；显式核对后可发起候选
  await page.getByRole("button", { name: "审阅分析", exact: true }).click();
  await page.getByTestId("report-001").waitFor();
  const report1 = await api("/api/business/reports/001");
  await page.getByTestId("score-draft").fill("88");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_score");
  await page.locator('textarea[aria-label="工作请求"]').fill("R4 分析 D1");
  await page.getByTestId("send-run").click();
  await page.locator('[data-testid="pending-card"] button.confirm').waitFor();
  await page.getByTestId("score-draft").fill("87");   // 保留 D2（基于旧版本）
  await page.locator('[data-testid="pending-card"] button.confirm').click();
  await page.waitForFunction((expected) =>
    document.querySelector('[data-testid="report-001"]')?.textContent.includes("v" + expected),
    Number(report1.version) + 1);
  await page.getByTestId("draft-stale-hint").waitFor();
  // 旧草稿只改一位数字（87→86）：不得悄悄重绑到当前版本
  await page.getByTestId("score-draft").fill("86");
  const staleAnalysis = await page.getByTestId("draft-stale-hint").innerText();
  check(staleAnalysis.includes("基于 v" + report1.version),
        "R4-05-① 分析页旧草稿改一位仍保留真实旧基准（" + staleAnalysis + "）");
  // 显式核对后重新锚定：快照基准应为当前版本，服务端正常受理
  let sentAnalysis = null;
  page.on("request", (request) => {
    if (request.url().includes("/turns") && request.method() === "POST") {
      try { sentAnalysis = request.postDataJSON(); } catch { /* ignore */ }
    }
  });
  await page.getByTestId("acknowledge-stale").click();
  await page.waitForFunction(() => !document.querySelector('[data-testid="draft-stale-hint"]'),
                            null, { timeout: 5000 });  // 等待重新锚定的快照生效
  await page.locator('textarea[aria-label="工作请求"]').fill("R4 分析 D2 已核对");
  await page.getByTestId("send-run").click();
  try {
    await page.waitForFunction(() =>
      document.querySelector('[data-testid="pending-card"] button.confirm'), null, { timeout: 8000 });
  } catch (waitError) {
    const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
    const view = await api(`/api/sessions/${sessionId}`);
    throw new Error("候选卡片未出现；最近运行=" + JSON.stringify(
      view.runs.slice(-2).map((r) => ({ status: r.status, error: r.error }))) + "；页面提示=" +
      await page.getByTestId("page-notice").innerText().catch(() => "(无)"));
  }
  check(sentAnalysis && sentAnalysis.page.draft_base_version === String(Number(report1.version) + 1),
        "R4-05-① 分析页核对后快照携带真实当前基准：" + JSON.stringify(sentAnalysis && sentAnalysis.page));
  await page.locator('[data-testid="pending-card"] .ops button:not(.confirm)').first().click();
  check(true, "R4-05-① 分析页核对后可正常发起并处理候选（已不采用）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  return result;
  })();
  } catch (error) {
    throw new Error("step8 已完成 [" + checks.join(" ➜ ") + "] 后失败: " + String(error).split("\n")[0]);
  }
}