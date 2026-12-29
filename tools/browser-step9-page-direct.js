// CF-WO-002 浏览器验证 步骤9：页面直接运行与找回（review-lab，tab 0，alice）。
// A：详情页按钮直接发起候选场景——不经过 Chat、不产生会话消息；确认后回读正式数据；
// B：列表页只读直接运行；切对象后迟到/已保存结果仍归属原对象；
// C：刷新页面后待确认候选从服务端找回并可处理（不依赖浏览器内存/当前会话）；
// D：无对象的资料概览页直接运行只读场景。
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
  const messageCount = async () => {
    let total = 0;
    for (const session of await api("/api/sessions")) {
      total += (await api(`/api/sessions/${session.id}`)).messages.length;
    }
    return total;
  };

  await page.goto(origin + "/documents", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByTestId("note-draft").waitFor();
  check(true, "S02 详情页就绪（alice 已登录）");

  // ---- A：按钮直接发起候选；无 Chat 消息；确认后回读
  const beforeMessages = await messageCount();
  const beforeDoc = await api("/api/business/documents/001");
  await page.getByTestId("note-draft").fill("浏览器页面直接候选");
  if (!await page.getByTestId("page-run-suggest_note").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-suggest_note").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  check(true, "S02 页面直接发起候选：页面出现待确认卡片（不经 Chat）");
  check((await messageCount()) === beforeMessages, "S02 页面直接运行未产生任何 Chat 消息");
  const docDuring = await api("/api/business/documents/001");
  check(docDuring.version === beforeDoc.version && docDuring.note === beforeDoc.note,
        "S02 未确认前正式数据不变");
  await page.getByTestId("activity-confirm").first().click();
  await page.waitForFunction((version) => {
    const el = document.querySelector('[data-testid="formal-note"]');
    return el && el.textContent.includes("[审阅建议] 浏览器页面直接候选")
      && el.textContent.includes(`v${Number(version) + 1}`);
  }, beforeDoc.version);
  check(true, "S02 页面内确认后正式保存并从领域服务回读");
  check((await messageCount()) === beforeMessages, "S02 确认过程也未产生 Chat 消息");
  await page.waitForFunction(() =>
    !document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  check(true, "S02 确认后待确认卡片消失（运行与动作状态一致）");

  // ---- B：列表页只读直接运行；切对象后结果归属原对象
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.getByRole("row", { name: /002/ }).click();
  if (!await page.getByTestId("page-run-read_document").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-read_document").waitFor();
  if (!await page.getByTestId("page-run-read_document").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-read_document").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="succeeded"]'));
  check(true, "S02 列表页直接运行只读场景成功（有对象页面按钮示例）");
  await page.getByRole("row", { name: /001/ }).click();
  await page.waitForTimeout(700); // 等一轮活动轮询
  const cardsFor001 = await page.locator('[data-testid="page-run-card"]').allInnerTexts();
  check(cardsFor001.every((text) => !text.includes("资料 002")),
        "S02 切到对象 001 后不显示对象 002 的迟到/已保存结果");
  await page.getByRole("row", { name: /002/ }).click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="succeeded"]'));
  check(true, "S02 回到原对象 002 后可找回已保存的只读结果");

  // ---- C：刷新后从服务端找回待确认候选并处理（不依赖浏览器内存）
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  // 前一候选确认已推进正式版本；保留的旧草稿须由用户显式核对才能再次形成候选。
  if (await page.getByTestId("draft-stale-hint").isVisible().catch(() => false))
    await page.getByTestId("acknowledge-stale").click();
  if (!await page.getByTestId("page-run-suggest_note").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-suggest_note").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.getByTestId("note-draft").waitFor();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'),
    undefined, { timeout: 10000 });
  check(true, "S02 刷新后待确认候选按原页面/对象/用户从服务端找回");
  await page.getByTestId("activity-reject").first().click();
  await page.getByRole("button", { name: "确认不采用", exact: true }).first().click();
  await page.waitForFunction(() =>
    !document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  const docAfterReject = await api("/api/business/documents/001");
  check(docAfterReject.note === "[审阅建议] 浏览器页面直接候选",
        "S02 不采用后正式数据保持已确认值（未变化）");

  // ---- D：无对象页面（资料概览）直接运行只读场景
  await page.getByRole("button", { name: "资料概览", exact: true }).click();
  check((await page.getByTestId("domain-page").getAttribute("data-mount-id")) === "review_lab.overview",
        "S02 概览页（无对象页面）挂载");
  if (!await page.getByTestId("page-run-overview_digest").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-overview_digest").click();
  await page.waitForFunction(() => {
    const card = document.querySelector('[data-testid="page-run-card"][data-status="succeeded"]');
    return card && card.textContent.includes("概览") && card.textContent.includes("份资料");
  });
  check(true, "S02 无对象页面直接运行只读场景并展示结果");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
