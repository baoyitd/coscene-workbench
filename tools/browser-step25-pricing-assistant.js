// 浏览器验证 步骤25（CF-WO-011 W03，pricing-lab，tab 1）：报价领域工作助手。
// 默认入口解释当前报价/毛利（真实报价数据与工具回包进入回答）；修改意图在
// 领域规则下形成折扣候选（确认前零写入、确认后回读、领域护栏生效）。
// 本机模型协议替身的默认行为是确定性规则（非自然语言理解）。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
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
  // 报价实例同样只连接本机模型替身
  const resources = await apiGet("/api/test/model/resources");
  check(resources.default.base_url.startsWith("http://127.0.0.1:"),
    "W03 报价实例模型端点为本机可信替身：" + resources.default.base_url);
  // 新建会话 + 清空替身脚本/捕获（可重入）
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  await page.request.post(resources.default.base_url + "/test/reset");

  // ---- ① 默认入口：毛利解释（真实报价数据经工具进入回答）----
  await page.locator('textarea[aria-label="工作请求"]').fill("当前报价毛利怎么样");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("12000"), undefined, { timeout: 30000 });
  const text = await page.getByTestId("chat-history").innerText();
  check(text.includes("check_margin"), "W03 报价解释含毛利试算工具来源");
  const sessionId = await page.getByTestId("chat-panel").getAttribute("data-session-id");
  const conv = await apiGet(`/api/sessions/${sessionId}`);
  const explainRun = conv.runs.filter((run) => run.prompt === "当前报价毛利怎么样").pop();
  check(explainRun && explainRun.scene_id === "foundation.assist"
    && explainRun.status === "succeeded", "W03 报价默认入口归属工作助手");
  const toolSteps = (explainRun.steps || []).filter((step) => step.tool);
  check(toolSteps.some((step) => step.tool === "pricing_lab.read_quote")
    && toolSteps.some((step) => step.tool === "pricing_lab.check_margin"),
    "W03 助手真实调用报价读取与毛利试算步骤");
  // 草稿折扣真实进入试算参数（页面草稿 20%）
  await page.getByTestId("discount-draft").fill("20");
  await page.locator('textarea[aria-label="工作请求"]').fill("按当前草稿试算毛利");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="chat-history"]');
    return el && el.textContent.includes('"discount": 20');
  }, undefined, { timeout: 30000 });
  check(true, "W03 草稿折扣真实进入毛利试算参数（非固定文案）");

  // ---- ② 修改意图：领域规则下的折扣候选 ----
  const resourcesResp = await page.request.post(resources.default.base_url + "/test/script", { data: [
    { tool_calls: [{ name: "select_scene", arguments: { scene_id: "pricing_lab.nl_propose_discount", params: {} } }] },
    { content: "建议把折扣调整为 20%（毛利试算通过），形成候选后仍需你确认。" },
  ] });
  check(resourcesResp.ok(), "预置模型脚本");
  const before = await apiGet("/api/business/quotes/Q101");
  await page.locator('textarea[aria-label="工作请求"]').fill("按草稿形成修改候选");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() => Array.from(document.querySelectorAll('[data-testid="pending-card"]'))
    .some((card) => card.textContent.includes("20%")), undefined, { timeout: 30000 });
  const unchanged = await apiGet("/api/business/quotes/Q101");
  check(unchanged.discount === before.discount && unchanged.version === before.version,
    "W03 确认前正式报价不变（零写入）");
  const card = page.locator('[data-testid="pending-card"]', { hasText: "20%" }).first();
  await card.locator("button.confirm").click();
  await page.waitForFunction(() => document.querySelector('[data-testid="formal-quote"]')
    ?.textContent.includes("折扣 20%"), undefined, { timeout: 30000 });
  const saved = await apiGet("/api/business/quotes/Q101");
  check(saved.discount === 20 && saved.version !== before.version,
    "W03 确认后领域规则保存并回读");
  // 选择即终止后，旧脚本中的备用收尾响应不再消费；清空以免污染后续步骤。
  await page.request.post(resources.default.base_url + "/test/reset");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
