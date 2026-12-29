// 浏览器验证 步骤21（CF-WO-006 W01–W03）：由工作请求选择场景的真实页面闭环。
// 本机模型协议替身返回可控 clarify/select；从页面发起自然语言请求、补问后继续、
// 形成候选并确认回读；切页时原运行归属不变；显式选场景入口不回退；
// 模型 5xx 时错误可见。协议替身的固定响应不视为真实自然语言理解证据。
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
  // 登录
  await page.goto(origin + "/documents", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  // 定位模型协议替身（只读回显可信资源；本机验证入口）
  const resources = await apiGet("/api/test/model/resources");
  const modelBase = resources.default.base_url;
  check(modelBase.startsWith("http://127.0.0.1:"), "W01 模型端点为本机可信替身：" + modelBase);
  const scriptModel = async (items) => {
    const response = await page.request.post(modelBase + "/test/script", { data: items });
    check(response.ok(), "预置模型脚本");
  };
  const capturedRequests = async () => {
    const response = await page.request.get(modelBase + "/test/requests");
    return (await response.json()).requests;
  };
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  await page.getByTestId("note-draft").fill("浏览器路由草稿");

  // ---- 路由模式入口可见，显式入口保留 ----
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-route").check();
  check(await page.getByTestId("route-hint").isVisible(), "W02 路由模式提示可见（授权菜单/补问/人工确认说明）");
  check(!(await page.getByTestId("scene-select").isVisible().catch(() => false)),
    "W02 路由模式下不显式选场景");

  // ---- ① 歧义补问（可见，不产生候选）----
  await scriptModel([{ content: JSON.stringify({ kind: "clarify",
    question: "要查询解释、草稿试算还是形成修改候选？" }) }]);
  await page.locator('textarea[aria-label="工作请求"]').fill("帮我处理一下");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("需要补充信息"), undefined, "补问消息可见");
  check(true, "W02 歧义请求产生可见补问");
  const conv0 = await apiGet(`/api/sessions/${sessionId}`);
  const clarifyRun = conv0.runs.find((run) => run.prompt === "帮我处理一下");
  check(clarifyRun && clarifyRun.status === "succeeded" && !clarifyRun.action
    && clarifyRun.result?.value?.kind === "clarify",
    "W02 补问不产生候选（无正式写入，服务端权威）");

  // ---- ② 补问后同会话继续：选择试算场景 ----
  await scriptModel([{ content: JSON.stringify({ kind: "select",
    scene_id: "review_lab.nl_trial_note", params: {} }) }]);
  await page.locator('textarea[aria-label="工作请求"]').fill("那就试算草稿");
  await page.getByTestId("send-run").click();
  await wait(() => !!document.querySelector('[data-testid="note-trial-result"]'),
    undefined, "试算结果卡可见");
  const conv1 = await apiGet(`/api/sessions/${sessionId}`);
  const trialRun = conv1.runs.find((run) => run.prompt.includes("那就试算草稿"));
  check(trialRun && trialRun.scene_id === "review_lab.nl_trial_note" && trialRun.status === "succeeded",
    "W02 补问后继续完成试算场景（run 归属所选场景）："
    + JSON.stringify(trialRun && { scene_id: trialRun.scene_id, status: trialRun.status,
                                   error: trialRun.error, result: trialRun.result }));
  check(trialRun.result.display.includes("未保存"), "W02 试算结果如实标注草稿未保存");
  // 实际模型输入核对：第二次路由请求包含原问题与补问（同会话历史）
  const captured2 = await capturedRequests();
  const secondPayload = JSON.stringify(captured2[captured2.length - 1].payload.messages);
  check(secondPayload.includes("帮我处理一下") && secondPayload.includes("要查询解释"),
    "W03 后续请求的模型输入包含原问题与补问（同会话历史截点前）");

  // ---- ③ 候选场景：确认前零写入，确认后领域回读 ----
  await scriptModel([{ content: JSON.stringify({ kind: "select",
    scene_id: "review_lab.nl_propose_note", params: {} }) }]);
  const before = await apiGet("/api/business/documents/001");
  // 发送后立即切页再切回：原运行归属受理时页面/对象
  await page.locator('textarea[aria-label="工作请求"]').fill("按草稿形成修改候选");
  await page.getByTestId("send-run").click();
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="pending-card"]'))
    .some((card) => card.textContent.includes("浏览器路由草稿")), undefined, "候选出现");
  const ourCard = page.locator('[data-testid="pending-card"]',
    { hasText: "浏览器路由草稿" }).first();
  const cardText = await ourCard.innerText();
  check(cardText.includes("浏览器路由草稿"), "W02 候选展示草稿内容：" + cardText.slice(0, 60));
  const unchanged = await apiGet("/api/business/documents/001");
  check(unchanged.note === before.note && unchanged.version === before.version,
    "W02 确认前正式数据不变（零写入）");
  const conv2 = await apiGet(`/api/sessions/${sessionId}`);
  const proposeRun = conv2.runs.find((run) => run.prompt.includes("按草稿形成修改候选"));
  check(proposeRun.page_id === "review_lab.document"
    && proposeRun.snapshot.object.id === "001",
    "W02 切页后迟到结果仍归原页面/原对象");
  // 路由步骤与实际模型输入（菜单过滤）核对
  const routeStep = proposeRun.steps.find((step) => step.route === "foundation.route");
  check(routeStep && routeStep.decision.scene_id === "review_lab.nl_propose_note",
    "W02 路由步骤记录模型选择：" + JSON.stringify(
      (proposeRun.steps || []).map((s) => ({ route: s.route, decision: s.decision,
                                              tool: s.tool, agent: s.agent }))));
  const routeRequest = routeStep.request;
  check(routeRequest && !JSON.stringify(routeRequest).includes("failing_demo"),
    "W02 模型菜单不含显式排除的演示场景");
  await ourCard.locator('button.confirm').click();
  await wait(() => {
    const el = document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]');
    return el && el.textContent.includes("已确认保存");
  }, undefined, "确认完成");
  const saved = await apiGet("/api/business/documents/001");
  check(saved.note.includes("浏览器路由草稿") && saved.version !== before.version,
    "W02 确认后领域规则保存并可回读");
  await wait(() => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes("浏览器路由草稿"), undefined, "正式备注回读更新");
  const formal = await page.getByTestId("formal-note").innerText();
  check(formal.includes("浏览器路由草稿"), "W02 页面正式备注经领域服务回读更新");

  // ---- 显式选场景入口不回退 ----
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  check(await page.getByTestId("scene-select").isVisible(), "W04 显式选场景入口保留");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.nl_trial_note");
  await page.locator('textarea[aria-label="工作请求"]').fill("明确选择试算一次");
  const before2 = await capturedRequests();
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.querySelectorAll('[data-testid="note-trial-result"]').length >= 2, undefined, "显式场景结果可见");
  const after2 = await capturedRequests();
  check(after2.length === before2.length, "W04 显式选场景不经模型（无新增模型请求）");

  // ---- 模型 5xx：错误可见，不伪称成功 ----
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-route").check();
  await scriptModel([{ http_error: 500 }]);
  await page.locator('textarea[aria-label="工作请求"]').fill("再帮我处理一次");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("处理失败"), undefined, "模型失败可见");
  check(true, "W01 模型不可用时请求明确失败并可见");
  // 普通页面保存仍可用（模型不可用不影响）
  const current = await apiGet("/api/business/documents/001");
  if (await page.getByTestId("draft-stale-hint").isVisible().catch(() => false))
    await page.getByTestId("acknowledge-stale").click();
  await page.getByTestId("note-draft").fill("模型故障期普通保存");
  await page.getByTestId("direct-save").click();
  await wait(() => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes("模型故障期普通保存"), undefined, "普通保存回读");
  check(true, "W01 模型不可用时普通页面保存不受影响");
  // 还原页面数据，避免影响后续步骤的版本假设
  const latestDoc = await apiGet("/api/business/documents/001");
  await page.getByTestId("note-draft").fill("原始备注");
  await page.getByTestId("direct-save").click();
  await wait((version) => document.querySelector('[data-testid="formal-note"]')
    ?.textContent.includes(`v${version}`), String(Number(latestDoc.version) + 1),
    "还原正式备注");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
