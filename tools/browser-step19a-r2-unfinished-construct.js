// 浏览器验证 步骤19a（CF-WO-004 R2 整改）：构造"业务已保存、后续未完成"运行的待确认候选。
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

  // 登录与页面就绪
  await page.goto(origin + "/list", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(400);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();

  // 失败注入候选（页面直接入口，固定请求标识，bash 层随后注入 test_error）
  const doc = await apiGet("/api/business/documents/001");
  const turn = await page.request.post(origin + "/api/runs", {
    data: {
      request_id: "r2-19-unfinished", scene_id: "review_lab.review_note_agent",
      prompt: "R2 未完成保留候选",
      page: { page_id: "review_lab.document",
              object: { type: "review_lab.document", id: "001", version: doc.version },
              draft: { note: "R2 未完成草稿" }, draft_base_version: doc.version },
      delay_ms: 10,
    },
  });
  check(turn.ok(), "19a 失败保留候选已受理");
  const runId = (await turn.json()).id;
  for (let index = 0; index < 100; index += 1) {
    const run = await apiGet(`/api/runs/${runId}`);
    if (run.status === "waiting_action") break;
    await page.waitForTimeout(100);
    if (index === 99) throw new Error("候选未进入待确认");
  }
  check(true, "19a 候选待确认（bash 层随后注入失败并确认）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
