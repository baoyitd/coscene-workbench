// 浏览器验证 步骤14（CF-WO-003 W02）：跨页历史来源与简化预算截断提示。
// 覆盖：用户与助手消息逐条可辨认来源（页面、对象类型/ID、所属运行经 API 可定位）；
// 较早跨页历史不因切页被一律丢弃（实际传入场景的历史含跨页消息，经运行快照核验）；
// 超过简化预算时界面明确提示（消息数/字符数，明确标注非模型 token）；未超限不误提示。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const progress = [];
  // 带定位标签的等待：超时时错误信息包含检查点名称与已走过的进度
  const wait = async (fn, arg, label) => {
    progress.push(label);
    try {
      await page.waitForFunction(fn, arg, { timeout: 30000 });
    } catch (error) {
      const state = await page.evaluate(async () => {
        const sessions = await fetch("/api/sessions").then((r) => r.json()).catch(() => null);
        return JSON.stringify({
          url: location.href,
          session: document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id"),
          select: document.querySelector('[data-testid="session-select"]')?.selectedOptions[0]?.textContent,
          notice: document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]')?.textContent,
          pending: document.querySelectorAll('[data-testid="pending-card"]').length,
          confirmOpen: !!document.querySelector('[data-testid="delete-confirm"]'),
          sessions,
        });
      }).catch(() => "state-dump-failed");
      throw new Error(`等待超时 [${label}]（进度：${progress.join(" > ")}）: ${error.message.split("\n")[0]}; 现场: ${state}`);
    }
  };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const apiJson = async (path) => {
    const response = await page.request.get(origin + path);
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };
  const assistantCount = async () => page
    .locator('[data-testid="chat-history"] .message.assistant').count();
  const sendPrompt = async (text) => {
    const before = await assistantCount();
    await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
      undefined, "send-run 可用");
    await page.locator('textarea[aria-label="工作请求"]').fill(text);
    await page.getByTestId("send-run").click();
    await wait((n) =>
      document.querySelectorAll('[data-testid="chat-history"] .message.assistant').length > n,
      before, "助手回复 " + text);
  };

  // 登录（步骤13 结束后已登录；URL 已由 bash 侧 goto /list）
  await page.goto(page.url(), { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  // CF-WO-011：默认入口为工作助手；本步骤沿用显式选场景（高级选项内切换）
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();

  // ---- 跨页来源：列表页（001）与 分析页（报告 001）各发起请求 ----
  await page.locator(".domain-table tr.selectable").first().click();
  await sendPrompt("来源核对·列表");
  await page.getByRole("button", { name: "审阅分析", exact: true }).click();
  await page.getByTestId("score-draft").waitFor();
  await sendPrompt("来源核对·分析");
  await wait(() => document.querySelector('[data-testid="pending-card"] button.confirm'),
    undefined, "分析页待确认候选出现");
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await wait(() => {
    const el = document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]');
    return el && el.textContent.includes("已确认保存");
  }, undefined, "候选确认完成");
  check(true, "W02 跨页两次请求完成（候选已确认）");

  // ---- 消息来源逐条可辨认（用户与助手消息都有来源行）----
  const originTexts = await page.getByTestId("msg-origin").allInnerTexts();
  const messageCount = await page.locator('[data-testid="chat-history"] .message').count();
  check(originTexts.length === messageCount,
    `W02 每条消息都有来源行（${originTexts.length}/${messageCount}，用户与助手消息都可辨认）`);
  // CF-WO-011：来源行面向业务人员显示页面与对象编号（不再默认暴露对象类型标识）；
  // 对象类型仍由消息数据保留，经 API 核验
  check(originTexts.some((t) => t.includes("资料列表") && t.includes("001")),
    "W02 列表页消息来源：页面 + 对象编号");
  check(originTexts.some((t) => t.includes("审阅分析") && t.includes("001")),
    "W02 分析页消息来源：页面 + 对象编号");
  {
    const sid = await page.getByTestId("chat-panel").getAttribute("data-session-id");
    const conv = await apiJson(`/api/sessions/${sid}`);
    check(conv.messages.every((m) => !m.object_id || m.object_type),
      "W02 消息数据仍保留对象类型归属（API 权威）");
  }
  const userOrigin = await page.locator('[data-testid="chat-history"] .message.user [data-testid="msg-origin"]').first().innerText();
  check(userOrigin.includes("资料列表"), "W02 用户消息同样标注来源：" + userOrigin);

  // ---- 较早跨页历史不因切页被一律丢弃（经运行快照核验实际选入内容）----
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.locator(".domain-table tr.selectable").first().click();
  await sendPrompt("跨页选入核对");
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  let session = await apiJson(`/api/sessions/${sessionId}`);
  let crossRun = session.runs.find((run) => run.prompt === "跨页选入核对");
  check(!!crossRun, "W02 跨页核对运行已受理");
  const msgById = Object.fromEntries(session.messages.map((m) => [m.id, m]));
  const crossPages = new Set(crossRun.snapshot.history_ids.map((id) => msgById[id].page_id));
  check(crossPages.has("review_lab.list") && crossPages.has("review_lab.analysis"),
    "W02 实际传入场景的历史同时含列表页与分析页消息（切页不丢弃有权历史）");
  const runIds = new Set(session.runs.map((run) => run.id));
  const located = crossRun.snapshot.history_ids.every((id) => {
    const m = msgById[id];
    return m.page_id && m.run_id && runIds.has(m.run_id);
  });
  check(located, "W02 选入历史每条可定位页面/对象/所属运行");
  check(crossRun.snapshot.history_meta.truncated === false,
    "W02 未超预算时不误报截断（服务端 history_meta）");
  check((await page.getByTestId("history-truncated").count()) === 0,
    "W02 未超预算时界面无误提示");

  // ---- 超过简化预算：界面明确截断提示 ----
  for (let index = 0; index < 10; index += 1) {
    await sendPrompt(`历史填充 ${index}`);
  }
  await sendPrompt("超预算探针");
  session = await apiJson(`/api/sessions/${sessionId}`);
  const probe = session.runs.find((run) => run.prompt === "超预算探针");
  const meta = probe.snapshot.history_meta;
  check(meta.truncated === true, "W02 超预算运行记录明确截断（服务端 history_meta）");
  check(meta.selected_messages === 20, "W02 选入条数等于消息数预算（20）");
  const beforeProbe = session.messages.filter((m) => m.run_id !== probe.id).length;
  check(meta.omitted_allowed === beforeProbe - 20,
    `W02 截断计数与账本一致（${meta.omitted_allowed} == ${beforeProbe - 20}）`);
  check(meta.budget.max_messages === 20 && meta.budget.max_chars === 8000,
    "W02 预算说明随运行下发（消息数/字符数双上限）");
  check(meta.budget.note.includes("token"), "W02 预算说明明确标注非模型 token 语义");
  // 界面提示：探针用户消息下出现明确截断说明（最后一条截断提示属于探针请求）
  await wait(() =>
    document.querySelectorAll('[data-testid="history-truncated"]').length >= 1,
    undefined, "截断提示出现");
  const hint = await page.getByTestId("history-truncated").last().innerText();
  check(hint.includes("简化预算") && hint.includes("已截断更早的有权消息"),
    "W02 界面明确提示历史被简化预算截断：" + hint);
  check(hint.includes("非模型 token"), "W02 界面明确标注简化预算非模型 token");
  check(hint.includes("选入最近 20 条"), "W02 界面提示实际选入条数：" + hint);
  // 较早消息仍在会话展示中（截断只影响本次请求输入，不删历史展示）
  const historyText = await page.getByTestId("chat-history").innerText();
  check(historyText.includes("来源核对·列表") && historyText.includes("跨页选入核对"),
    "W02 会话展示保留全部历史（截断只影响场景输入）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
