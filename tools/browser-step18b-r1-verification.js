// 浏览器验证 步骤18b（CF-WO-004 R1 整改验证）：
// F01 删除保护（在执行继续，409 明确提示）→ 确认后"业务已保存，待继续"可在原页面
// 找回（刷新后仍在）→ 释放后完成可见 → 会话可删；页面直接的后续失败在页面活动中
// 按"业务已保存，后续未完成"显示。屏障/注入已由 bash 层确定性构造。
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

  // F01-1 删除保护：在执行确认后继续时服务端拒绝删除并明确提示
  const sessionBefore = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait(noticeShows, "请先处理", "F01 在执行继续时删除被拒并明确提示");
  check(true, "F01 会话存在确认后继续时删除被服务端拒绝（409 明确提示）");
  check((await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim() === sessionBefore,
    "F01 被拒后会话仍保持选中");

  // F01-2 确认 Chat 候选：业务保存 + 待继续状态可见并可从原页面找回
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await wait(noticeShows, "已确认保存", "Chat 候选确认完成");
  await wait(() => {
    const cards = Array.from(document.querySelectorAll('[data-testid="page-run-card"]'));
    return cards.some((card) => card.getAttribute("data-status") === "continuation_ready"
      && card.textContent.includes("业务已保存，待继续"));
  }, undefined, "F01 待继续状态在原页面活动中显示（业务已保存，待继续）");
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const conv = await apiGet(`/api/sessions/${sessionId}`);
  const chatRun = conv.runs.find((run) => run.prompt.includes("R1 保护候选"));
  check(chatRun.status === "continuation_ready" && chatRun.action.status === "committed",
    "F01 Chat 候选确认后动作已提交、运行可继续");
  // F01-2b 业务已保存但继续尚未开始时，删除同样被拒（明确提示含确认后继续）
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait(noticeShows, "确认后继续", "F01 待继续状态删除被拒并明确提示");
  check((await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim() === sessionId,
    "F01 待继续状态删除被拒后会话仍保持选中");
  // 刷新后仍能从原页面找回（不依赖会话/浏览器内存；按运行 ID 精确定位，避免被既有卡片抢先满足）
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await wait((expected) => !!document.querySelector(
    `[data-testid="page-run-card"][data-status="continuation_ready"][data-run-id="${expected}"]`),
    chatRun.id, "F01 刷新后待继续事项仍能从原页面找回");
  const historyNow = await page.getByTestId("chat-history").innerText();
  check(historyNow.includes("后续步骤已登记"), "F01 会话提示确认与继续登记");

  // F01-3 释放屏障：继续完成（可区分业务已保存与继续完成）
  await page.request.post(`${origin}/api/test/runs/${chatRun.id}/release`);
  await wait((expected) => !!document.querySelector(
    `[data-testid="page-run-card"][data-status="succeeded"][data-run-id="${expected}"]`),
    chatRun.id, "F01 释放后完成项显示");
  const historyDone = await page.getByTestId("chat-history").innerText();
  check(historyDone.includes("后续已完成"), "F01 释放后会话显示后续完成");

  // F01-4 处理完成后删除放行
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait((expected) => {
    const id = document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim();
    return id && id !== expected;
  }, sessionId, "F01 处理完成后删除放行");
  check(true, "F01 继续完成后删除放行");

  // F01-5 准备：先提交的首候选已保存（版本已推进）后再发起页面直接候选
  const docNow = await apiGet("/api/business/documents/001");
  const pageTurn = await page.request.post(origin + "/api/runs", {
    data: {
      request_id: "r1-18-page-candidate", scene_id: "review_lab.review_note_agent",
      prompt: "R1 失败注入候选（页面直接）",
      page: { page_id: "review_lab.document",
              object: { type: "review_lab.document", id: "001", version: docNow.version },
              draft: { note: "R1 失败注入草稿" }, draft_base_version: docNow.version },
      delay_ms: 10,
    },
  });
  check(pageTurn.ok(), "18b 页面直接候选已受理（基于已推进版本）");
  await wait((expected) => {
    const card = document.querySelector(
      `[data-testid="page-run-card"][data-status="waiting_action"][data-run-id="${expected}"]`);
    return !!card;
  }, (await pageTurn.json()).id, "18b 页面直接候选在页面活动中可见");
  check(true, "18b 页面直接候选待确认可见（bash 层随后注入失败）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
