// 浏览器验证 步骤13（CF-WO-003 W01）：本人会话改名/删除。
// 覆盖：改名后切换/刷新/重新登录一致；空名称明确反馈；在途/待确认时服务端拒绝删除
// （不能仅依赖前端禁用）；处理完成后可删除且业务事实保留；删除当前与最后一个会话
// 后界面不卡死（自动切换/新建）；删除无关会话不影响当前工作。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const progress = [];
  // 带定位标签的等待：超时时错误信息包含检查点名称与已走过的进度
  const wait = async (fn, arg, label) => {
    progress.push(label);
    try {
      await page.waitForFunction(fn, arg, { timeout: 30000 });
    } catch (error) {
      const state = await page.evaluate(async () => {
        const sessions = await fetch("/api/sessions").then((r) => r.json()).catch(() => null);
        return JSON.stringify({
          url: location.href,
          session: document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id"),
          select: document.querySelector('[data-testid="session-select"]')?.selectedOptions[0]?.textContent,
          notice: document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]')?.textContent,
          pending: document.querySelectorAll('[data-testid="pending-card"]').length,
          confirmOpen: !!document.querySelector('[data-testid="delete-confirm"]'),
          sessions,
        });
      }).catch(() => "state-dump-failed");
      throw new Error(`等待超时 [${label}]（进度：${progress.join(" > ")}）: ${error.message.split("\n")[0]}; 现场: ${state}`);
    }
  };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const apiJson = async (path, options) => {
    const method = options?.method || "GET";
    const call = method === "DELETE" ? page.request.delete(origin + path)
      : method === "PATCH" ? page.request.patch(origin + path, { data: options.body })
      : method === "POST" ? page.request.post(origin + path, { data: options.body })
      : page.request.get(origin + path);
    return call;
  };
  const chatPanel = page.getByTestId("chat-panel");
  const sessionId = async () => (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const selectedTitle = async () => page.getByTestId("session-select")
    .evaluate((el) => el.options[el.selectedIndex]?.textContent || "");
  const assistantCount = async () => page
    .locator('[data-testid="chat-history"] .message.assistant').count();
  const selectedShows = (text) =>
    document.querySelector('[data-testid="session-select"]')?.selectedOptions[0]?.textContent.includes(text);
  const noticeShows = (text) => {
    const el = document.querySelector('[data-testid="chat-panel"] .notice[role="alert"]');
    return el && el.textContent.includes(text);
  };
  const sessionChanged = (prev) => {
    const id = document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim();
    return id && id !== prev;
  };

  const login = async () => {
    await page.goto(origin + "/list", { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(400);
    if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
      await page.getByRole("textbox", { name: "账号" }).fill("alice");
      await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
      await page.getByRole("button", { name: "登录", exact: true }).click();
    }
    await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  };
  const sendPrompt = async (text) => {
    const before = await assistantCount();
    await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
      undefined, "send-run 可用");
    await page.locator('textarea[aria-label="工作请求"]').fill(text);
    await page.getByTestId("send-run").click();
    await wait((n) =>
      document.querySelectorAll('[data-testid="chat-history"] .message.assistant').length > n,
      before, "助手回复 " + text);
  };

  await login();
  check(true, "S03 步骤13：alice 已登录 review-lab");

  // ---- 改名：新会话 → 改名 → 列表/界面一致 ----
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const createdId = await sessionId();
  if (!await page.getByTestId("session-rename").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-rename").click();
  await page.getByTestId("rename-input").fill("S03 改名后的会话");
  await page.getByTestId("rename-save").click();
  await wait(selectedShows, "S03 改名后的会话", "改名后下拉显示新名称");
  check(true, "W01 改名后当前会话下拉显示新名称");
  const listed = await apiJson("/api/sessions");
  const sessions = await listed.json();
  check(sessions.some((item) => item.id === createdId && item.title === "S03 改名后的会话"),
    "W01 服务端会话列表显示改名结果（与服务端一致）");

  // ---- 空名称：界面明确反馈，服务端标题不变 ----
  if (!await page.getByTestId("session-rename").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-rename").click();
  await page.getByTestId("rename-input").fill("   ");
  await page.getByTestId("rename-save").click();
  await wait(noticeShows, "不能为空", "空名称界面反馈");
  check(true, "W01 空白名称在界面给出明确反馈");
  await page.getByTestId("rename-cancel").click();
  check((await selectedTitle()).includes("S03 改名后的会话"), "W01 无效改名不改变原标题");
  const rejected = await apiJson(`/api/sessions/${createdId}`, { method: "PATCH", body: { title: "" } });
  check(rejected.status() === 422, "W01 服务端同样拒绝空名称（422），不能仅依赖前端");

  // ---- 刷新持久 ----
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await wait(selectedShows, "S03 改名后的会话", "刷新后改名结果仍在");
  check(true, "W01 刷新页面后改名结果仍在（服务端持久化）");

  // ---- 重新登录持久 ----
  await page.getByRole("button", { name: "退出", exact: true }).click();
  await page.getByRole("textbox", { name: "账号" }).waitFor();
  await page.getByRole("textbox", { name: "账号" }).fill("alice");
  await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await wait(() => Array.from(document.querySelector('[data-testid="session-select"]')?.options || [])
    .some((option) => option.textContent.includes("S03 改名后的会话")),
    undefined, "重新登录后改名结果仍在列表");
  check(true, "W01 退出后重新登录，会话列表显示与服务端一致的改名结果");
  // 重登后显式切回已改名会话（先前步骤可能遗留其他会话的待处理事项，本段删除
  // 保护只针对已改名会话自身的候选）
  if (!await page.getByTestId("session-select").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-select").selectOption(createdId);
  await wait(selectedShows, "S03 改名后的会话", "重登后切回已改名会话");
  check(true, "W01 改名后的会话可正常切换选中");

  // ---- 待确认候选阻止删除（服务端强制）----
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await page.getByTestId("note-draft").fill("S03 删除保护草稿");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await wait(() => !document.querySelector('[data-testid="send-run"]').disabled,
    undefined, "删除保护：send-run 可用");
  await page.locator('textarea[aria-label="工作请求"]').fill("S03 删除保护候选");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="pending-card"] button.confirm'),
    undefined, "删除保护：待确认候选出现");
  const protectedId = await sessionId();
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait(noticeShows, "请先处理", "待确认时删除被拒绝提示");
  check(true, "W01 存在待确认候选时删除被服务端拒绝并明确提示先处理");
  check((await sessionId()) === protectedId, "W01 被拒绝后会话未被删除（仍为当前会话）");
  const still = await apiJson(`/api/sessions/${createdId}`);
  check(still.ok(), "W01 服务端会话仍在（删除未生效）");

  // ---- 确认后删除成功；业务事实保留 ----
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await wait(noticeShows, "已确认保存", "候选确认完成");
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait(sessionChanged, protectedId, "处理完成后删除成功并切换");
  check(true, "W01 处理完成后删除成功；界面自动切换/新建，不卡在已删除会话");
  const afterDelete = await apiJson("/api/sessions");
  const remaining = await afterDelete.json();
  check(remaining.length >= 1 && !remaining.some((item) => item.id === protectedId),
    "W01 删除后已删会话不再出现在列表，仍可继续工作");
  const facts = await apiJson("/api/business/documents/001");
  const doc = await facts.json();
  check(doc.note === "[审阅建议] S03 删除保护草稿",
    "W01 删除会话不删除已确认的正式业务事实（仍可从领域服务读取）");

  // ---- 删除无关会话不影响当前工作 ----
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.locator(".domain-table tr.selectable").first().click();
  await sendPrompt("无关会话工作内容 B");
  const workingId = await sessionId();
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  const unrelatedId = await sessionId();
  check(unrelatedId !== workingId, "W01 已切到新建会话");
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait(sessionChanged, unrelatedId, "删除无关会话后切换");
  check(true, "W01 删除无关会话后界面不卡死（自动切换其他会话）");
  const afterUnrelated = await apiJson("/api/sessions");
  const kept = await afterUnrelated.json();
  check(kept.some((item) => item.id === workingId), "W01 工作会话未被无关删除影响");
  if (!await page.getByTestId("session-select").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-select").selectOption(workingId);
  await wait(() =>
    document.querySelector('[data-testid="chat-history"]')?.textContent.includes("无关会话工作内容 B"),
    undefined, "切回工作会话内容保留");
  check(true, "W01 切回工作会话，先前工作内容完整保留（删除无关会话不影响当前工作）");

  // ---- 删除全部剩余会话直到最后一个：自动新建，界面可用 ----
  // 先前步骤可能在其他会话遗留未决候选；删除前先处理完成（保护语义的真实演示：
  // 存在待确认事项拒绝删除，处理完成后可正常删除）
  const resolvePending = async (sid) => {
    const view = await apiJson(`/api/sessions/${sid}`);
    for (const run of (await view.json()).runs) {
      if (run.action && run.action.status === "pending") {
        const decided = await apiJson(`/api/actions/${run.action.id}/decision`,
          { method: "POST", body: { decision: "reject" } });
        check(decided.ok(), "W01 处理遗留待确认动作（不采用）后可继续删除流程");
      }
    }
  };
  for (let guard = 0; guard < 6; guard += 1) {
    const listedNow = await apiJson("/api/sessions");
    const count = (await listedNow.json()).length;
    if (count <= 1) break;
    const currentId = await sessionId();
    await resolvePending(currentId);
    if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
    await page.getByTestId("session-delete").click();
    await page.getByTestId("delete-confirm-yes").click();
    await wait(sessionChanged, currentId, "逐步删除 " + currentId.slice(0, 8));
  }
  const lastOne = await apiJson("/api/sessions");
  check((await lastOne.json()).length === 1, "W01 逐步删除到只剩一个会话");
  const finalId = await sessionId();
  await resolvePending(finalId);
  if (!await page.getByTestId("session-delete").isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByTestId("session-delete").click();
  await page.getByTestId("delete-confirm-yes").click();
  await wait(sessionChanged, finalId, "删除最后一个会话后自动新建");
  const lastList = await apiJson("/api/sessions");
  const lastSessions = await lastList.json();
  check(lastSessions.length === 1 && lastSessions[0].id !== finalId,
    "W01 删除最后一个会话后自动新建，列表非空");
  const emptyHistory = (await page.getByTestId("chat-history").innerText()).trim();
  check(!emptyHistory.includes("无关会话工作内容 B"), "W01 新会话历史为空，不残留已删会话内容");
  check(await page.getByTestId("send-run").isVisible(), "W01 删除后界面可继续使用");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
