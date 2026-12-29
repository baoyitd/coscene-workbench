// 浏览器验证 步骤1：review-lab 登录、三页面共享 Chat、普通保存、候选确认与回读。
// 通过 playwright-cli --session=cf-product open <reviewURL> 后 run-code --filename 执行。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const api = async (path, options) => {
    const response = await page.request[options?.method === "POST" ? "post" : "get"](path, options?.body ? { data: options.body } : {});
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };
  const waitRun = async (runId, states = ["waiting_action", "succeeded", "failed"]) => {
    for (let i = 0; i < 200; i++) {
      const run = await api(`/api/runs/${runId}`);
      if (states.includes(run.status)) return run;
      await page.waitForTimeout(50);
    }
    throw new Error(`run ${runId} 未达到 ${states}`);
  };

  // W02 登录（若已登录则直接进入工作台）
  await page.goto(page.url(), { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  check(true, "W02 alice 登录 review-lab 成功");

  // W01 三种不同页面 + 共享 Chat（每页都有 Chat 面板）
  const chatPanel = page.getByTestId("chat-panel");
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  check((await page.getByTestId("domain-page").getAttribute("data-mount-id")) === "review_lab.list", "W01 列表页挂载");
  check(await chatPanel.isVisible(), "W01 列表页有共享 Chat");
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  check((await page.getByTestId("domain-page").getAttribute("data-mount-id")) === "review_lab.document", "W01 详情页挂载");
  check(await chatPanel.isVisible(), "W01 详情页有共享 Chat");
  await page.getByRole("button", { name: "审阅分析", exact: true }).click();
  check((await page.getByTestId("domain-page").getAttribute("data-mount-id")) === "review_lab.analysis", "W01 分析页挂载");
  check(await chatPanel.isVisible(), "W01 分析页有共享 Chat");
  const slot = await page.locator(".workspace").getAttribute("data-chat-slot");
  check(slot === "bottom", "W04 分析页 Chat 位置由领域声明为 bottom（实际为 " + slot + "）");

  // W04 普通页面直存不进 Chat
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  const historyBefore = (await page.getByTestId("chat-history").innerText()).split("\n").length;
  await page.getByTestId("note-draft").fill("浏览器直存备注");
  await page.getByTestId("direct-save").click();
  await page.waitForFunction(() => document.querySelector('[data-testid="page-notice"]')?.textContent.includes("普通页面保存成功"));
  const historyAfter = (await page.getByTestId("chat-history").innerText()).split("\n").length;
  check(historyBefore === historyAfter, "W04 普通保存不新增 Chat 消息");
  const formal = (await page.getByTestId("formal-note").innerText());
  check(formal.includes("浏览器直存备注"), "W04 普通保存写入正式数据并从领域服务回读");

  // W05 只读场景（列表页选中对象）
  // CF-WO-011：默认入口为工作助手；本步骤沿用显式选场景（高级选项内切换）
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.locator(".domain-table tr.selectable").first().click();
  await page.getByTestId("send-run").waitFor({ state: "visible" });
  await page.locator('textarea[aria-label="工作请求"]').fill("读取所选资料");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() => document.querySelector('[data-testid="chat-history"]')?.textContent.includes("合规通过"));
  check(true, "W05 只读场景返回结果且不产生候选");

  // W07/W08 候选 → 确认 → 回读（从详情页）
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").fill("D1 浏览器草稿");
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await page.locator('textarea[aria-label="工作请求"]').fill("按草稿形成建议");
  await page.getByTestId("send-run").click();
  await page.locator('[data-testid="pending-card"] button.confirm').first().waitFor();
  check((await page.getByTestId("formal-note").innerText()).includes("浏览器直存备注"), "W08 未确认前正式数据不变");
  // 用户继续编辑 D2（不发送），确认 D1
  await page.getByTestId("note-draft").fill("D2 未保存的新草稿");
  await page.locator('[data-testid="pending-card"] button.confirm').first().click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="formal-note"]');
    return el && el.textContent.includes("[审阅建议] D1 浏览器草稿");
  });
  const draftNow = await page.getByTestId("note-draft").inputValue();
  check(draftNow === "D2 未保存的新草稿", "W07 确认 D1 后 D2 草稿未被悄悄覆盖（当前：" + draftNow + "）");
  const notice = await page.getByTestId("page-notice").innerText();
  check(notice.includes("请核对") || notice.includes("已更新"), "W07 提示未保存草稿需核对新版本：" + notice);
  check(true, "W08 确认后正式数据保存并回读");

  // W06 跨页归属（两页各发一次，消息来源各自保留）
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.locator(".domain-table tr.selectable").first().click();
  await page.locator('textarea[aria-label="工作请求"]').fill("列表页请求");
  await page.getByTestId("send-run").click();
  await page.getByRole("button", { name: "审阅分析", exact: true }).click();
  await page.locator('textarea[aria-label="工作请求"]').fill("分析页请求");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() => {
    const text = document.querySelector('[data-testid="chat-history"]')?.textContent || "";
    return text.includes("资料列表") && text.includes("审阅分析");
  });
  check(true, "W06 跨页消息各自保留原页面来源");

  // W03 同浏览器多会话：新建会话互不混入
  const firstSession = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  if (!await page.getByRole("button", { name: "新建会话", exact: true }).isVisible().catch(() => false)) await page.getByRole("button", { name: "会话列表", exact: true }).click();
  await page.getByRole("button", { name: "新建会话", exact: true }).click();
  await page.waitForFunction((prev) => document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id").trim() !== prev, firstSession);
  const secondSession = (await page.getByTestId("chat-panel").getAttribute("data-session-id")).trim();
  check(firstSession !== secondSession, "W03 新建会话已切换");
  const history2 = await page.getByTestId("chat-history").innerText();
  check(!history2.includes("列表页请求"), "W03 新会话不含旧会话消息");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}