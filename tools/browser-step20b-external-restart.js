// 浏览器验证 步骤20b（CF-WO-005）：真实进程重启后外部事项在真实浏览器中找回：
// 切页/刷新不改变原任务归属；刷新只按已保存编号查询原任务；完成后候选仍归原对象；
// 确认后保存。本步骤由 browser-evidence.sh 预置一个已受理但处理中的异步任务
// （在原 review-lab 进程），随后真实 SIGKILL+重启夹具 review-lab 子进程。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const wait = async (fn, arg, label) => {
    try { await page.waitForFunction(fn, arg, { timeout: 30000 }); }
    catch (error) {
      const state = await page.evaluate(async () => JSON.stringify({
        url: location.href,
        cards: Array.from(document.querySelectorAll('[data-testid="page-run-card"]'))
          .map((card) => ({ status: card.dataset.status, text: card.innerText.slice(0, 60) })),
        noteDraft: !!document.querySelector('[data-testid="note-draft"]'),
      })).catch((e) => `dump-failed: ${e.message}`);
      throw new Error(`等待超时 [${label}]: ${error.message.split("\n")[0]}; 现场: ${state}`);
    }
  };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const apiJson = async (path, options) => {
    const method = options?.method || "GET";
    return method === "POST" ? page.request.post(origin + path, { data: options.body })
      : page.request.get(origin + path);
  };

  const remoteJson = async (path, options = {}) => {
    const response = options.method === "POST"
      ? await page.request.post(standin + path, { data: options.body || {} })
      : await page.request.get(standin + path);
    return response.json();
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
  check(true, "S05 步骤20b：真实进程重启后重新登录并进入原页面");
  const bind = await (await apiJson("/api/test/external/services")).json();
  const standin = bind.__base_urls__.doc_exchange;

  // 预置的异步任务（重启前另一条真实进程受理；编号已保存）在原页面/对象找回
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "waiting_external"
    && card.querySelector('[data-testid="external-call"][data-call-status="accepted"]')),
    undefined, "重启后待处理外部事项找回");
  check(true, "W03 真实进程重启后，在途异步外部任务按原页面/对象找回（不丢归属）");
  const openCardText = await page.locator(
    '[data-testid="page-run-card"][data-status="waiting_external"] '
    + '[data-testid="external-call"]').first().innerText();
  const taskId = openCardText.split("任务编号 ").pop().split(" ")[0];
  const countBefore = (await remoteJson("/test/stats")).posts["/tasks"];
  check(taskId && taskId.length > 20 && countBefore >= 1, "W03 编号在新进程保留；远端未重复提交");

  // 刷新（仍处理中）→ 只查原任务；完成后刷新→候选；确认→保存归原对象
  await page.getByTestId("external-refresh").first().click();
  await page.waitForTimeout(600);
  check((await remoteJson("/test/stats")).posts["/tasks"] === countBefore,
        "W03 重启后刷新只查原任务，不重新提交");
  await remoteJson(`/test/tasks/${taskId}/complete`, { method: "POST" });
  await page.getByTestId("external-refresh").first().click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "waiting_action"
    && card.textContent.includes("浏览器重启复核草稿")), undefined, "重启后外部结果映射为候选");
  check(true, "W03 重启后完成后刷新形成待确认候选，仍归属原对象");
  // CF-WO-011 R1：当前会话的候选在 Chat 确认；其他会话的候选在页面活动确认。
  // 等待异步轮询收敛，并只点击可见的唯一入口，不假定候选来自其他会话。
  const pageConfirm = page.locator('[data-testid="page-run-card"][data-status="waiting_action"]',
    { hasText: "浏览器重启复核草稿" }).locator('button.confirm');
  const chatConfirm = page.locator('[data-testid="pending-card"][data-status="pending"]',
    { hasText: "浏览器重启复核草稿" }).locator('button.confirm');
  await wait(() => {
    const cards = [...document.querySelectorAll('[data-testid="page-run-card"][data-status="waiting_action"], [data-testid="pending-card"][data-status="pending"]')]
      .filter((card) => card.textContent.includes('浏览器重启复核草稿'));
    return cards.some((card) => card.querySelector('button.confirm'));
  }, undefined, "外部候选确认入口就绪");
  const pageButtons = await pageConfirm.count(), chatButtons = await chatConfirm.count();
  check(pageButtons + chatButtons === 1, "W03 候选仅有一个确认入口");
  if (pageButtons) await pageConfirm.click();
  else await chatConfirm.click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "succeeded"
    && card.textContent.includes("浏览器重启复核草稿")), undefined, "重启后候选确认保存");
  const doc = await (await apiJson("/api/business/documents/001")).json();
  check(doc.note === "[外部复核] 浏览器重启复核草稿", "W03 重启后确认保存成功，归原对象");
  check((await remoteJson("/test/stats")).posts["/tasks"] === countBefore,
        "W03 全过程中远端提交次数没有增加（不重复提交）");

  // 切页再切回：找回不变（状态在服务端权威，不依赖浏览器内存）
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.waitForTimeout(400);
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"]')).some((card) => card.dataset.status === "succeeded"
    && card.textContent.includes("浏览器重启复核草稿")), undefined, "切页找回外部闭环结果");
  check(true, "W03 切页/刷新不改变外部事项归属（服务端权威找回）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
