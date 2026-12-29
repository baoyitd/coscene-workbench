// 整改验证 步骤5（F06）：报价页切换对象的草稿隔离与恢复、普通直存后版本更新、
// 后续 Chat 请求使用新版本（不再误报过期）、发送到服务端的快照核验。
// 在 pricing-lab 实例页面执行（bob 已登录）。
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

  await page.getByRole("button", { name: "报价编辑", exact: true }).click();
  await page.getByTestId("discount-draft").waitFor();
  const before = await api("/api/business/quotes/Q101");

  // F06-2：Q101 输入草稿后切到 Q102——显示 Q102 自己的正式值，不带入前一对象草稿
  await page.getByTestId("discount-draft").fill("12");
  await page.getByTestId("quote-select").selectOption("Q102");
  const q102Draft = await page.getByTestId("discount-draft").inputValue();
  check(q102Draft === "5", "F06-2 切换对象后草稿为新对象正式值（Q102=5%，当前：" + q102Draft + "）");
  const switchNotice = await page.getByTestId("page-notice").innerText();
  check(switchNotice.includes("已切换"), "F06-2 切换对象有明确提示：" + switchNotice);
  // 切回 Q101：此前的未保存草稿可恢复（不悄悄丢弃）
  await page.getByTestId("quote-select").selectOption("Q101");
  const backDraft = await page.getByTestId("discount-draft").inputValue();
  check(backDraft === "12", "F06-2 切回后原对象草稿可恢复（当前：" + backDraft + "）");

  // F06-3：普通直存（标记已复核）成功后更新页面对象与版本
  await page.getByTestId("mark-reviewed").click();
  await page.waitForFunction((previous) =>
    document.querySelector('[data-testid="formal-quote"]')?.textContent.includes(`v${Number(previous) + 1}`),
    before.version);
  const formalAfter = await page.getByTestId("formal-quote").innerText();
  check(formalAfter.includes(`v${Number(before.version) + 1}`),
        "F06-3 直存成功后页面更新对象与版本：" + formalAfter);

  // 后续 Chat 请求使用实际新版本（若仍发旧版本会被服务端 409 拒绝）
  let sentBody = null;
  page.on("request", (request) => {
    if (request.url().includes("/turns") && request.method() === "POST") {
      try { sentBody = request.postDataJSON(); } catch { /* ignore */ }
    }
  });
  // CF-WO-011：默认入口为工作助手；显式选场景先在高级选项中切换
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("pricing_lab.check_quote");
  await page.locator('textarea[aria-label="工作请求"]').fill("F06-3 直存后的只读请求");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="chat-history"]')?.textContent.includes("毛利"));
  check(sentBody && sentBody.page.object.version === String(Number(before.version) + 1),
        "F06-3 直存后请求使用新版本快照：" + JSON.stringify(sentBody && sentBody.page.object));
  const history = await page.getByTestId("chat-history").innerText();
  check(!history.includes("报价已被更新") && !history.includes("旧版本"),
        "F06-3 直存后的请求不再误报过期");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
