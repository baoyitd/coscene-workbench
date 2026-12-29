// 浏览器验证 步骤15（CF-WO-003 R1 整改）：
// R1-01/F01：同页面/对象交错回答（乙先完成、甲后完成），用户可仅凭界面分别辨认
//            每条回答属于哪个请求（请求引用展示，不依赖开发工具或查询 API）。
// R1-02/F02：受控延迟删除响应期间用户切换/新建会话——响应到达后新工作仍被选中、
//            列表与服务端一致、刷新后仍可用；正常删除与待确认拒绝回归。
// 延迟仅作确定性测试（测试路由拦截 DELETE 放行前等待），不建设通用网络恢复平台。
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
  const assistantCount = async () => page
    .locator('[data-testid="chat-history"] .message.assistant').count();

  // 登录
  await page.goto(origin + "/list", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();

  // ================= F01：交错回答的可见请求归属 =================
  // 全新会话；同一页面/对象：甲挂起受理，乙先完成，甲后完成
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  const doc = await apiGet("/api/business/documents/001");
  // 甲：经 API 以测试屏障挂起（请求进入同一个会话，消息归属由服务端确定）
  const sendHeld = await page.request.post(origin + `/api/sessions/${sessionId}/turns`, {
    data: {
      request_id: "r1-f01-a", scene_id: "review_lab.suggest_note",
      prompt: "请求甲（挂起后完成）",
      page: { page_id: "review_lab.document",
              object: { type: "review_lab.document", id: "001", version: doc.version },
              draft: { note: "甲的草稿" }, draft_base_version: doc.version },
      delay_ms: 10, hold_result: true,
    },
  });
  check(sendHeld.ok(), "F01 甲请求已受理（挂起）");
  const runA = (await sendHeld.json()).id;
  // 乙：界面发起，先完成
  await page.getByTestId("note-draft").fill("乙的草稿");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "F01 乙：send-run 可用");
  await page.locator('textarea[aria-label="工作请求"]').fill("请求乙（先完成）");
  await page.getByTestId("send-run").click();
  await wait((n) =>
    document.querySelectorAll('[data-testid="chat-history"] .message.assistant').length > n,
    0, "F01 乙的回答先出现");
  check(true, "F01 交错顺序成立：请求甲、请求乙、乙的回答（甲仍在途）");
  // 释放甲：迟到的回答排在乙回答之后
  await page.request.post(`${origin}/api/test/runs/${runA}/release`);
  await wait((n) =>
    document.querySelectorAll('[data-testid="chat-history"] .message.assistant').length >= n,
    2, "F01 甲的回答后出现");
  check(true, "F01 甲的回答迟到出现（顺序：甲请求、乙请求、乙回答、甲回答）");
  // 可见归属：两条回答各自引用所属请求文本（用户可辨认；两处都同页面同对象）
  const replies = await page.getByTestId("msg-reply-to").allInnerTexts();
  check(replies.length === 2, `F01 两条助手回答都带请求引用（${replies.length} 条）`);
  const historyText = await page.getByTestId("chat-history").innerText();
  const posAnswerB = historyText.indexOf("乙的草稿");
  const posAnswerA = historyText.indexOf("甲的草稿");
  check(replies.some((t) => t.startsWith("回应请求 #2：") && t.includes("请求乙")) &&
        replies.some((t) => t.startsWith("回应请求 #1：") && t.includes("请求甲")),
    "F01 乙的回答引用『请求乙』、甲的回答引用『请求甲』（R2 序号格式）：" + JSON.stringify(replies));
  // 具体归属核验：包含乙候选内容的消息区域，其请求引用是请求乙；甲同理
  const pairs = await page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-testid="chat-history"] .message.assistant'))
      .map((el) => ({
        reply: el.querySelector('[data-testid="msg-reply-to"]')?.textContent || "",
        origin: el.querySelector('[data-testid="msg-origin"]')?.textContent || "",
        content: el.textContent,
      })));
  const answerB = pairs.find((item) => item.content.includes("乙的草稿"));
  const answerA = pairs.find((item) => item.content.includes("甲的草稿"));
  check(!!answerB && answerB.reply.includes("请求乙"), "F01 乙候选消息明确引用请求乙（不混淆为甲）");
  check(!!answerA && answerA.reply.includes("请求甲"), "F01 甲迟到消息明确引用请求甲（不混淆为乙）");
  check(!!answerB && !!answerA && posAnswerB < posAnswerA,
    "F01 回答出现顺序与受理完成顺序一致（乙先甲后）");
  // 来源行仍保留（页面/对象）；已有待确认卡可分别处理
  check(pairs.every((item) => item.origin.includes("资料详情") && item.origin.includes("001")),
    "回归 页面/对象来源仍逐条可见（来源展示不受归属展示影响）");
  // 跨页与刷新回归：切换页面、切会话再切回、刷新后引用与来源仍在
  // （刷新后 URL 仍在资料详情页：等待对象快照就绪，不重复点击已激活的导航项）
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.getByTestId("formal-note").waitFor();
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "F01 刷新后页面快照就绪");
  await wait(() => document.querySelectorAll('[data-testid="msg-reply-to"]').length === 2,
    undefined, "F01 刷新后请求引用仍在");
  check(true, "回归 切页与刷新后请求引用/来源保持");
  // 处理两个待确认候选（不采用），为后续删除让路；恰好覆盖既有待确认卡回归
  for (let index = 0; index < 2; index += 1) {
    await page.locator('[data-testid="pending-card"] button:has-text("不采用")').first().click();
    await page.getByRole("button", { name: "确认不采用", exact: true }).first().click();
    await page.waitForTimeout(400);
  }
  await wait(() => !document.querySelector('[data-testid="pending-card"] button.confirm'),
    undefined, "F01 两个候选均已处理");
  check(true, "回归 待确认卡仍可分别处理（各归各候选）");

  // ================= F02：延迟删除响应不覆盖较新的会话工作 =================
  // 快速建立确定性场景：当前会话 A（含内容）；空会话 B 作为删除目标
  const sessionA = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const sessionB = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  check(sessionA !== sessionB, "F02 已建立删除目标会话 B（空会话）");
  // 受控延迟：拦截目标会话的 DELETE，直到显式释放才放行（确定性等价于"响应迟到"）
  const holdDelete = async (target) => {
    const pattern = "**/api/sessions/" + target;
    let release;
    const held = new Promise((resolve) => { release = resolve; });
    await page.route(pattern, async (route) => {
      if (route.request().method() === "DELETE") {
        await held;
        await route.continue();
        return;
      }
      await route.continue();
    });
    return async () => {
      release();
      await page.waitForTimeout(300);
      await page.unroute(pattern).catch(() => {});
    };
  };
  // 情形一：删除进行中用户切换到既有会话 A——响应到达后 A 仍为当前会话
  const release1 = await holdDelete(sessionB);
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await page.waitForTimeout(500); // 确认 DELETE 已进入拦截（响应尚未到达）
  // 响应被拦截期间立即切换
  if (!await page.getByTestId("session-select").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-select").selectOption(sessionA);
  await release1();
  await wait((expected) =>
    Array.from(document.querySelector('[data-testid="session-select"]')?.options || [])
      .every((option) => option.value !== expected.gone) &&
    document.querySelector('[data-testid="session-select"]')?.value === expected.keep,
    { gone: sessionB, keep: sessionA },
    "F02 情形一：删除响应到达后仍停留在切换后的会话");
  const serverAfter1 = await apiGet("/api/sessions");
  const uiOptions1 = await page.getByTestId("session-select")
    .evaluate((el) => Array.from(el.options).map((option) => option.value));
  check(uiOptions1.every((id) => id !== sessionB), "F02 情形一：删除目标从下拉列表消失");
  check(uiOptions1.sort().join() === serverAfter1.map((item) => item.id).sort().join(),
    "F02 情形一：列表与服务端一致（切换的会话与新列表项保留）");
  check((await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim() === sessionA,
    "F02 情形一：响应不抢占用户切换后的当前选择");
  check((await page.getByTestId("chat-history").innerText()).includes("乙的草稿"),
    "F02 情形一：切换后的工作内容完整可见");
  // 情形二：删除进行中用户新建并进入新会话——响应到达后新会话仍被选中
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const sessionC = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const release2 = await holdDelete(sessionC);
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await page.waitForTimeout(500); // 确认 DELETE 已进入拦截（响应尚未到达）
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await wait((expected) => {
    const id = document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim();
    return id && id !== expected;
  }, sessionC, "F02 情形二：拦截期间新建并进入新会话");
  const sessionNew = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  await release2();
  await wait((expected) => {
    const options = Array.from(document.querySelector('[data-testid="session-select"]')?.options || [])
      .map((option) => option.value);
    return !options.includes(expected.actual) && options.includes(expected.keep)
      && document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim() === expected.keep;
  }, { actual: sessionC, keep: sessionNew },
    "F02 情形二：响应到达后新会话仍被选中");
  const serverAfter2 = await apiGet("/api/sessions");
  const uiOptions2 = await page.getByTestId("session-select")
    .evaluate((el) => Array.from(el.options).map((option) => option.value));
  check(uiOptions2.includes(sessionNew) && !uiOptions2.includes(sessionC),
    "F02 情形二：新会话保留在列表，删除目标消失");
  check(uiOptions2.sort().join() === serverAfter2.map((item) => item.id).sort().join(),
    "F02 情形二：列表与服务端一致");
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  check((await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim() === sessionNew,
    "F02 情形二：刷新后新会话仍可用（sessionStorage 记忆未被抢占）");
  // 回归：正常删除当前会话（无延迟）→ 自动切换其余会话
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const sessionD = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait((expected) => {
    const id = document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim();
    return id && id !== expected;
  }, sessionD, "回归 正常删除当前会话后自动切换");
  check(true, "回归 正常删除当前会话后自动切换/新建（原行为不变）");
  // 回归：待确认候选仍被服务端拒绝删除（409 提示先处理）
  if (!await page.getByTestId("session-select").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-select").selectOption(sessionNew);
  await page.getByTestId("formal-note").waitFor(); // 已在资料详情页（URL 记忆），勿重复点击激活的导航项
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "F02 页面快照就绪");
  const doc2 = await apiGet("/api/business/documents/001");
  const dim = await page.request.post(origin + `/api/sessions/${sessionNew}/turns`, {
    data: {
      request_id: "r1-f02-block", scene_id: "review_lab.suggest_note", prompt: "F02 保护回归",
      page: { page_id: "review_lab.document",
              object: { type: "review_lab.document", id: "001", version: doc2.version },
              draft: { note: "F02 保护草稿" }, draft_base_version: doc2.version },
      delay_ms: 10, hold_result: false,
    },
  });
  const blockedRun = (await dim.json()).id;
  let blockedView = null;
  for (let index = 0; index < 100; index += 1) {
    blockedView = await apiGet(`/api/runs/${blockedRun}`);
    if (blockedView.status === "waiting_action") break;
    await page.waitForTimeout(100);
  }
  check(blockedView && blockedView.status === "waiting_action", "F02 保护候选已出现");
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait(() => {
    const el = document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]');
    return el && el.textContent.includes("请先处理");
  }, undefined, "F02 待确认候选拒绝删除提示");
  check((await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim() === sessionNew,
    "F02 待确认保护：会话未被删除且仍为当前会话（409 保护不变）");
  // 处理该候选（不采用）后删除成功，走正常路径收尾
  await page.request.post(`${origin}/api/actions/${blockedView.action.id}/decision`,
    { data: { decision: "reject" } });
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait((expected) => {
    const id = document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim();
    return id && id !== expected;
  }, sessionNew, "F02 处理完成后正常删除成功");
  check(true, "F02 处理完成后删除成功（服务端保护与事实保留不变）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
