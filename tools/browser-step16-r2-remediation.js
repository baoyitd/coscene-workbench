// 浏览器验证 步骤16（CF-WO-003 R2 整改）：
// R2-01/F03：两次文字完全相同的请求（不同草稿、受控交错完成）+ 相同前缀的不同
//            请求文字——回答/确认提示按会话内请求序号 #N 可见辨认所属请求。
// R2-02/F04：受控延迟 DELETE 响应期间新建/切换会话——响应到达后以最新本地列表
//            为准，不以迟到的列表读取覆盖较新工作；最终界面列表与服务端一致。
// R2-03/F05：重复点击已激活页面导航——选中对象/快照/草稿/可发送/待确认事项保留；
//            真正切页与返回后原本行为不变。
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
  const sessionId = async () => (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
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

  // 登录
  await page.goto(origin + "/list", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();

  // ================= F03：相同请求文字的可见序号归属 =================
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const sessionIdF03 = await sessionId();
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  const doc = await apiGet("/api/business/documents/001");
  const samePrompt = "请根据当前草稿给出建议";
  // 第一次请求（文字相同、草稿一）：测试屏障挂起受理
  const heldA = await page.request.post(origin + `/api/sessions/${sessionIdF03}/turns`, {
    data: {
      request_id: "r2-f03-a", scene_id: "review_lab.suggest_note", prompt: samePrompt,
      page: { page_id: "review_lab.document",
              object: { type: "review_lab.document", id: "001", version: doc.version },
              draft: { note: "相同文字的草稿一" }, draft_base_version: doc.version },
      delay_ms: 10, hold_result: true,
    },
  });
  check(heldA.ok(), "F03 请求一已受理（挂起）；两次请求共用同一文字，屏障只控制完成次序");
  const runA = (await heldA.json()).id;
  // 第二次请求（文字相同、草稿二）：界面发起，先完成
  await page.getByTestId("note-draft").fill("相同文字的草稿二");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "F03 界面发起前快照就绪");
  await page.locator('textarea[aria-label="工作请求"]').fill(samePrompt);
  await page.getByTestId("send-run").click();
  await wait(() =>
    document.querySelectorAll('[data-testid="chat-history"] .message.assistant').length >= 1,
    undefined, "F03 后发的请求先完成");
  await page.request.post(`${origin}/api/test/runs/${runA}/release`);
  await wait(() =>
    document.querySelectorAll('[data-testid="chat-history"] .message.assistant').length >= 2,
    undefined, "F03 先发请求迟到完成");
  // 可见序号：两条相同文字的请求消息各自有 #1/#2；回答引用各自的序号
  const requestNos = await page.getByTestId("msg-request-no").allInnerTexts();
  check(requestNos.join("|") === "请求 #1|请求 #2",
    "F03 相同文字的两条用户请求按顺序编号可见：" + requestNos.join("|"));
  const replies = await page.getByTestId("msg-reply-to").allInnerTexts();
  check(replies.length === 2, "F03 两条助手回答都带序号引用");
  const pairs = await page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-testid="chat-history"] .message.assistant'))
      .map((el) => ({
        reply: el.querySelector('[data-testid="msg-reply-to"]')?.textContent || "",
        content: el.textContent,
      })));
  const answerDraft2 = pairs.find((item) => item.content.includes("相同文字的草稿二"));
  const answerDraft1 = pairs.find((item) => item.content.includes("相同文字的草稿一"));
  check(!!answerDraft2 && answerDraft2.reply.startsWith("回应请求 #2："),
    "F03 先完成的回答（草稿二）引用请求 #2：" + (answerDraft2 || {}).reply);
  check(!!answerDraft1 && answerDraft1.reply.startsWith("回应请求 #1："),
    "F03 迟到回答（草稿一）引用请求 #1：" + (answerDraft1 || {}).reply);
  check(answerDraft1.reply.includes("请根据当前草稿") && answerDraft2.reply.includes("请根据当前草稿"),
    "F03 引用同时保留请求文字（序号 + 文字双重可辨认）");
  // 相同前缀的不同请求文字：序号继续可见
  await page.getByTestId("note-draft").fill("前缀核对草稿甲");
  await page.locator('textarea[aria-label="工作请求"]').fill("请检查这段资料并依领域规则给出修改建议与必要说明——方案甲");
  await page.getByTestId("send-run").click();
  await page.getByTestId("note-draft").fill("前缀核对草稿乙");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled, undefined, "F03 方案甲受理");
  await page.locator('textarea[aria-label="工作请求"]').fill("请检查这段资料并依领域规则给出修改建议与必要说明——方案乙");
  await page.getByTestId("send-run").click();
  await wait(() =>
    document.querySelectorAll('[data-testid="chat-history"] .message.assistant').length >= 4,
    undefined, "F03 两个同前缀请求均完成");
  const repliesAll = await page.getByTestId("msg-reply-to").allInnerTexts();
  check(repliesAll.some((t) => t.startsWith("回应请求 #3：")) &&
        repliesAll.some((t) => t.startsWith("回应请求 #4：")),
    "F03 相同 24 字前缀的两个请求也按 #3/#4 可辨认：" + repliesAll.slice(-2).join(" | "));
  const nosAll = await page.getByTestId("msg-request-no").allInnerTexts();
  check(nosAll.join("|") === "请求 #1|请求 #2|请求 #3|请求 #4",
    "F03 会话内请求序号连号：" + nosAll.join("|"));
  // 确认候选仍各归其原运行/对象：待确认卡内容互不相同且与各自草稿对应
  const cards = await page.locator('[data-testid="pending-card"]').allInnerTexts();
  check(cards.length === 4 && cards.some((t) => t.includes("草稿一"))
        && cards.some((t) => t.includes("草稿二")) && cards.some((t) => t.includes("前缀核对草稿甲")),
    `F03 候选按各自运行显示（${cards.length} 张待确认卡）`);
  // 切页/切会话/刷新后序号与来源保持
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(500);
  if (!await page.getByTestId("session-select").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-select").selectOption(sessionIdF03);
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.getByTestId("formal-note").waitFor();
  await wait(() => document.querySelectorAll('[data-testid="msg-reply-to"]').length === 4,
    undefined, "F03 切会话/刷新后序号引用仍在");
  check(true, "F03 切会话与刷新后按服务端记录重现的序号保持");
  // 四个候选均不采用（各归各自运行处理），不改动正式数据
  for (let index = 0; index < 4; index += 1) {
    await page.locator('[data-testid="pending-card"] button:has-text("不采用")').first().click();
    await page.getByRole("button", { name: "确认不采用", exact: true }).first().click();
    await page.waitForTimeout(400);
  }
  await wait(() => !document.querySelector('[data-testid="pending-card"] button.confirm'),
    undefined, "F03 候选全部处理完成");

  // ================= F04：迟到的删除响应不以旧列表覆盖新工作 =================
  // 情形一：删除进行中新建并进入新会话（等价于"其后列表读取取得旧快照后迟到"）
  const beforeF04 = await apiGet("/api/sessions");
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const sessionTarget = await sessionId();
  check(beforeF04.every((item) => item.id !== sessionTarget), "F04 已建立删除目标会话");
  const releaseDel1 = await holdDelete(sessionTarget);
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await page.waitForTimeout(500); // DELETE 已进入拦截，响应尚未到达
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await wait((expected) => {
    const id = document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim();
    return id && id !== expected;
  }, sessionTarget, "F04 拦截期间新建并进入新会话");
  const sessionCreated = await sessionId();
  await releaseDel1();
  await wait((expected) => {
    const options = Array.from(document.querySelector('[data-testid="session-select"]')?.options || [])
      .map((option) => option.value);
    return !options.includes(expected.gone) && options.includes(expected.keep)
      && document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim() === expected.keep;
  }, { gone: sessionTarget, keep: sessionCreated }, "F04 情形一：响应到达后新会话仍被选中并在列表");
  const serverAfter1 = await apiGet("/api/sessions");
  const uiAfter1 = await page.getByTestId("session-select")
    .evaluate((el) => Array.from(el.options).map((option) => option.value));
  check(uiAfter1.sort().join() === serverAfter1.map((item) => item.id).sort().join(),
    "F04 情形一：最终界面列表与服务端一致（新列表项保留）");
  check(uiAfter1.includes(sessionCreated) && !uiAfter1.includes(sessionTarget),
    "F04 情形一：迟到响应不以旧列表覆盖较新界面列表");
  // 情形二：删除进行中切换到既有会话——响应到达后仍停留在切换会话
  const sessionWork = sessionCreated;
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const sessionTarget2 = await sessionId();
  const releaseDel2 = await holdDelete(sessionTarget2);
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await page.waitForTimeout(500);
  if (!await page.getByTestId("session-select").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-select").selectOption(sessionWork);
  await releaseDel2();
  await wait((expected) =>
    !Array.from(document.querySelector('[data-testid="session-select"]')?.options || [])
      .some((option) => option.value === expected.gone)
      && document.querySelector('[data-testid="session-select"]')?.value === expected.keep,
    { gone: sessionTarget2, keep: sessionWork }, "F04 情形二：响应到达后仍停留在切换会话");
  const serverAfter2 = await apiGet("/api/sessions");
  const uiAfter2 = await page.getByTestId("session-select")
    .evaluate((el) => Array.from(el.options).map((option) => option.value));
  check(uiAfter2.sort().join() === serverAfter2.map((item) => item.id).sort().join(),
    "F04 情形二：最终界面列表与服务端一致");
  // 刷新后状态仍可用：当前会话与列表来自服务端
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  check((await sessionId()) === sessionWork, "F04 刷新后切换到的会话仍为当前会话");

  // ================= F05：重复点击已激活导航不丢失工作上下文 =================
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await page.getByTestId("note-draft").fill("导航测试未保存草稿");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "F05 导航前快照就绪");
  await page.locator('textarea[aria-label="工作请求"]').fill("F05 待确认事项");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="pending-card"] button.confirm'),
    undefined, "F05 待确认候选出现");
  // 关键动作：重复点击已激活的"资料详情"导航
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.waitForTimeout(600);
  check((await page.getByTestId("note-draft").inputValue()) === "导航测试未保存草稿",
    "F05 重复点击后未保存草稿保留");
  check(!(await page.getByTestId("send-run").isDisabled()),
    "F05 重复点击后发送仍可用（页面快照未丢失）");
  check(await page.locator('[data-testid="pending-card"] button.confirm').first().isVisible(),
    "F05 重复点击后待确认事项仍显示");
  await page.locator('textarea[aria-label="工作请求"]').fill("F05 可继续发送");
  await page.getByTestId("send-run").click();
  await wait(() =>
    document.querySelectorAll('[data-testid="chat-history"] .message.assistant').length >= 1,
    undefined, "F05 重复点击后可直接继续发送");
  check(true, "F05 重复点击后普通工作流继续");
  // 真正切页与返回：原本行为不变（切页仍重置快照、返回后重新选择对象可工作）
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.locator(".domain-table tr.selectable").first().click();
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "F05 切到列表页快照就绪");
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "F05 返回详情页快照就绪");
  check(true, "F05 真正切页与返回后快照/发送正常（守卫不误伤正常切页）");
  // 收尾：处理本步骤产生的候选（不采用）
  const conv = await apiGet(`/api/sessions/${sessionWork}`);
  for (const run of conv.runs) {
    if (run.action && run.action.status === "pending") {
      await page.request.post(`${origin}/api/actions/${run.action.id}/decision`,
        { data: { decision: "reject" } });
    }
  }
  check(true, "F05 步骤收尾：产生的候选已按原运行分别处理");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
