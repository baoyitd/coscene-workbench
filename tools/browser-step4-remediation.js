// 整改验证 步骤4（F06/F07）：分析页草稿保留与核对提示、发送到服务端的快照核验、
// 跨页迟到候选的对象来源与找回入口、当前页草稿不被迟到回读覆盖。
// 在 review-lab 实例页面执行（alice 已登录）。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const api = async (path, options) => {
    const response = await page.request[options?.method === "POST" ? "post" : "get"](origin + path, options?.body ? { data: options.body } : {});
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };
  const uid = () => "r1-" + Math.random().toString(16).slice(2) + Date.now().toString(16);
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const postTurn = (body) => api(`/api/sessions/${sessionId}/turns`, { method: "POST", body });
  const waitRun = async (runId, states = ["waiting_action", "succeeded", "failed", "stale"]) => {
    for (let i = 0; i < 200; i++) {
      const run = await api(`/api/runs/${runId}`);
      if (states.includes(run.status)) return run;
      await page.waitForTimeout(60);
    }
    throw new Error(`run ${runId} 未达到 ${states}`);
  };

  // ---- F06-4：未编辑的输入在确认回读后同步到正式值（不再静默当作旧草稿）
  const doc = await api("/api/business/documents/001");
  const created = await postTurn({
    request_id: uid(), scene_id: "review_lab.suggest_note",
    prompt: "F06-4 同步验证", delay_ms: 10,
    page: { page_id: "review_lab.document",
            object: { type: "review_lab.document", id: "001", version: doc.version },
            draft: { note: "F06四同步建议" }, draft_base_version: doc.version },
  });
  const pending = await waitRun(created.id);
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.locator('[data-testid="pending-card"] button.confirm').first().waitFor();
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="formal-note"]')?.textContent.includes("F06四同步建议"));
  const syncedNote = await page.getByTestId("note-draft").inputValue();
  check(syncedNote === "[审阅建议] F06四同步建议",
        "F06-4 未编辑的输入在确认回读后同步到正式值（当前：" + syncedNote + "）");
  const formalNow = await api("/api/business/documents/001");
  check(formalNow.version !== doc.version, "F06-4 确认后正式版本已推进：" + formalNow.version);

  // ---- F06-1 + 快照核验：分析页草稿 85 生成候选，改 95 后确认，95 保留且提示核对
  await page.getByRole("button", { name: "审阅分析", exact: true }).click();
  await page.getByTestId("report-002").click();
  await page.getByTestId("score-draft").fill("85");
  let sentBody = null;
  page.on("request", (request) => {
    if (request.url().includes("/turns") && request.method() === "POST") {
      try { sentBody = request.postDataJSON(); } catch { /* ignore */ }
    }
  });
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_score");
  await page.locator('textarea[aria-label="工作请求"]').fill("F06-1 分析页草稿");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="pending-card"] button.confirm'));
  check(sentBody && sentBody.page.object.id === "002" && sentBody.page.draft.score === 85,
        "F06 发送到服务端的快照携带当前对象与草稿：" + JSON.stringify(sentBody && sentBody.page));
  await page.getByTestId("score-draft").fill("95");
  await page.locator('[data-testid="pending-card"] button.confirm').click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="report-002"]')?.textContent.includes("v2"));
  const keptDraft = await page.getByTestId("score-draft").inputValue();
  check(keptDraft === "95", "F06-1 确认回读保留用户后输入的草稿（当前：" + keptDraft + "）");
  const staleHint = await page.getByTestId("draft-stale-hint").innerText().catch(() => "");
  check(staleHint.includes("请核对") && staleHint.includes("v1"),
        "F06-1 草稿基于旧版本有明确核对提示：" + staleHint);

  // ---- F07：跨页迟到候选——来源可辨认、有找回入口、当前页草稿不被覆盖
  const report2 = await api("/api/business/reports/002");
  const held = await postTurn({
    request_id: uid(), scene_id: "review_lab.suggest_score",
    prompt: "F07 跨页迟到候选", delay_ms: 10, hold_result: true,
    page: { page_id: "review_lab.analysis",
            object: { type: "review_lab.report", id: "002", version: report2.version },
            draft: { score: 60 }, draft_base_version: report2.version },
  });
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await page.getByTestId("note-draft").fill("跨页期间我在详情页的草稿");
  await page.request.post(`${origin}/api/test/runs/${held.id}/release`);
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="crosspage-card"]'));
  const originLine = await page.getByTestId("msg-origin").last().innerText();
  check(originLine.includes("002"), "F07 迟到消息标注对象来源：" + originLine);
  const card = await page.getByTestId("crosspage-card").innerText();
  check(card.includes("审阅分析") && card.includes("002"),
        "F07 会话内卡片显示来源页面与对象：" + card.replace(/\n/g, " | "));
  const keptNote = await page.getByTestId("note-draft").inputValue();
  check(keptNote === "跨页期间我在详情页的草稿",
        "F07/F06 迟到回读不覆盖当前页其他对象的草稿（当前：" + keptNote + "）");
  await page.getByTestId("crosspage-locate").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="domain-page"]')?.getAttribute("data-mount-id") === "review_lab.analysis"
    && document.querySelector('[data-testid="pending-card"] button.confirm'));
  const activeReport = await page.locator('[data-testid="report-002"].save').count();
  check(activeReport === 1, "F07 找回入口跳转到原页面并选中对象 002");
  await page.locator('[data-testid="pending-card"] button.confirm').click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="report-002"]')?.textContent.includes("v3"));
  check(true, "F07 迟到候选在原对象上完成确认并回读新版本");

  // 刷新后仍可找回（持久化权威状态）
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.getByRole("button", { name: "审阅分析", exact: true }).waitFor();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="chat-history"]')?.textContent.includes("F07 跨页迟到候选"));
  check(true, "F07 刷新后原会话历史与结果仍可找回");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
