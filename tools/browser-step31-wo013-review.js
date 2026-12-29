// 浏览器验证 步骤31（CF-WO-013 W02，review-lab）：旧草稿被拒绝时对话说明
// 原因与下一步（012-F05 现场形态）。
// ① 既有确认路径把正式版本 v1→v2（草稿仍锚定 v1，页面标记"基于旧版本"）；
// ② 未点"已核对最新数据"就再次经助手形成候选——受理校验拒绝：Chat 失败反馈
//    说明原因（草稿基于旧版本）、下一步（核对最新数据后再提交）与结果（未形成
//    候选、正式业务数据未修改）；运行级错误为宿主固定安全文案（无动态版本号，
//    error_safe 名副其实）；版本号定位保留在步骤 error 与审计（后端定向测试
//    test_cf_wo_013.py 覆盖）；失败即停（恰好一次模型请求）、无候选、无写入；
// ③ 按提示点击"已核对最新数据"重新锚定后，同一请求可正常形成待确认候选
//    （下一步指引真实有效；拒绝该候选，业务数据保持未修改）。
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
  const modelBase = (await apiGet("/api/test/model/resources")).default.base_url;
  check(modelBase.startsWith("http://127.0.0.1:"), "模型端点为本机可信替身：" + modelBase);
  const scriptModel = async (items) => {
    const response = await page.request.post(modelBase + "/test/script", { data: items });
    check(response.ok(), "预置模型脚本");
  };
  const capturedRequests = async () => {
    const response = await page.request.get(modelBase + "/test/requests");
    return (await response.json()).requests;
  };
  const selectPropose = () => scriptModel([
    { tool_calls: [{ name: "select_scene",
                     arguments: { scene_id: "review_lab.nl_propose_note", params: {} } }] }]);
  // 新建会话（可重入）
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  await page.request.post(modelBase + "/test/reset");
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const lastRunFor = async (prompt) => {
    const conv = await apiGet(`/api/sessions/${sessionId}`);
    return conv.runs.filter((run) => run.prompt === prompt).pop();
  };
  const sendChat = async (text) => {
    await page.locator('textarea[aria-label="工作请求"]').fill(text);
    await page.getByTestId("send-run").click();
  };

  // ---- ① 版本推进（既有确认路径）：草稿备注先锚定 v1，确认后正式版本 v2 ----
  await page.getByTestId("note-draft").fill("步骤31旧草稿备注");
  await selectPropose();
  await sendChat("按草稿形成修改候选（版本推进）");
  await wait(() => Array.from(document.querySelectorAll('[data-testid="pending-card"]')).length > 0,
    undefined, "版本推进候选出现");
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await wait(() => document.querySelector('[data-testid="formal-note"]')?.textContent.includes("v2"),
    undefined, "确认后正式版本 v2 回读");
  const docAfter = await apiGet("/api/business/documents/001");
  check(docAfter.version === "2", "① 正式数据已推进到 v2（既有确认语义不变）");

  // ---- ② 旧草稿未核对就提交候选：拒绝，Chat 说明原因与下一步 ----
  await wait(() => !!document.querySelector('[data-testid="draft-stale-hint"]'),
    undefined, "页面标记草稿基于旧版本");
  check((await page.getByTestId("draft-stale-hint").textContent()).includes("草稿基于 v1"),
    "② 页面 stale 提示可见（草稿保留真实旧基准 v1，当前正式版本 v2）");
  await selectPropose();
  const before = (await capturedRequests()).length;
  await sendChat("按草稿形成修改候选（旧草稿）");
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("草稿基于旧版本"), undefined, "Chat 失败反馈说明原因");
  const chatText = await page.locator('[data-testid="chat-history"]').textContent();
  check(chatText.includes("核对最新数据"), "W02 Chat 反馈说明下一步（核对最新数据后再提交）");
  check(chatText.includes("未形成候选") && chatText.includes("正式业务数据未修改"),
    "W02 Chat 反馈说明结果（未形成候选、正式数据未修改）");
  check(!chatText.includes("（v1）") && !chatText.includes("（v2）"),
    "W02 用户可见反馈不含动态版本号（宿主固定安全文案）");
  const run = await lastRunFor("按草稿形成修改候选（旧草稿）");
  check(run && run.status === "failed" && !run.action, "W02 运行明确失败且无候选");
  const detail = await apiGet(`/api/runs/${run.id}`);
  check((detail.error || "").includes("草稿基于旧版本")
    && (detail.error || "").includes("核对最新数据")
    && !(detail.error || "").includes("v1"),
    "W02 运行级错误为原因＋下一步固定文案（无动态版本号）");
  check(detail.snapshot && detail.snapshot.error_safe === true,
    "W02 固定安全标记名副其实（error_safe=true，撤权时定位仍可用）");
  const step = (detail.steps || []).find((s) => s.assist === "foundation.assist")
    || (detail.steps || []).find((s) => s.status === "failed");
  check(step && (step.error || "").includes("草稿基于旧版本（v1）"),
    "W02 版本号定位保留在步骤 error（维护者通道，正常读取可见）");
  check((await capturedRequests()).length - before === 1,
    "W02 失败即停（恰好一次模型请求，不隐式重试）");
  const cards = await page.locator('[data-testid="pending-card"][data-status="pending"]').count();
  check(cards === 0, "W02 拒绝后没有待确认候选");
  const docUnchanged = await apiGet("/api/business/documents/001");
  check(docUnchanged.version === docAfter.version && docUnchanged.note === docAfter.note,
    "W02 正式业务数据未修改");

  // ---- ③ 按下一步指引核对后：同一请求可正常形成候选（指引真实有效） ----
  await page.getByTestId("acknowledge-stale").click();
  await wait(() => !document.querySelector('[data-testid="draft-stale-hint"]'),
    undefined, "已核对后 stale 提示消失");
  await selectPropose();
  await sendChat("按草稿形成修改候选（已核对）");
  await wait(() => Array.from(document.querySelectorAll('[data-testid="pending-card"]'))
    .some((card) => card.getAttribute("data-status") === "pending"
      && !card.textContent.includes("版本推进")), undefined, "已核对后候选正常形成");
  const run3 = await lastRunFor("按草稿形成修改候选（已核对）");
  check(run3 && run3.status === "waiting_action", "③ 核对最新数据后候选照常形成（待确认）");
  await page.locator('[data-testid="pending-card"][data-status="pending"] button:has-text("不采用")').first().click();
  await page.getByRole("button", { name: "确认不采用", exact: true }).first().click();
  await page.waitForTimeout(400);
  const docFinal = await apiGet("/api/business/documents/001");
  check(docFinal.version === docAfter.version && docFinal.note === docAfter.note,
    "③ 拒绝候选后业务数据保持未修改（人工确认语义不变）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
