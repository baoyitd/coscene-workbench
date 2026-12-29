// 浏览器验证 步骤24（CF-WO-011 W01/W02/W03）：工作助手自然多轮对话的真实页面闭环。
// 默认入口（无需选场景）：围绕当前对象查询/解释（真实工具调用进入回答）、
// 修改意图形成候选（确认前零写入、确认后回读）、同会话多轮历史、模型故障可见、
// 列表键盘选择；报价领域同样覆盖解释与受规则约束的候选。
// 本机模型协议替身的默认行为是确定性规则（非自然语言理解），协议证据以替身捕获为准。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const progress = [];
  const wait = async (fn, arg, label) => {
    progress.push(label);
    try {
      await page.waitForFunction(fn, arg, { timeout: 30000 });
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
  // 新建会话 + 清空替身脚本/捕获（可重入：不受既有会话与残留脚本影响）
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const resetResp = await page.request.post(modelBase + "/test/reset");
  check(resetResp.ok(), "替身重置");
  const sessionId = await page.getByTestId("chat-panel").getAttribute("data-session-id");
  const beforeModel = (await capturedRequests()).length;

  // ---- ① 默认入口：自然提问（无需选场景/模式）→ 真实工具调用后回答 ----
  const doc0 = await apiGet("/api/business/documents/001");
  await page.locator('textarea[aria-label="工作请求"]').fill("当前资料情况怎么样");
  await page.getByTestId("send-run").click();
  await wait((note) => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes(note), doc0.note, "助手回答可见");
  const answerText = await page.getByTestId("chat-history").innerText();
  check(answerText.includes("read_document"), "W02 回答含真实工具来源（非固定文案）");
  check((await capturedRequests()).length > beforeModel, "W02 助手请求真实到达模型端点");
  const conv1 = await apiGet(`/api/sessions/${sessionId}`);
  const answerRun = conv1.runs.filter((run) => run.prompt === "当前资料情况怎么样").pop();
  check(answerRun && answerRun.scene_id === "foundation.assist" && answerRun.status === "succeeded"
    && !answerRun.action, "W02 默认入口运行归属工作助手、无候选");
  const toolSteps = (answerRun.steps || []).filter((step) => step.tool);
  check(toolSteps.length === 2 && toolSteps.every((step) => step.status === "succeeded"),
    "W02 助手在声明的只读/计算步骤内真实调用工具");
  const firstModelPayload = (await capturedRequests())[beforeModel].payload;
  const toolNames = (firstModelPayload.tools || []).map((tool) => tool.function.name);
  check(toolNames.includes("select_scene") && !toolNames.includes("confirm_action")
    && !toolNames.includes("reject_action"), "W02 模型侧无确认/写入入口");
  check(JSON.stringify(firstModelPayload.messages).includes("001"),
    "W03 当前对象进入模型请求");

  // ---- ② 多轮追问：后续请求的模型输入包含此前问答 ----
  await scriptModel([{ content: "资料 001 的备注合规检查通过（按工具实际回包说明）。" }]);
  await page.locator('textarea[aria-label="工作请求"]').fill("那备注合规吗");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("合规检查通过"), undefined, "追问回答可见");
  const captured2 = await capturedRequests();
  const secondPayload = JSON.stringify(captured2[captured2.length - 1].payload.messages);
  check(secondPayload.includes("当前资料情况怎么样"), "W02 追问请求的模型输入含此前问答（同会话历史）");

  // ---- ③ 修改意图：默认入口形成候选 → 确认前零写入 → 确认后回读 ----
  await scriptModel([
    { tool_calls: [{ name: "select_scene", arguments: { scene_id: "review_lab.nl_propose_note", params: {} } }] },
    { content: "建议把备注改为「[审阅建议] 助手候选备注」，形成候选后仍需你确认。" }]);
  await page.getByTestId("note-draft").fill("助手候选备注");
  const before = await apiGet("/api/business/documents/001");
  await page.locator('textarea[aria-label="工作请求"]').fill("按草稿形成修改候选");
  await page.getByTestId("send-run").click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="pending-card"]'))
    .some((card) => card.textContent.includes("助手候选备注")), undefined, "候选出现");
  const unchanged = await apiGet("/api/business/documents/001");
  check(unchanged.note === before.note && unchanged.version === before.version,
    "W02 确认前正式数据不变（零写入）");
  const card = page.locator('[data-testid="pending-card"]', { hasText: "助手候选备注" }).first();
  const cardText = await card.innerText();
  check(!cardText.includes("公共动作"), "W01 候选卡不暴露技术标识");
  const conv3 = await apiGet(`/api/sessions/${sessionId}`);
  const selectRun = conv3.runs.filter((run) => run.prompt === "按草稿形成修改候选").pop();
  const assistStep = (selectRun.steps || []).find((step) => step.assist === "foundation.assist");
  check(assistStep && assistStep.decision.scene_id === "review_lab.nl_propose_note",
    "W02 select_scene 经服务端校验后执行所选场景");
  check((await card.innerText()).includes("确认保存"), "W02 候选须人工确认");
  await card.locator("button.confirm").click();
  await wait(() => document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]')
    ?.textContent.includes("已确认保存"), undefined, "确认完成");
  const saved = await apiGet("/api/business/documents/001");
  check(saved.note.includes("助手候选备注") && saved.version !== before.version,
    "W02 确认后领域规则保存并可回读");
  await wait(() => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes("助手候选备注"), undefined, "正式备注回读");

  // ---- ④ 模型故障：清楚告知且不假装成功；普通保存不受影响 ----
  await scriptModel([{ http_error: 500 }]);
  await page.locator('textarea[aria-label="工作请求"]').fill("再解释一次");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("处理失败"), undefined, "模型失败可见");
  check(true, "W03 模型故障清楚告知（不假装成功）");
  const currentDoc = await apiGet("/api/business/documents/001");
  // 确认后草稿基于旧版本：先显式核对最新数据（既有草稿保护语义不变）
  await page.getByTestId("acknowledge-stale").click();
  await page.getByTestId("note-draft").fill("模型故障期普通保存");
  await page.getByTestId("direct-save").click();
  await wait(() => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes("模型故障期普通保存"), undefined, "普通保存回读");
  check(true, "W03 模型故障期普通页面保存不受影响");
  await page.getByTestId("note-draft").fill("原始备注");
  await page.getByTestId("direct-save").click();
  await wait((version) => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes(`v${version}`), String(Number(currentDoc.version) + 2), "还原正式备注");

  // ---- ⑤ 列表键盘选择（W01：可选对象支持键盘操作）----
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await wait(() => document.querySelectorAll(".domain-table tr.selectable").length > 0,
    undefined, "列表行可见");
  const firstRow = page.locator(".domain-table tr.selectable").first();
  await firstRow.focus();
  await page.keyboard.press("Enter");
  await wait(() => document.querySelector('[data-testid="context-line"]')
    ?.textContent.includes("对象 001"), undefined, "键盘选择生效");
  check(true, "W01 列表行支持键盘 Enter 选择（不依赖鼠标点击）");
  await page.keyboard.press("ArrowDown");
  const focusedId = await page.evaluate(() => document.activeElement?.querySelector("td")?.textContent);
  check(focusedId === "002", "W01 方向键在行间移动焦点");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
