// 浏览器验证 步骤30（CF-WO-013 W01，pricing-lab）：报价汇总的业务事实依据。
// ① 页面显式场景"看板汇总"：display 措辞与字段语义一致（低于成本=risk、
//    毛利过薄=low_margin，不再笼统说"毛利风险"）；value 含可核验毛利事实
//    （毛利 100 分样本入选 low_margin、恰 200 分边界不入选、低于成本样本入
//    risk）；status_note/margin_note 语义（reviewed 仅是已审阅标记）。
// ② 助手路径：上述事实与语义真实进入模型输入（本机协议替身捕获），
//    _sources 不透传模型；宿主步骤留痕照旧记录工具输出。
// 合成样本 Q103/Q104 由主脚本预先插入本轮隔离夹具库（非体验数据库）。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const progress = [];
  const wait = async (fn, arg, label, timeout = 30000) => {
    progress.push(label);
    try {
      await page.waitForFunction(fn, arg, { timeout });
    } catch (error) {
      throw new Error(`等待超时 [${label}]（进度：${progress.join(" > ")}）: ${error.message.split("\n")[0]}`);
    }
  };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const apiGet = async (path) => {
    const response = await page.request.get(origin + path);
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };
  await page.goto(origin + "/board", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByTestId("chat-panel").waitFor();
  const modelBase = (await apiGet("/api/test/model/resources")).default.base_url;
  check(modelBase.startsWith("http://127.0.0.1:"), "模型端点为本机可信替身：" + modelBase);
  const capturedRequests = async () => {
    const response = await page.request.get(modelBase + "/test/requests");
    return (await response.json()).requests;
  };
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const lastRunFor = async (prompt) => {
    const conv = await apiGet(`/api/sessions/${sessionId}`);
    return conv.runs.filter((run) => run.prompt === prompt).pop();
  };
  await page.request.post(modelBase + "/test/reset");

  // ---- ① 页面显式场景"看板汇总"：display 与 value 的事实语义 ----
  check((await page.locator("table.domain-table tbody tr").count()) === 4,
    "看板表格含种子与合成样本共 4 条报价");
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("send-run").waitFor({ state: "visible" });
  await page.locator('textarea[aria-label="工作请求"]').fill("汇总当前报价");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("看板汇总"), undefined, "看板汇总结果可见");
  const chatText = await page.locator('[data-testid="chat-history"]').textContent();
  check(/低于成本：\s*Q104/.test(chatText), "W01 卡片用与 risk 语义一致的措辞（低于成本：Q104）");
  check(chatText.includes("毛利过薄") && chatText.includes("Q103"),
    "W01 display 单列毛利过薄事实（Q103，毛利 100 分、未低于成本）");
  check(!chatText.includes("毛利风险"), "W01 不再用与字段含义不符的\"毛利风险\"措辞");
  const run1 = await lastRunFor("汇总当前报价");
  check(run1 && run1.status === "succeeded", "W01 看板汇总运行成功");
  const detail1 = await apiGet(`/api/runs/${run1.id}`);
  const value = detail1.result.value;
  check(JSON.stringify(value.risk) === JSON.stringify(["Q104"]),
    "W01 risk 保留既有含义：仅低于成本的 Q104");
  check(JSON.stringify(value.low_margin) === JSON.stringify(["Q103", "Q104"]),
    "W01 low_margin 按既有阈值（<200 分）：Q103（100 分）入选，恰 200 分的 Q102 不入选");
  check(value.margins.Q101 === 1800 && value.margins.Q102 === 200
    && value.margins.Q103 === 100 && value.margins.Q104 === -600,
    "W01 margins 提供各报价可核验毛利（分）");
  check(value.margin_note.includes("低于成本") && value.margin_note.includes("200")
    && value.margin_note.includes("审批"),
    "W01 margin_note 随结果澄清两个事实的区分且声明非审批结论");
  check(value.status_note.includes("不得说成审批通过"),
    "W01 status_note 澄清 reviewed 仅是已审阅标记（领域没有审批通过状态）");
  check(detail1.action === null || detail1.action === undefined, "W01 只读汇总无候选");

  // ---- ② 助手路径：事实与语义真实进入模型输入；_sources 不透传 ----
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-assist").check();
  await page.locator('textarea[aria-label="工作请求"]').fill("看看各渠道报价的情况");
  await page.getByTestId("send-run").click();
  // 上一个汇总卡的口径说明也可能含 low_margin；必须等待本次助手消息，
  // 不能把此前消息里的字段名误当成本次请求已完成。
  await wait(() => Array.from(document.querySelectorAll('[data-testid="chat-history"] .message.assistant'))
    .some((message) => message.querySelector('[data-testid="msg-reply-to"]')
      ?.textContent.includes("看看各渠道报价的情况")), undefined, "本次助手回答可见");
  const run2 = await lastRunFor("看看各渠道报价的情况");
  check(run2 && run2.status === "succeeded", "W01 助手回合成功（替身按默认行为调用汇总工具）");
  const captured = await capturedRequests();
  check(captured.length >= 2, "W01 替身捕获到模型请求（协议证据）");
  const messages = captured[captured.length - 1].payload.messages;
  const system = messages[0].content;
  check(system.includes("不得把 reviewed 说成审批通过") && system.includes("low_margin"),
    "W01 领域专业说明（reviewed 语义 + 毛利事实区分）进入模型系统说明");
  const toolContents = messages.filter((m) => m.role === "tool").map((m) => m.content || "");
  const summary = toolContents.find((c) => c.includes("low_margin"));
  check(!!summary, "W01 汇总工具结果真实进入模型输入");
  const payload = JSON.parse(summary);
  check(JSON.stringify(payload.risk) === JSON.stringify(["Q104"])
    && JSON.stringify(payload.low_margin) === JSON.stringify(["Q103", "Q104"])
    && payload.margins.Q103 === 100,
    "W01 模型看到的毛利事实与业务数据一致（可核验）");
  check(payload.status_note.includes("不得说成审批通过"),
    "W01 模型看到的状态语义澄清 reviewed 不是审批通过");
  check(!summary.includes("_sources"), "W01 _sources 不透传模型（宿主来源记录边界不变）");
  const detail2 = await apiGet(`/api/runs/${run2.id}`);
  const sources = (detail2.snapshot && detail2.snapshot.tool_sources) || [];
  check(sources.some((s) => s.type === "pricing_lab.quote" && s.id === "Q103"),
    "W01 宿主步骤照旧记录实际来源（Q103 纳入撤权判定边界）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
