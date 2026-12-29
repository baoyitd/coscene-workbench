// 浏览器验证 步骤17a（CF-WO-004 W01–W03）：标准 Agent 页面闭环（本地确定性替身）。
// 真实框架调用已声明工具 → 候选待确认 → 人确认 → 领域回读与继续结果可见。
// bash 层随后真实重启 review-lab 进程，步骤17b 验证恢复语义。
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
  const noticeShows = (text) => {
    const el = document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]');
    return el && el.textContent.includes(text);
  };

  // 登录
  await page.goto(origin + "/list", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();

  // ---- 标准 Agent 页面闭环（本地替身，真实框架） ----
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await page.getByTestId("note-draft").fill("S04 浏览器闭环草稿");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.review_note_agent");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "Agent 场景：send-run 可用");
  await page.locator('textarea[aria-label="工作请求"]').fill("请让 Agent 帮我形成备注建议");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="pending-card"] button.confirm'),
    undefined, "Agent 候选出现");
  const cardText = await page.locator('[data-testid="pending-card"]').first().innerText();
  check(cardText.includes("Agent 审阅建议") && cardText.includes("S04 浏览器闭环草稿"),
    "W01 Agent 候选可见（真实工具调用形成）：" + cardText.slice(0, 80));
  check(cardText.includes("合成资料 A") && cardText.includes("字符"),
    "W01 候选展示含真实工具返回（读取资料标题与合规长度）");
  // 未确认：正式数据不变
  const before = (await page.getByTestId("formal-note").innerText());
  check(!before.includes("S04 浏览器闭环草稿"), "W02 未确认前正式数据不变");
  // 确认：业务保存 + 继续完成（可区分待确认/已保存/继续完成）
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await wait(noticeShows, "已确认保存", "确认完成");
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("后续已完成"), undefined, "继续结果在会话中可见");
  check(true, "W02/W03 确认后会话显示后续完成（业务已保存 + 继续完成可区分）");
  const formal = (await page.getByTestId("formal-note").innerText());
  check(formal.includes("S04 浏览器闭环草稿") && !formal.includes("原始备注"),
    "W03 确认后正式数据经领域服务回读：" + formal.slice(0, 60));
  const historyText = await page.getByTestId("chat-history").innerText();
  check(historyText.includes("已确认保存") && historyText.includes("后续步骤已登记"),
    "W02 会话记录确认与继续登记");
  check(historyText.includes("复查完成") && historyText.includes("已保存的业务数据未变化"),
    "W02 继续结果如实展示且不影响已保存数据");
  // 运行状态可区分：运行记录显示已完成且结果含继续标记
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const conv = await apiGet(`/api/sessions/${sessionId}`);
  const agentRun = conv.runs.find((run) => run.prompt.includes("Agent 帮我"));
  check(agentRun.status === "succeeded" && agentRun.result.continuation === true,
    "W02 运行状态：已完成且带继续结果（continuation=true）");
  check(agentRun.steps.some((step) => step.agent === "review_lab.reviewer")
        && agentRun.steps.some((step) => String(step.agent_model || "").includes("cf-synthetic")),
    "W01 步骤记录含角色与本地替身标注（非真实模型）");

  // ---- 两角色场景（分析页） ----
  await page.getByRole("button", { name: "审阅分析", exact: true }).click();
  await page.getByTestId("score-draft").waitFor();
  const reportNow = await apiGet("/api/business/reports/001");
  const expectedScore = (() => {
    let suggested = Math.round(0.5 * reportNow.score + 0.5 * 88);
    if (Math.abs(suggested - reportNow.score) > 40) {
      suggested = reportNow.score + (suggested > reportNow.score ? 40 : -40);
    }
    return suggested;
  })();
  await page.getByTestId("score-draft").fill("88");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_score_agents");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "两角色场景：send-run 可用");
  await page.locator('textarea[aria-label="工作请求"]').fill("请用两角色计算建议分");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="pending-card"] button.confirm'),
    undefined, "两角色候选出现");
  const card2 = await page.locator('[data-testid="pending-card"]').first().innerText();
  check(card2.includes("两角色") && card2.includes("→"),
    "W01 两角色场景候选可见（顺序调用审阅与计算角色）：" + card2.slice(0, 80));
  const run2conv = await apiGet(`/api/sessions/${sessionId}`);
  const run2 = run2conv.runs.find((run) => run.prompt.includes("两角色计算"));
  const agentRecords = run2.steps.filter((step) => step.agent);
  check(agentRecords.length === 2 && agentRecords[0].agent === "review_lab.reviewer"
        && agentRecords[1].agent === "review_lab.scorer",
    "W01 领域代码顺序调用两个角色（顺序可追踪）");
  check(run2.action.payload.score === expectedScore,
    `W01 候选分来自真实工具计算（${reportNow.score} → ${expectedScore}，与领域规则一致）`);
  // 不采用：不写业务、不继续
  await page.locator('[data-testid="pending-card"] button:has-text("不采用")').first().click();
  await page.getByRole("button", { name: "确认不采用", exact: true }).first().click();
  await page.waitForTimeout(600);
  const rejected = (await apiGet(`/api/runs/${run2.id}`));
  check(rejected.status === "rejected" && rejected.result === null,
    "W02 不采用：运行拒绝且不继续（无业务写入）");
  const report = await apiGet("/api/business/reports/001");
  check(report.score === reportNow.score, "W02 拒绝后正式数据未变化");

  // ---- 为步骤17b准备：已确认尚未开始的继续（经 API 用屏障构造） ----
  const docNow = await apiGet("/api/business/documents/001");
  const held = await page.request.post(origin + `/api/sessions/${sessionId}/turns`, {
    data: {
      request_id: "s04-held-continuation", scene_id: "review_lab.review_note_agent",
      prompt: "为重启恢复准备的候选",
      page: { page_id: "review_lab.document",
              object: { type: "review_lab.document", id: "001", version: docNow.version },
              draft: { note: "重启恢复草稿" }, draft_base_version: docNow.version },
      delay_ms: 10, hold_result: false,
    },
  });
  check(held.ok(), "17b 准备：候选已受理");
  const heldRun = (await held.json()).id;
  let heldView = null;
  for (let index = 0; index < 100; index += 1) {
    heldView = await apiGet(`/api/runs/${heldRun}`);
    if (heldView.status === "waiting_action") break;
    await page.waitForTimeout(100);
  }
  check(heldView.status === "waiting_action", "17b 准备：候选待确认");
  // bash 层将把该运行的继续输入注入 test_hold 并确认，随后真实重启进程（按 request_id 查库定位）
  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
