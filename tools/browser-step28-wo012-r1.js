// 浏览器验证 步骤28（CF-WO-012 R1 整改，review-lab，tab 0）：
// ① F01/F03 失败反馈：替身 500 回显含超长带引号合成凭据值的错误体——Chat 失败
//    反馈按类别准确表达（模型服务暂时不可用/HTTP 500），合成标记不进入任何用户
//    可见界面文本、运行错误、会话消息；步骤 diagnostic 留痕含"已脱敏"且无标记；
//    恰好一次模型请求（不隐式重试）。
// ② 普通页面仍可用：失败后普通直存回读成功；随后一次正常助手回合成功可见。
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

  // ---- ① F01：500 回显长引号凭据值——失败反馈按类别表达，标记不进任何用户出口 ----
  const marker = "SYNTHETIC_CANARY_7G2X";
  const secret = (marker + " ").repeat(18);  // 闭合引号远超 200 字符截断边界
  const raw = 'password="' + secret + '"';
  await scriptModel([{ http_error: 500, body: { error: { message: raw } } }]);
  const before = (await capturedRequests()).length;
  await page.locator('textarea[aria-label="工作请求"]').fill("解释当前资料（R1失败反馈探针）");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("模型服务暂时不可用"), undefined, "失败反馈可见（类别文案）");
  const chatText = await page.locator('[data-testid="chat-history"]').textContent();
  check(chatText.includes("HTTP 500"), "R1-F01 失败反馈含准确类别（HTTP 500）");
  check(!chatText.includes(marker), "R1-F01 Chat 失败反馈不含合成凭据标记");
  const bodyText = await page.locator("body").textContent();
  check(!bodyText.includes(marker), "R1-F01 整页可见文本不含合成凭据标记");
  const run = await lastRunFor(sessionId, "解释当前资料（R1失败反馈探针）");
  check(run.status === "failed" && !run.action, "R1-F01 运行明确失败且无候选");
  check(!(run.error || "").includes(marker), "R1-F01 运行错误不含合成凭据标记");
  check((run.error || "").includes("未形成候选") && (run.error || "").includes("业务数据未修改"),
    "R1-F01 用户文案说明结果：无候选、业务数据未修改");
  const step = (run.steps || []).find((s) => s.assist === "foundation.assist");
  check(step && step.status === "failed" && (step.diagnostic || "").includes("已脱敏")
    && !(step.diagnostic || "").includes(marker),
    "R1-F01 步骤 diagnostic 先脱敏后截断（含已脱敏标记、无凭据片段）");
  const conv = await apiGet(`/api/sessions/${sessionId}`);
  const lastMsg = conv.messages[conv.messages.length - 1].content;
  check(lastMsg.includes("处理失败") && !lastMsg.includes(marker),
    "R1-F01 会话失败消息如实告知且不含凭据标记");
  check(JSON.stringify(conv).indexOf(marker) === -1, "R1-F01 会话读取整体不含凭据标记");
  check((await capturedRequests()).length - before === 1, "R1-F01 失败不隐式重试（恰好一次请求）");

  // ---- ② 普通页面仍可用：失败后普通直存 + 一次正常助手回合 ----
  await page.getByTestId("note-draft").fill("R1失败反馈后普通保存");
  await page.getByTestId("direct-save").click();
  await wait(() => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes("R1失败反馈后普通保存"), undefined, "普通保存回读");
  check(true, "R1 模型失败不影响普通页面保存");
  await scriptModel([{ content: "这是R1失败反馈检查后的正常回答。" }]);
  await page.locator('textarea[aria-label="工作请求"]').fill("正常回合检查（R1）");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("正常回答"), undefined, "正常助手回合可见");
  const run2 = await lastRunFor(sessionId, "正常回合检查（R1）");
  check(run2.status === "succeeded", "R1 失败后同会话的正常助手回合成功（页面与对话可继续使用）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
