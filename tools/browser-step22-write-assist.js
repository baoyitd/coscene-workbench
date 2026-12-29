// CF-WO-007 浏览器验证 步骤22：受限写辅助的领域实际使用（pricing-lab，bob）。
// A：规则列表页普通直存——新增/更新/删除经领域服务完成，重新加载后回读为权威；
// B：规则编辑页 AI 候选——确认前正式数据不变，人工确认后写入并回读新版本；
// C：confirm 策略的新写操作不经普通直存（公共层 403）。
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

  await page.goto(origin + "/rules", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("bob");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Bob-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByTestId("rule-create").waitFor();
  check((await page.getByTestId("domain-page").getAttribute("data-mount-id")) === "pricing_lab.rules",
        "W02 折扣上限规则页（无对象页面）挂载");

  // ---- A：普通直存——新增（领域：渠道内唯一、上限 1–50；归属=服务端身份）
  const myChannel = "试点渠道" + (Date.now() % 1000000);
  await page.getByTestId("rule-channel-input").fill(myChannel);
  await page.getByTestId("rule-ceiling-input").fill("20");
  await page.getByTestId("rule-create").click();
  await page.waitForFunction((channel) => {
    const el = document.querySelector('[data-testid="rules-notice"]');
    return el && el.textContent.includes("已直接保存");
  }, myChannel);
  let rules = await api("/api/business/rules");
  const mine = rules.filter((row) => row.channel === myChannel);
  check(mine.length === 1 && mine[0].ceiling === 20 && mine[0].version === "1",
        "W02 普通直存新增成功并从领域服务回读（v1，20%）");
  const ruleId = mine[0].id;
  // 业务规则失败可见：渠道内唯一
  await page.getByTestId("rule-channel-input").fill(myChannel);
  await page.getByTestId("rule-ceiling-input").fill("10");
  await page.getByTestId("rule-create").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="rules-notice"]')?.textContent.includes("新增被拒绝"));
  rules = await api("/api/business/rules");
  check(rules.filter((row) => row.channel === myChannel).length === 1
        && rules.find((row) => row.channel === myChannel).ceiling === 20,
        "W02 领域规则失败（重复渠道）无写入");

  // ---- A：普通直存——更新（页面重载后回读为权威）
  await page.getByTestId(`rule-draft-${ruleId}`).fill("25");
  await page.getByTestId(`rule-adjust-${ruleId}`).click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="rules-notice"]')?.textContent.includes("25%（v2）"));
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.getByTestId("rule-create").waitFor();
  const ceilingCell = await page.getByTestId(`rule-ceiling-${ruleId}`).innerText();
  const versionCell = await page.getByTestId(`rule-version-${ruleId}`).innerText();
  check(ceilingCell === "25%" && versionCell === "v2",
        "W02 普通直存更新后重新加载回读为权威：25% v2");

  // ---- B：规则编辑页 AI 候选确认（共享领域规则）
  await page.goto(origin + "/rule", { waitUntil: "domcontentloaded" });
  await page.getByTestId("ceiling-draft").waitFor();
  check((await page.getByTestId("domain-page").getAttribute("data-mount-id")) === "pricing_lab.rule",
        "W02 规则编辑页挂载（对象=本人规则）");
  await page.selectOption('[data-testid="rule-select"]', ruleId);
  await page.getByTestId("ceiling-draft").fill("30");
  if (!await page.getByTestId("page-run-suggest_ceiling").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-suggest_ceiling").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  const before = (await api("/api/business/rules")).find((row) => row.channel === myChannel);
  check(before.ceiling === 25 && before.version === "2", "W02 AI 候选形成后、确认前正式数据不变");
  await page.getByTestId("activity-confirm").first().click();
  await page.waitForFunction((id) => {
    const el = document.querySelector('[data-testid="formal-rule"]');
    return el && el.textContent.includes("30%") && el.textContent.includes("v3");
  }, ruleId);
  check(true, "W02 人工确认后正式保存并页面回读（30% v3）");
  const after = (await api("/api/business/rules")).find((row) => row.channel === myChannel);
  check(after.ceiling === 30 && after.version === "3", "W02 确认后领域服务权威：30% v3");

  // ---- C：confirm 策略的新写操作不经普通直存
  const forbidden = await page.request.post(origin + "/api/domain/operations/pricing_lab.save_ceiling",
                                            { data: { id: ruleId, version: "3", ceiling: 40 } });
  check(forbidden.status() === 403, "W02 confirm 策略的 save_ceiling 不开放页面直存（403）");
  check((await api("/api/business/rules")).find((row) => row.channel === myChannel).ceiling === 30,
        "W02 被拒直存不改变正式数据");

  // ---- A：普通直存——删除（行权限+版本前提；回读为空）
  await page.goto(origin + "/rules", { waitUntil: "domcontentloaded" });
  await page.getByTestId(`rule-delete-${ruleId}`).waitFor();
  await page.getByTestId(`rule-delete-${ruleId}`).click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="rules-notice"]')?.textContent.includes("已删除"));
  rules = await api("/api/business/rules");
  check(rules.filter((row) => row.channel === myChannel).length === 0,
        "W02 普通直存删除后回读为空");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
