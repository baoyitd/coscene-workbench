// 浏览器验证 步骤27b（CF-WO-012 W02，pricing-lab，tab 1）：领域事实表达。
// 报价对象事实与工具输出携带已保存业务状态语义（status_label/status_note，
// 真实进入模型输入与运行留痕）；领域业务说明（draft=草稿的准确含义）随系统
// 消息下发；整页导航到看板页后同一会话继续，跨页历史（带[来源:]）可用。
// 本机模型协议替身的默认行为是确定性规则（非自然语言理解）。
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
  await page.goto(origin + "/quotes", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("bob");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Bob-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByTestId("discount-draft").waitFor();
  const resources = await apiGet("/api/test/model/resources");
  const modelBase = resources.default.base_url;
  const capturedRequests = async () => {
    const response = await page.request.get(modelBase + "/test/requests");
    return (await response.json()).requests;
  };
  // 新建会话 + 清空替身脚本/捕获（可重入；默认确定性规则驱动，无需脚本）
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  await page.request.post(modelBase + "/test/reset");
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();

  // ---- ① 报价页默认问答：对象事实与工具输出携带已保存业务状态语义 ----
  const before = (await capturedRequests()).length;
  await page.locator('textarea[aria-label="工作请求"]').fill("当前报价毛利怎么样");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("12000"), undefined, "报价解释可见");
  const conv = await apiGet(`/api/sessions/${sessionId}`);
  const quoteRun = conv.runs.filter((run) => run.prompt === "当前报价毛利怎么样").pop();
  check(quoteRun && quoteRun.status === "succeeded", "W02 报价默认问答成功");
  const readStep = (quoteRun.steps || []).find((step) => step.tool === "pricing_lab.read_quote");
  const label = (readStep && readStep.output && readStep.output.status_label) || "";
  check(label.includes("已保存的业务状态") && label.includes("尚未保存的编辑内容"),
    "W02 工具输出携带已保存业务状态语义（status_label）");
  const firstPayload = (await capturedRequests())[before].payload;
  const messagesText = JSON.stringify(firstPayload.messages);
  check(messagesText.includes("status_label") && messagesText.includes("已保存的业务状态"),
    "W02 状态语义随对象事实真实进入模型输入");
  const system = firstPayload.messages[0].content;
  check(system.includes("draft=草稿") && system.includes("已保存的业务状态"),
    "W02 领域业务说明解释状态含义（随系统消息下发）");
  check(system.includes("不得声称无法访问") && system.includes("不同页面"),
    "W02 系统说明声明同会话跨页历史可用");

  // ---- ② 看板页汇总：by_status 附状态语义说明（status_note）----
  await page.goto(origin + "/board", { waitUntil: "domcontentloaded" });
  await page.getByTestId("chat-panel").waitFor();
  const sid = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  check(sid === sessionId, "W02 跨页导航后同一会话继续（会话持久）");
  const before2 = (await capturedRequests()).length;
  await page.locator('textarea[aria-label="工作请求"]').fill("汇总报价状态");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("summarize_quotes"), undefined, "汇总回答可见");
  const conv2 = await apiGet(`/api/sessions/${sessionId}`);
  const boardRun = conv2.runs.filter((run) => run.prompt === "汇总报价状态").pop();
  check(boardRun && boardRun.status === "succeeded", "W02 看板页汇总成功");
  const sumStep = (boardRun.steps || []).find((step) => step.tool === "pricing_lab.summarize_quotes");
  const note = (sumStep && sumStep.output && sumStep.output.status_note) || "";
  check(note.includes("已保存的业务状态") && note.includes("draft=草稿"),
    "W02 汇总结果附状态语义说明（status_note）");

  // ---- ③ 跨页历史：看板页请求的模型输入包含报价页问答（带[来源:]标注）----
  const payload2 = (await capturedRequests())[before2].payload;
  const messages2 = JSON.stringify(payload2.messages);
  check(messages2.includes("[来源:"), "W02 跨页历史带[来源:]标注进入模型输入");
  check(messages2.includes("当前报价毛利怎么样"), "W02 报价页历史不因切页被排除");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
