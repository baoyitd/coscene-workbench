// 候选出现后自动滚动，用户主动滚动后不被异步内容变化抢回。
async (page) => {
  const checks = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", response => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (ok, label) => { if (!ok) throw new Error(label); checks.push(label); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  await page.setViewportSize({width:1440, height:900});
  await page.goto(origin + "/documents");
  if (await page.getByRole("textbox", {name:"账号"}).isVisible().catch(() => false)) {
    await page.getByRole("textbox", {name:"账号"}).fill("alice");
    await page.getByRole("textbox", {name:"密码"}).fill("Synthetic-Alice-123");
    await page.getByRole("button", {name:"登录", exact:true}).click();
  }
  await page.getByTestId("note-draft").waitFor();
  const oldSession = await page.getByTestId("chat-panel").getAttribute("data-session-id");
  await page.getByRole("button", {name:"会话列表"}).click();
  await page.getByRole("button", {name:"新建会话",exact:true}).click();
  await page.waitForFunction(previous => {
    const id = document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id");
    return id && id !== previous;
  }, oldSession);
  await page.getByRole("button", {name:"会话列表"}).click();
  await page.getByTestId("note-draft").fill("滚动检查合成备注");
  await page.getByTestId("chat-advanced").evaluate(el => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption("review_lab.suggest_note");
  await page.getByRole("textbox", {name:"工作请求"}).fill("形成滚动检查候选");
  await page.getByTestId("send-run").click();
  const card = page.locator('[data-testid="pending-card"][data-status="pending"]').last();
  await card.locator("button.confirm").waitFor({timeout:30000});
  await page.waitForFunction(() => {
    const el = Array.from(document.querySelectorAll('[data-testid="pending-card"][data-status="pending"]')).at(-1);
    if (!el) return false;
    const box = el.closest('.history').getBoundingClientRect(), r = el.getBoundingClientRect();
    return r.top >= box.top && r.bottom <= box.bottom;
  }, null, {timeout:5000});
  check(true, "候选自动滚入消息区");
  const history = page.getByTestId("chat-history");
  // 合成内容仅用于触发滚动容器尺寸变化，不发送请求或改变业务数据。
  await history.evaluate(el => {
    const extra = document.createElement("div"); extra.style.height = "800px";
    extra.textContent = "合成滚动检查"; el.appendChild(extra);
  });
  await page.waitForFunction(() => {
    const h = document.querySelector('[data-testid="chat-history"]');
    return h.scrollHeight - h.clientHeight - h.scrollTop < 2;
  }, null, {timeout:1000});
  check(true, "短暂跟随异步内容增长");
  await history.hover();
  await page.mouse.wheel(0, -1200);
  await page.waitForFunction(() => document.querySelector('[data-testid="chat-history"]').scrollTop < 5);
  const before = await history.evaluate(el => el.scrollTop);
  await history.evaluate(el => {
    const extra = document.createElement("div"); extra.style.height = "200px"; el.appendChild(extra);
  });
  await page.waitForTimeout(250);
  const after = await history.evaluate(el => el.scrollTop);
  check(Math.abs(after - before) < 5, "用户主动滚动后不抢回底部");
  check(errors.length === 0, "无页面异常或5xx");
  console.log(JSON.stringify({checks, errors}));
  return {checks, errors};
}
