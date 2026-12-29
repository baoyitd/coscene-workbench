// 以真实 UI 双击候选确认，核对回执提示与业务版本。
async (page) => {
  const checks = [], errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const check = (condition, label) => { if (!condition) throw new Error(label); checks.push(label); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  await page.goto(origin + "/documents"); await page.waitForTimeout(600);
  if (await page.getByRole("textbox", {name:"账号"}).isVisible().catch(() => false)) {
    await page.getByRole("textbox", {name:"账号"}).fill("alice");
    await page.getByRole("textbox", {name:"密码"}).fill("Synthetic-Alice-123");
    await page.getByRole("button", {name:"登录",exact:true}).click();
  }
  await page.getByTestId("note-draft").waitFor();
  await page.getByTestId("note-draft").fill("并发确认合成备注");
  const before = await (await page.request.get(origin + "/api/business/documents/001")).json();
  await page.getByTestId("chat-advanced").evaluate(el => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await page.getByRole("textbox", {name:"工作请求"}).fill("形成待确认备注");
  await page.getByTestId("send-run").click();
  const card = page.locator('[data-testid="pending-card"][data-status="pending"]', {hasText:"并发确认合成备注"}).first();
  await card.locator("button.confirm").waitFor();
  const unchanged = await (await page.request.get(origin + "/api/business/documents/001")).json();
  check(unchanged.version === before.version && unchanged.note === before.note, "确认前正式数据未变");
  const requests=[];
  page.on("request", request => { if(request.method() === "POST" && request.url().includes("/decision")) requests.push(request.url()); });
  await card.locator("button.confirm").dblclick({delay:50});
  await page.waitForFunction(() => document.querySelector('[data-testid="formal-note"]')?.textContent.includes("并发确认合成备注"), null, {timeout:30000});
  const after = await (await page.request.get(origin + "/api/business/documents/001")).json();
  check(Number(after.version) === Number(before.version) + 1, "双击只形成一次业务版本变更");
  check(requests.length === 1, "界面屏蔽同一动作并发点击");
  check((await page.getByTestId("formal-note").innerText()).includes(`v${after.version}`), "页面从领域服务回读正确版本");
  check((await page.locator(".decision-toast").innerText()).includes("已确认保存"), "确认提示不误报失败");
  check(errors.length === 0, "无页面异常");
  console.log(JSON.stringify({checks, errors}));
  return {checks, errors};
}
