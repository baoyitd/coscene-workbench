// 浏览器验证 步骤18a（CF-WO-004 R1 整改）：构造验证状态。
// Chat 与页面直接两条入口各产生一个待确认 Agent 候选（请求标识固定，供 bash 层注入）。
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
  await page.goto(origin + "/list", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();

  // 新建会话并在资料详情页就绪
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  const sessionId = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  const doc = await apiGet("/api/business/documents/001");

  // Chat 入口候选（固定请求标识，供 bash 层注入）
  const chatTurn = await page.request.post(origin + `/api/sessions/${sessionId}/turns`, {
    data: {
      request_id: "r1-18-chat-candidate", scene_id: "review_lab.review_note_agent",
      prompt: "R1 保护候选（Chat 入口）",
      page: { page_id: "review_lab.document",
              object: { type: "review_lab.document", id: "001", version: doc.version },
              draft: { note: "R1 保护草稿" }, draft_base_version: doc.version },
      delay_ms: 10,
    },
  });
  check(chatTurn.ok(), "18a Chat 候选已受理");
  await wait(() => document.querySelector('[data-testid="pending-card"] button.confirm'),
    undefined, "18a Chat 候选在会话中可见");
  check(true, "18a Chat 候选待确认可见（bash 层随后注入 test_hold）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
