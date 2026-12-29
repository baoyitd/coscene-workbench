// 浏览器验证 步骤29（CF-WO-012 R2 整改，review-lab，tab 0）：
// ① F04 用户可见变化：模型把合成标记放进未注册工具名——Chat 失败反馈按宿主
//    固定文案准确表达（模型请求了未允许的工具/已在任何工具执行前停止），动态
//    工具名不再进入 Chat 失败反馈、运行错误与会话失败消息；步骤 diagnostic 保留
//    动态名（正常读取定位不丢失，撤权时由 API 读取遮蔽统一处理——由后端定向
//    测试 test_remediation_wo012_r2.py 覆盖）；恰好一次模型请求（不隐式重试）、
//    无候选。
// ② 普通页面仍可用：失败后普通直存回读成功 + 一次正常助手回合成功。
// 本机模型协议替身（确定性规则），协议证据以替身捕获为准；非真实模型验收。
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

  // ---- ① F04：合成标记进未注册工具名——失败反馈为固定文案，动态名不进用户可见错误 ----
  const marker = "SYNTHETIC_R2_BROWSER_6TM";
  await scriptModel([{ tool_calls: [{ name: marker, arguments: {} }] }]);
  const before = (await capturedRequests()).length;
  await page.locator('textarea[aria-label="工作请求"]').fill("解释当前资料（R2未允许工具探针）");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("未允许的工具"), undefined, "失败反馈可见（固定文案）");
  const chatText = await page.locator('[data-testid="chat-history"]').textContent();
  check(chatText.includes("已在任何工具执行前停止"), "R2-F04 失败反馈保留失败即停定位");
  check(!chatText.includes(marker), "R2-F04 Chat 失败反馈不含动态工具名标记");
  const run = await lastRunFor(sessionId, "解释当前资料（R2未允许工具探针）");
  check(run.status === "failed" && !run.action, "R2-F04 运行明确失败且无候选");
  check((run.error || "").includes("未允许的工具") && !(run.error || "").includes(marker),
    "R2-F04 运行错误为宿主固定文案（不含动态工具名）");
  const step = (run.steps || []).find((s) => s.assist === "foundation.assist");
  check(step && step.status === "failed" && (step.diagnostic || "").includes(marker),
    "R2-F04 动态名脱敏后进步骤 diagnostic（正常读取定位保留）");
  const conv = await apiGet(`/api/sessions/${sessionId}`);
  const lastMsg = conv.messages[conv.messages.length - 1].content;
  check(lastMsg.includes("处理失败") && !lastMsg.includes(marker),
    "R2-F04 会话失败消息如实告知且不含动态工具名");
  check((await capturedRequests()).length - before === 1, "R2-F04 失败不隐式重试（恰好一次请求）");

  // ---- ② 普通页面仍可用：失败后普通直存 + 一次正常助手回合 ----
  await page.getByTestId("note-draft").fill("R2失败反馈后普通保存");
  await page.getByTestId("direct-save").click();
  await wait(() => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes("R2失败反馈后普通保存"), undefined, "普通保存回读");
  check(true, "R2 模型失败不影响普通页面保存");
  await scriptModel([{ content: "这是R2失败反馈检查后的正常回答。" }]);
  await page.locator('textarea[aria-label="工作请求"]').fill("正常回合检查（R2）");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("正常回答"), undefined, "正常助手回合可见");
  const run2 = await lastRunFor(sessionId, "正常回合检查（R2）");
  check(run2.status === "succeeded", "R2 失败后同会话的正常助手回合成功（页面与对话可继续使用）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
