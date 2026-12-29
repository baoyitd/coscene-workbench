// 第三轮整改验证 步骤7（R3-04/R4-05）：草稿基准与普通保存。
// A：确认 D1 后旧草稿 D2 带"基于旧版本"标识；未经核对的直接保存必须被阻止、
//    正式事实不被覆盖；一次普通输入不能自动视为已核对（R4-05/L02）——用户
//    点击"已核对最新数据"（可辨认的主动核对）重新锚定后可正常保存。
// B：普通保存 D1 在途（路由闸门挂起）期间输入 D2；保存返回后 D2 仍是未保存
//    草稿；随后其他对象确认触发回读也不覆盖 D2。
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
  const uid = () => "r3-" + Math.random().toString(16).slice(2) + Date.now().toString(16);
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();

  // ---- A：未经核对的旧草稿直接保存被阻止；核对后可继续
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  const before = await api("/api/business/documents/001");
  await page.getByTestId("note-draft").fill("R3 候选 D1");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await page.locator('textarea[aria-label="工作请求"]').fill("R3 确认 D1");
  await page.getByTestId("send-run").click();
  await page.locator('[data-testid="pending-card"] button.confirm').first().waitFor();
  await page.getByTestId("note-draft").fill("R3 旧版本草稿 D2");
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="formal-note"]')?.textContent.includes("[审阅建议] R3 候选 D1"));
  await page.getByTestId("draft-stale-hint").waitFor();
  const confirmed = await api("/api/business/documents/001");
  const hint = await page.getByTestId("draft-stale-hint").innerText();
  check(hint.includes("基于 v" + before.version), "R3-04-A 旧草稿有明确基准标识：" + hint);
  // 未经核对直接保存：不得发出写请求，正式事实保持
  let saveCalled = false;
  page.on("request", (request) => {
    if (request.url().includes("/api/domain/operations/review_lab.save_note")) saveCalled = true;
  });
  await page.getByTestId("direct-save").click();
  await page.waitForTimeout(600);
  check(!saveCalled, "R3-04-A 未经核对的旧草稿保存被阻止（未发出写请求）");
  const noticeA = await page.getByTestId("page-notice").innerText();
  check(noticeA.includes("请先核对"), "R3-04-A 阻止时有明确核对提示：" + noticeA);
  const afterBlocked = await api("/api/business/documents/001");
  check(afterBlocked.note === confirmed.note && afterBlocked.version === confirmed.version,
        "R3-04-A 正式事实未被旧草稿覆盖");
  // 用户作可辨认的主动核对（点击"已核对最新数据"重新锚定）后可正常保存
  await page.getByTestId("acknowledge-stale").click();
  const noticeAck = await page.getByTestId("page-notice").innerText();
  check(noticeAck.includes("已核对"), "R4-05-A 核对动作可辨认且有确认提示：" + noticeAck);
  await page.getByTestId("note-draft").fill("R3 核对后的草稿 D3");
  await page.getByTestId("direct-save").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="formal-note"]')?.textContent.includes("R3 核对后的草稿 D3"));
  check(saveCalled, "R4-05-A 核对后保存可正常继续");

  // ---- B：保存在途期间的新输入仍是未保存草稿，后续回读不覆盖
  await page.getByRole("button", { name: "审阅分析", exact: true }).click();
  await page.getByTestId("report-002").waitFor();
  await page.getByTestId("report-002").click();
  const report2 = await api("/api/business/reports/002");
  await page.getByTestId("score-draft").fill("82");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_score");
  await page.locator('textarea[aria-label="工作请求"]').fill("R3 其他对象待确认");
  await page.getByTestId("send-run").click();
  await page.locator('[data-testid="pending-card"] button.confirm').waitFor();
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await page.getByTestId("crosspage-confirm").waitFor();
  await page.getByTestId("note-draft").fill("R3 先保存 D1");
  // 挂起普通保存，在窗口内输入 D2
  await page.route("**/api/domain/operations/review_lab.save_note", async (route) => {
    await page.waitForTimeout(800);
    await route.continue();
  });
  await page.getByTestId("direct-save").click();
  await page.waitForTimeout(200);
  await page.getByTestId("note-draft").fill("R3 保存期间新输入 D2");
  const saveDone = page.waitForResponse((response) =>
    response.url().includes("/api/domain/operations/review_lab.save_note")
      && response.request().method() === "POST");
  await saveDone;
  await page.unroute("**/api/domain/operations/review_lab.save_note");
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="formal-note"]')?.textContent.includes("R3 先保存 D1"));
  const afterSaveDraft = await page.getByTestId("note-draft").inputValue();
  check(afterSaveDraft === "R3 保存期间新输入 D2",
        "R3-04-B 保存返回后新输入仍是未保存草稿（当前：" + afterSaveDraft + "）");
  const noticeB = await page.getByTestId("page-notice").innerText();
  check(noticeB.includes("仍未保存") || noticeB.includes("未保存"),
        "R3-04-B 保存返回后明确提示新输入未保存：" + noticeB);
  // 其他对象确认触发回读：D2 不被覆盖
  const reload = page.waitForResponse((response) =>
    response.url().includes("/api/business/documents/001") && response.request().method() === "GET");
  await page.getByTestId("crosspage-confirm").click();
  await reload;
  await page.waitForTimeout(400);
  const afterRefreshDraft = await page.getByTestId("note-draft").inputValue();
  check(afterRefreshDraft === "R3 保存期间新输入 D2",
        "R3-04-B 后续回读不覆盖 D2（当前：" + afterRefreshDraft + "）");
  const formal = await api("/api/business/documents/001");
  check(formal.note === "R3 先保存 D1", "R3-04-B 正式数据为已保存的 D1（v" + formal.version + "）");

  // 场景请求快照核验：旧草稿携带真实基础版本，候选场景被明确拒绝
  const docNow = await api("/api/business/documents/001");
  const staleTurn = await page.request.post(`${origin}/api/sessions/${sessionId}/turns`, {
    data: { request_id: uid(), scene_id: "review_lab.suggest_note", prompt: "R3 旧草稿候选",
            delay_ms: 10,
            page: { page_id: "review_lab.document",
                    object: { type: "review_lab.document", id: "001", version: docNow.version },
                    draft: { note: "R3 保存期间新输入 D2" },
                    draft_base_version: String(Number(docNow.version) - 1) } },
  });
  check(staleTurn.status() === 422, "R3-04 旧草稿发起候选场景被服务端明确拒绝：" + staleTurn.status());
  const rejectedBody = await staleTurn.json();
  check((rejectedBody.detail || "").includes("草稿基于旧版本"),
        "R3-04 拒绝信息指出草稿基准：" + rejectedBody.detail);

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
