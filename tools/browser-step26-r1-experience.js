// 浏览器验证 步骤26（CF-WO-011 R1：F02/F03）：
// - F02：对话要求 15%、页面草稿 20% → 明确说明并请用户选择（无候选、零写入）；
//   草稿改为一致后形成经领域规则处理的 15% 候选并确认回读。
// - F03：同一候选只有一个确认入口（工作助手候选卡；页面活动面板只读）；
//   页面操作主次分组（默认场景主要、更多操作折叠）；窄屏 390×844 助手入口
//   易发现可到达且无横向溢出。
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
  const login = async () => {
    await page.goto(origin + "/quotes", { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(400);
    if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
      await page.getByRole("textbox", { name: "账号" }).fill("alice");
      await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
      await page.getByRole("button", { name: "登录", exact: true }).click();
    }
    await page.getByTestId("discount-draft").waitFor();
    const resources = await apiGet("/api/test/model/resources");
    await page.request.post(resources.default.base_url + "/test/reset");
  };

  // ============ 报价（pricing-lab）：F02 冲突澄清 → 一致后候选 ============
  await page.setViewportSize({ width: 1440, height: 900 });
  await login();
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForTimeout(600);
  await page.getByTestId("quote-select").selectOption("Q101");
  await page.getByTestId("discount-draft").fill("20");
  const before = await apiGet("/api/business/quotes/Q101");
  // 对话要求 15%，页面草稿 20% → 澄清（替身确定性规则把 15% 传入受控参数，
  // 与草稿冲突 → 领域明确说明并请用户选择；不形成候选、零写入）
  await page.locator('textarea[aria-label="工作请求"]').fill("请把折扣调整到 15% 并形成修改候选");
  await page.getByTestId("send-run").click();
  await wait(() => document.querySelector('[data-testid="chat-history"]')
    ?.textContent.includes("无法确定"), undefined, "冲突澄清可见");
  const clarifyText = await page.getByTestId("chat-history").innerText();
  check(clarifyText.includes("15%") && clarifyText.includes("20%") && clarifyText.includes("确认"),
    "R1-02 冲突说明显示两个值并请用户确认");
  check((await page.locator('[data-testid="pending-card"]').count()) === 0,
    "R1-02 冲突时不形成候选（无候选卡）");
  const unchanged = await apiGet("/api/business/quotes/Q101");
  check(unchanged.discount === before.discount && unchanged.version === before.version,
    "R1-02 冲突说明零写入");
  // 用户把草稿改为 15% 后重试 → 形成经领域规则处理的 15% 候选
  await page.getByTestId("discount-draft").fill("15");
  await page.locator('textarea[aria-label="工作请求"]').fill("就以 15% 为准，形成候选");
  await page.getByTestId("send-run").click();
  await wait(() => Array.from(document.querySelectorAll('[data-testid="pending-card"]'))
    .some((card) => card.textContent.includes("15%")), undefined, "15% 候选出现");
  check(true, "R1-02 一致后形成 15% 候选");

  // ============ F03 去重：同一候选只有一个确认入口 ============
  const confirmButtons = await page.locator('button.confirm:visible', { hasText: "确认保存" }).count();
  check(confirmButtons === 1, `R1-03 同一候选只有一个可见确认入口（实际 ${confirmButtons}）`);
  await wait(() => Array.from(document.querySelectorAll('[data-testid="page-run-card"].readonly'))
    .some((card) => card.textContent.includes("对话候选")), undefined, "只读活动卡片出现");
  check(true, "R1-03 页面活动面板只读并指向工作助手");

  // 确认后回读
  await page.locator('[data-testid="pending-card"]', { hasText: "15%" })
    .locator("button.confirm").click();
  await wait((version) => document.querySelector('[data-testid="formal-quote"]')
    ?.textContent.includes(`折扣 15%`), undefined, "确认后回读");
  const saved = await apiGet("/api/business/quotes/Q101");
  check(saved.discount === 15 && saved.version !== before.version, "R1-02 确认后领域规则保存");

  // ============ F03 页面操作主次分组 ============
  await page.getByRole("button", { name: "报价编辑", exact: true }).click();
  await page.getByTestId("discount-draft").waitFor();
  check(await page.locator('[data-testid="page-run-suggest_discount"]').count() === 1,
    "默认场景保留在折叠操作菜单");
  check((await page.locator('[data-testid="page-run-nl_propose_discount"]').count()) === 0,
    "R1-03 工作请求类场景不堆叠在页面按钮区");
  check(await page.getByTestId("more-page-ops").isVisible(), "R1-03 更多页面操作折叠入口可见");
  const moreOpen = await page.getByTestId("more-page-ops").evaluate((el) => el.open);
  check(moreOpen === false, "R1-03 更多操作默认折叠");

  // ============ F03 窄屏 390×844：助手入口可发现、可到达 ============
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(600);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(400);
  check(await page.getByTestId("assistant-fab").isVisible(), "R1-03 窄屏助手浮动入口可见");
  await page.getByTestId("assistant-fab").click();
  await page.waitForTimeout(700);
  const focusTag = await page.evaluate(() => document.activeElement?.tagName);
  check(focusTag === "TEXTAREA", "R1-03 助手入口聚焦输入（可到达）");
  const chatTop = await page.evaluate(() =>
    document.querySelector('[data-testid="chat-panel"]').getBoundingClientRect().top);
  check(chatTop < 844, "R1-03 助手面板进入视口");
  const overflow = await page.evaluate(() =>
    document.documentElement.scrollWidth - document.documentElement.clientWidth);
  check(overflow === 0, "R1-03 窄屏无横向溢出");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
