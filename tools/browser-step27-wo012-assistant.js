// 浏览器验证 步骤27（CF-WO-012 W01/W03，review-lab，tab 0）：
// 候选生成不再等待额外模型回复（合成探针形态：为第二次请求预置的失败不被
// 消费）、同轮不一致多选择明确失败、超时失败的用户可理解文案与 diagnostic
// 留痕（不把工具调用上限说成失败原因）、失败期普通页面保存不受影响、
// 跨页历史（带[来源:]标注）真实进入模型输入。
// 本机模型协议替身的默认行为是确定性规则（非自然语言理解），协议证据以替身捕获为准。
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
  await page.goto(origin + "/documents", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByTestId("note-draft").waitFor();
  const resources = await apiGet("/api/test/model/resources");
  const modelBase = resources.default.base_url;
  check(modelBase.startsWith("http://127.0.0.1:"), "模型端点为本机可信替身：" + modelBase);
  const scriptModel = async (items) => {
    const response = await page.request.post(modelBase + "/test/script", { data: items });
    check(response.ok(), "预置模型脚本");
  };
  const capturedRequests = async () => {
    const response = await page.request.get(modelBase + "/test/requests");
    return (await response.json()).requests;
  };
  const lastRunFor = async (sessionId, prompt) => {
    const conv = await apiGet(`/api/sessions/${sessionId}`);
    return conv.runs.filter((run) => run.prompt === prompt).pop();
  };
  // 新建会话 + 清空替身脚本/捕获（可重入）
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  await page.request.post(modelBase + "/test/reset");
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();

  // ---- ① W01：选择记录后恰好一次模型请求；同消息文字保留为前导说明（不并入候选）----
  const preamble = "这是步骤27的同消息说明文字，不应并入候选。";
  await scriptModel([
    { tool_calls: [{ name: "select_scene", arguments: { scene_id: "review_lab.nl_propose_note", params: {} } }],
      content: preamble }]);
  await page.getByTestId("note-draft").fill("步骤27候选备注");
  const before1 = (await capturedRequests()).length;
  const docBefore = await apiGet("/api/business/documents/001");
  await page.locator('textarea[aria-label="工作请求"]').fill("按草稿形成修改候选");
  await page.getByTestId("send-run").click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="pending-card"]'))
    .some((card) => card.textContent.includes("步骤27候选备注")), undefined, "候选出现");
  check((await capturedRequests()).length - before1 === 1,
    "W01 选择记录后不再等待额外模型回复（恰好一次模型请求）");
  const run1 = await lastRunFor(sessionId, "按草稿形成修改候选");
  check(run1.status === "waiting_action", "W01 候选照常形成（待确认）");
  const step1 = (run1.steps || []).find((step) => step.assist === "foundation.assist");
  check(step1 && step1.decision.early_terminated === true && step1.decision.selections_recorded === 1,
    "W01 运行留痕记录图早终止与选择次数");
  check((step1.decision.preamble_preview || "").startsWith("这是步骤27的同消息说明"),
    "W01 同一条消息中的文字保留为前导说明（运行证据）");
  const card1 = page.locator('[data-testid="pending-card"]', { hasText: "步骤27候选备注" }).first();
  check(!(await card1.innerText()).includes("同消息说明文字"), "W01/F02 前导说明不并入候选消息");
  const unchanged1 = await apiGet("/api/business/documents/001");
  check(unchanged1.note === docBefore.note && unchanged1.version === docBefore.version,
    "W01 确认前零写入（早终止不放松确认语义）");
  await card1.locator("button.confirm").click();
  await wait(() => document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]')
    ?.textContent.includes("已确认保存"), undefined, "确认完成");
  await wait(() => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes("步骤27候选备注"), undefined, "正式备注回读");
  check(true, "W01 确认后领域规则保存并回读（候选闭环不变）");

  // ---- ② W01（合成探针形态）：为"第二次请求"预置的 500 不被消费，候选照常形成 ----
  await page.waitForTimeout(400);  // 等待确认后草稿基准提示稳定
  const staleBtn = page.getByTestId("acknowledge-stale");
  if (await staleBtn.isVisible().catch(() => false)) await staleBtn.click();  // 确认后草稿基准过期：显式核对（如出现）
  await page.getByTestId("note-draft").fill("步骤27探针备注");
  await scriptModel([
    { tool_calls: [{ name: "select_scene", arguments: { scene_id: "review_lab.nl_propose_note", params: {} } }] },
    { http_error: 500 }]);  // 旧行为：第二次请求命中它 → 整运行失败无候选
  const before2 = (await capturedRequests()).length;
  await page.locator('textarea[aria-label="工作请求"]').fill("再形成一个候选（探针）");
  await page.getByTestId("send-run").click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="pending-card"]'))
    .some((card) => card.textContent.includes("步骤27探针备注")), undefined, "探针候选出现");
  check((await capturedRequests()).length - before2 === 1,
    "W01 预置给第二次请求的失败未被消费（旧缺陷路径已消除）");
  const run2 = await lastRunFor(sessionId, "再形成一个候选（探针）");
  check(run2.status === "waiting_action" && run2.action, "W01 探针形态下候选照常形成");
  const reject = await page.request.post(origin + `/api/actions/${run2.action.id}/decision`,
    { data: { decision: "reject" } });
  check(reject.ok(), "W01 探针候选按既有规则不采用");
  const afterReject = await apiGet("/api/business/documents/001");
  check(afterReject.note.includes("步骤27候选备注"), "W01 不采用后正式数据保持①的结果");

  // ---- ③ W01（行为变化点）：同轮不一致多选择明确失败，任何选择都不执行 ----
  await scriptModel([{ tool_calls: [
    { name: "select_scene", arguments: { scene_id: "review_lab.nl_propose_note", params: {} } },
    { name: "select_scene", arguments: { scene_id: "review_lab.nl_propose_note", params: { note: "另一个目标" } } },
  ] }]);
  const before3 = (await capturedRequests()).length;
  await page.locator('textarea[aria-label="工作请求"]').fill("形成候选（不一致探针）");
  await page.getByTestId("send-run").click();
  // 等待失败文案特有词"均未执行"（不能等"不一致"：用户消息本身含该词，会立即命中造成竞态）
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("均未执行"), undefined, "不一致失败可见");
  const run3 = await lastRunFor(sessionId, "形成候选（不一致探针）");
  check(run3.status === "failed" && !run3.action, "W01 不一致多选择明确失败、无候选");
  check((run3.error || "").includes("均未执行") && (run3.error || "").includes("业务数据未修改"),
    "W01 失败文案说明均未执行与业务数据未修改");
  check((await capturedRequests()).length - before3 === 1, "W01 不一致选择也只发出一次模型请求");
  const unchanged3 = await apiGet("/api/business/documents/001");
  check(unchanged3.note.includes("步骤27候选备注"), "W01 不一致失败零写入");

  // ---- ④ W03：超时失败的用户可理解文案 + diagnostic 留痕；普通保存不受影响 ----
  await scriptModel([{ timeout_ms: 15000 }]);  // 实例单次请求超时 8s：替身延迟注入
  const before4 = (await capturedRequests()).length;
  await page.locator('textarea[aria-label="工作请求"]').fill("解释一下当前资料（超时探针）");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("响应超时"), undefined, "超时失败可见", 40000);
  const run4 = await lastRunFor(sessionId, "解释一下当前资料（超时探针）");
  check(run4.status === "failed" && (run4.error || "").includes("超时"), "W03 运行错误按超时类别表达");
  check((run4.error || "").includes("未形成候选") && (run4.error || "").includes("业务数据未修改"),
    "W03 用户可见文案说明结果：无候选、业务数据未修改");
  check(!(run4.error || "").includes("工具调用上限"), "W03 不再把工具调用上限说成失败原因");
  check(!(run4.error || "").includes("APITimeoutError") && !(run4.error || "").includes("Request timed out"),
    "W03 用户可见文案不回显内部原始异常");
  const conv4 = await apiGet(`/api/sessions/${sessionId}`);
  const lastMsg4 = conv4.messages[conv4.messages.length - 1].content;
  check(lastMsg4.includes("处理失败") && lastMsg4.includes("超时")
    && !lastMsg4.includes("工具调用上限"), "W03 会话消息如实告知超时失败与结果");
  const step4 = (run4.steps || []).find((step) => step.assist === "foundation.assist");
  check(step4 && step4.status === "failed" && (step4.diagnostic || "").includes("Timeout"),
    "W03 原始异常摘要（脱敏）进入步骤 diagnostic 留痕");
  check((await capturedRequests()).length - before4 === 1, "W03 超时失败不隐式重试（恰好一次请求）");
  await page.getByTestId("note-draft").fill("超时后普通保存");
  await page.getByTestId("direct-save").click();
  await wait(() => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes("超时后普通保存"), undefined, "普通保存回读");
  check(true, "W03 模型超时不影响普通页面保存");

  // ---- ⑤ W02：整页导航到列表页后同一会话继续，跨页历史（带[来源:]）进入模型输入 ----
  await page.goto(origin + "/list", { waitUntil: "domcontentloaded" });
  await page.getByTestId("chat-panel").waitFor();
  const sid = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  check(sid === sessionId, "W02 跨页导航后同一会话继续（会话持久）");
  // 列表页未选对象时页面快照为空、发送不可用（既有产品行为，同 step14）：先选中首行
  await page.locator(".domain-table tr.selectable").first().click();
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "列表页选中对象后发送可用");
  await scriptModel([{ content: "这是列表页的跟进回答（步骤27跨页历史）。" }]);
  const before5 = (await capturedRequests()).length;
  await page.locator('textarea[aria-label="工作请求"]').fill("列表页跟进：刚才在资料页做了什么");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("列表页的跟进回答"), undefined, "列表页回答可见");
  const payload5 = (await capturedRequests())[before5].payload;
  const messages5 = JSON.stringify(payload5.messages);
  check(messages5.includes("[来源:"), "W02 跨页历史带[来源:]标注进入模型输入");
  check(messages5.includes("按草稿形成修改候选"), "W02 资料页的历史问答不因切页被排除");
  const system5 = payload5.messages[0].content;
  check(system5.includes("不得声称无法访问") && system5.includes("不同页面"),
    "W02 系统说明声明同会话跨页历史可用");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
