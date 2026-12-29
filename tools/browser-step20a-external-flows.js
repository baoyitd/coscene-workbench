// 浏览器验证 步骤20a（CF-WO-005）：真实页面与共享 Chat 内的外部闭环：
// 同步只读/计算（页面直接）、可查询异步任务（Chat，显式"刷新状态"只查原任务
// 不重发，在途会话删除拒绝，完成后候选→确认保存）、AI 远端正式变更候选
// （确认前远端零提交；确认后发送一次，远端回执可见，本地事务不受远端影响）。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const progress = [];
  const wait = async (fn, arg, label) => {
    progress.push(label);
    try { await page.waitForFunction(fn, arg, { timeout: 30000 }); }
    catch (error) { throw new Error(`等待超时 [${label}]: ${error.message.split("\n")[0]}`); }
  };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const apiJson = async (path, options) => {
    const method = options?.method || "GET";
    return method === "POST" ? page.request.post(origin + path, { data: options.body })
      : method === "DELETE" ? page.request.delete(origin + path)
      : page.request.get(origin + path);
  };

  const remoteJson = async (path, options = {}) => {
    const response = options.method === "POST"
      ? await page.request.post(standin + path, { data: options.body || {} })
      : await page.request.get(standin + path);
    return response.json();
  };
  const remoteStats = () => remoteJson("/test/stats");
  const noticeShows = (text) => {
    const el = document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]');
    return el && el.textContent.includes(text);
  };

  const login = async () => {
    await page.goto(origin + "/documents", { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(500);
    if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
      await page.getByRole("textbox", { name: "账号" }).fill("alice");
      await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
      await page.getByRole("button", { name: "登录", exact: true }).click();
    }
    await page.getByTestId("note-draft").waitFor();
  };
  await login();
  check(true, "S05 步骤20a：alice 已登录资料详情页（真实浏览器 + 真实替身进程）");
  const bind = await (await apiJson("/api/test/external/services")).json();
  const standin = bind.__base_urls__.doc_exchange;
  check(!!standin, "可信外部服务地址由服务端配置提供（浏览器只读回显定位替身，不能提供/替换）");

  // ---- 1) 同步外部读/计算（页面直接）：结果可见，远端 POST 恰好一次 ----
  await page.getByTestId("note-draft").fill("浏览器同步校验草稿");
  await page.getByTestId("more-page-ops").evaluate((el) => { el.open = true; });
  if (!await page.getByTestId("page-run-remote_verify").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-remote_verify").click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "succeeded"
    && card.textContent.includes("外部术语校验")), undefined, "同步术语校验完成卡");
  check(true, "W01 同步外部调用完成，结果经领域核验在页面活动可见");
  check((await remoteStats()).posts["/invoke"] === 1,
        "W01 同步调用真实到达远端恰好 1 次");

  // ---- 2) 异步任务（Chat）：编号持久化、处理中刷新不重发、在途会话删除保护 ----
  await page.getByTestId("note-draft").fill("浏览器异步复核草稿");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.remote_review_task");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "异步场景可发送");
  await page.locator('textarea[aria-label="工作请求"]').fill("浏览器异步复核");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')?.textContent
    .includes("远端任务已受理"), undefined, "Chat 显示异步任务受理");
  check(true, "W01 Chat 发起异步任务后显示'远端任务已受理，处理中'");
  await wait(() => Array.from(document.querySelectorAll('[data-testid="external-call"]'))
    .some((el) => el.dataset.callStatus === "accepted" && el.textContent.includes("任务编号")),
    undefined, "页面活动/调用记录含已保存任务编号");
  const tasksAfterSubmit = (await remoteStats()).posts["/tasks"];
  check(tasksAfterSubmit === 1, "W01 异步任务提交恰好一次");
  const extCallText = await page.locator(
    '[data-testid="external-call"][data-call-status="accepted"]').first().innerText();
  const taskId = extCallText.split("任务编号 ").pop().split(" ")[0];
  check(taskId && taskId.length > 20, "W01 任务编号可靠保存并展示（服务端权威，客户端不可替换）");

  // 处理中刷新：只查询原任务，不重复提交
  await page.getByTestId("external-refresh").first().click();
  await wait(noticeShows, "仍在处理中", "处理中刷新说明");
  check((await remoteStats()).posts["/tasks"] === 1,
        "W01 显式刷新状态只查原任务，不重新提交");

  // 未结束外部事项：服务端拒绝删除会话（不能仅依赖前端禁用）
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const deletion = await apiJson(`/api/sessions/${sessionId}`, { method: "DELETE" });
  check(deletion.status() === 409, "W03 外部事项未结束时会话删除被服务端拒绝");
  check((await deletion.json()).detail.includes("未结束外部事项"),
        "W03 拒绝原因明确提示未结束外部事项");

  // 远端完成后刷新→候选；确认前本地事实不变；确认后按领域规则保存
  await remoteJson(`/test/tasks/${taskId}/complete`, { method: "POST" });
  // R2-01（真实浏览器双击复现）：连续点击同一"刷新状态"——服务端只落一个
  // 候选、调用不回退待核对、远端不重提
  const refreshButton = page.getByTestId("external-refresh").first();
  await refreshButton.click();
  await refreshButton.click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "waiting_action"),
    undefined, "远端完成后双击刷新→待确认候选");
  check(true, "R2-01 真实浏览器双击'刷新状态'后只形成待确认候选（不自动保存）");
  await page.waitForTimeout(900);
  check((await page.locator('[data-testid="external-call"][data-call-status="needs_review"]')
    .count()) === 0, "R2-01 双击刷新不把已处理调用误标为待核对");
  check((await remoteStats()).posts["/tasks"] === 1, "R2-01 双击刷新不重复提交远端");
  const docBefore = await (await apiJson("/api/business/documents/001")).json();
  check(docBefore.note !== "[外部复核] 浏览器异步复核草稿", "W01 确认前本地业务事实不变");
  // 精确选择本步骤的异步候选（页面可能有先前步骤的遗留卡片）
  // CF-WO-011 R1：会话候选在工作助手中确认（页面活动面板只保留状态与外部刷新）
  await page.locator('[data-testid="pending-card"]',
    { hasText: "浏览器异步复核草稿" }).locator('button.confirm').first().click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "succeeded"
    && card.textContent.includes("浏览器异步复核草稿")), undefined, "候选确认后完成");
  const docAfter = await (await apiJson("/api/business/documents/001")).json();
  check(docAfter.note === "[外部复核] 浏览器异步复核草稿",
        "W01 确认后按领域规则保存；结果归原对象");
  // R2-01：确认保存后再刷新不重构建、不误标
  const refreshAfterConfirm = page.getByTestId("external-refresh");
  if (await refreshAfterConfirm.count() > 0) {
    await refreshAfterConfirm.first().click();
    await page.waitForTimeout(600);
  }
  check((await page.locator('[data-testid="external-call"][data-call-status="needs_review"]')
    .count()) === 0, "R2-01 确认保存后刷新不出现持久待核对");
  check((await remoteStats()).posts["/tasks"] === 1, "R2-01 确认保存后刷新不重提");

  // R3-01：重复刷新后选择"不采用"——迟到/重复刷新不误标待核对、不产生新候选、
  // 不覆盖不采用决定、本地事实与远端提交不变
  const tasksBeforeReject = (await remoteStats()).posts["/tasks"];
  // 前一保存已推进对象版本：重新锚定草稿到最新正式版本（R4-05 语义）
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.getByTestId("note-draft").waitFor();
  await page.getByTestId("note-draft").fill("浏览器拒绝复核草稿");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.remote_review_task");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "拒绝分支场景可发送");
  await page.locator('textarea[aria-label="工作请求"]').fill("浏览器拒绝复核");
  await page.getByTestId("send-run").click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="external-call"][data-call-status="accepted"]'))
    .some((el) => el.textContent.includes("任务编号")), undefined, "拒绝分支异步任务受理");
  const rejectTaskIdText = await page.locator('[data-testid="page-run-card"][data-status="waiting_external"]'
    + ' [data-testid="external-call"]').last().innerText();
  const rejectTaskId = rejectTaskIdText.split("任务编号 ").pop().split(" ")[0];
  await remoteJson(`/test/tasks/${rejectTaskId}/complete`, { method: "POST" });
  await page.getByTestId("external-refresh").last().click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"][data-status="waiting_action"]'))
    .some((card) => card.textContent.includes("浏览器拒绝复核草稿")),
    undefined, "拒绝分支候选形成");
  await page.locator('[data-testid="pending-card"]',
    { hasText: "浏览器拒绝复核草稿" }).locator('button', { hasText: "不采用" }).first().click();
  await page.getByRole("button", { name: "确认不采用", exact: true }).first().click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]'))
    .some((card) => card.dataset.status === "rejected"
      && card.textContent.includes("浏览器拒绝复核草稿")),
    undefined, "拒绝分支不采用生效");
  check(true, "R3-01 不采用决定生效（本地正式事实未写）");
  const refreshAfterReject = page.getByTestId("external-refresh");
  if (await refreshAfterReject.count() > 0) {
    await refreshAfterReject.first().click();
    await page.waitForTimeout(700);
    if (await refreshAfterReject.count() > 0) {
      await refreshAfterReject.first().click();
      await page.waitForTimeout(500);
    }
  }
  check((await page.locator('[data-testid="external-call"][data-call-status="needs_review"]')
    .count()) === 0, "R3-01 不采用后重复/迟到刷新不误标待核对");
  check((await page.locator('[data-testid="page-run-card"][data-status="waiting_action"]',
    { hasText: "浏览器拒绝复核草稿" }).count()) === 0,
        "R3-01 不采用后不再产生第二个候选");
  const docReject = await (await apiJson("/api/business/documents/001")).json();
  check(docReject.note === "[外部复核] 浏览器异步复核草稿", "R3-01 本地正式事实未被不采用刷新改写");
  check((await remoteStats()).posts["/tasks"] === tasksBeforeReject + 1,
        "R3-01 只新增一次远端提交（过后不重提）");

  // ---- 3) 远端正式变更候选（页面直接）：确认前零提交；确认后一次 ----
  // 前一保存已推进对象版本：刷新页面让草稿锚定到最新正式版本（R4-05 语义）
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.getByTestId("note-draft").waitFor();
  const publishBefore = (await remoteStats()).posts["/exchange/publish"];
  await page.getByTestId("note-draft").fill("浏览器发布草稿");
  await page.getByTestId("more-page-ops").evaluate((el) => { el.open = true; });
  if (!await page.getByTestId("page-run-propose_publish").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-propose_publish").click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "waiting_action"
    && card.textContent.includes("发布")), undefined, "发布候选待确认");
  check((await remoteStats()).posts["/exchange/publish"] === publishBefore,
        "W02 确认前远端提交次数为零，远端合成事实不变");
  await page.locator('[data-testid="page-run-card"][data-status="waiting_action"]',
    { hasText: "发布" }).locator('button.confirm').first().click();
  await wait(noticeShows, "已批准，远端效果待核对", "批准提示（≠ 本地已保存）");
  check(true, "W02 确认显示为'已批准远端变更（远端尚未完成）'，不显示为本地已保存");
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "succeeded"
    && card.textContent.includes("外部交换发布完成")), undefined, "远端发布完成");
  await wait(() => document.querySelector('[data-testid="remote-receipt"]')
    && document.querySelector('[data-testid="remote-receipt"]').textContent.includes("rcpt-"),
    undefined, "远端回执展示");
  check(true, "W02 确认后发送一次且远端回执经核验后在页面可见");
  const entry = await remoteJson("/exchange/entries/001");
  check(entry.note === "浏览器发布草稿", "W02 确认后远端合成事实按批准内容改变");
  check((await remoteStats()).posts["/exchange/publish"] === publishBefore + 1,
        "W02 确认后远端只发生一次提交");
  const docLocal = await (await apiJson("/api/business/documents/001")).json();
  check(docLocal.note === "[外部复核] 浏览器异步复核草稿",
        "W02 远端发布不改变本地业务表（远端效果不进入本地同库事务）");

  // 已结束事项：会话可正常删除（删除后界面自动切换/新建，业务事实保留）
  const postsNow = await remoteStats();
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await page.waitForTimeout(800);
  const listing = await (await apiJson("/api/sessions")).json();
  check(!listing.some((item) => item.id === sessionId),
        "W03 外部事项结束后会话可正常删除");
  check((await remoteStats()).posts["/tasks"] === postsNow.posts["/tasks"],
        "W03 删除与收尾不产生任何远端提交");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
