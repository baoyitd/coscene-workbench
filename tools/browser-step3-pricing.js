// 浏览器验证 步骤3：pricing-lab（第二领域）+ 同浏览器双实例登录态互不覆盖（W01/W02/W05）。
// 通过 playwright-cli 新开页签执行：page 已打开 pricing URL。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const api = async (path, options) => {
    const response = await page.request[options?.method === "POST" ? "post" : "get"](origin + path, options?.body ? { data: options.body } : {});
    return response;
  };
  const apiJson = async (path, options) => {
    const response = await api(path, options);
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };

  // W01 第二领域页面与对象/规则不同；登录态互不覆盖（bob 登录 pricing，不影响 review 的 alice）
  await page.goto(page.url(), { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("bob");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Bob-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "报价看板", exact: true }).waitFor();
  check(true, "W02 bob 登录 pricing-lab 成功（同浏览器另一实例）");
  const me = await apiJson("/api/me");
  check(me.username === "bob" && me.instance_id === "pricing-lab", "W02 服务端实例/用户权威");
  const cookies = await page.context().cookies();
  const names = cookies.map((c) => c.name).sort();
  check(names.includes("cf_review-lab") && names.includes("cf_pricing-lab"),
        "W02 同一浏览器两个实例 Cookie 名按实例区分、互不覆盖：" + names.join(","));
  check(await page.getByTestId("chat-panel").isVisible(), "W01 报价领域页面有共享 Chat");

  // W05 无对象页面执行只读场景（看板汇总）
  // CF-WO-011：默认入口为工作助手；本步骤沿用显式选场景（高级选项内切换）
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("send-run").waitFor({ state: "visible" });
  await page.locator('textarea[aria-label="工作请求"]').fill("汇总当前报价");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() => document.querySelector('[data-testid="chat-history"]')?.textContent.includes("看板汇总"));
  check(true, "W05 无选中对象的页面执行只读场景成功");

  // W08/W05 报价编辑页：直存折扣被拒绝（CF-WO-011 起不再提供演示按钮，改由
  // API 层直接验证业务权限与失败校验保留）；候选确认后按领域规则保存
  await page.getByRole("button", { name: "报价编辑", exact: true }).click();
  await page.getByTestId("discount-draft").waitFor();
  const rejected = await page.request.post(origin + "/api/domain/operations/pricing_lab.save_discount", {
    data: { id: "Q101", version: "1", discount: 12 },
  });
  check(rejected.status() === 403 || rejected.status() === 422,
    "W05/W08 未声明 direct 的页面直存被服务端拒绝：" + rejected.status());

  await page.getByTestId("discount-draft").fill("20");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("pricing_lab.suggest_discount");
  await page.locator('textarea[aria-label="工作请求"]').fill("按草稿折扣");
  await page.getByTestId("send-run").click();
  await page.locator('[data-testid="pending-card"] button.confirm').first().waitFor();
  const before = await apiJson("/api/business/quotes/Q101");
  check(before.discount === 10, "W08 未确认前正式折扣不变");
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="formal-quote"]');
    return el && el.textContent.includes("折扣 20%");
  });
  check(true, "W08 报价候选确认后按领域规则保存并回读");
  const after = await apiJson("/api/business/quotes/Q101");
  check(after.discount === 20 && after.version === "2", "W08 折扣与版本正确：" + JSON.stringify(after));

  // 换到 alice 会话验证 bob 看不到：返回 review 由步骤2/外部完成；此处检查独立会话
  const sessions = await apiJson("/api/sessions");
  const session = await apiJson(`/api/sessions/${sessions[0].id}`);
  check(session.runs.some((run) => run.action && run.action.status === "committed"),
        "W08 已保存动作权威状态在会话中可见");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}