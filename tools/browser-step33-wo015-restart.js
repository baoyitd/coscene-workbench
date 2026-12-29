// 本轮隔离夹具：待确认动作重启找回与重复确认的回读。
async (page) => {
  const checks = [], errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const check = (value, label) => { if (!value) throw new Error(label); checks.push(label); };
  await page.reload({waitUntil:"domcontentloaded"});
  await page.getByRole("button", {name:"资料详情", exact:true}).click();
  await page.getByTestId("note-draft").waitFor();
  const origin = page.url().split("/").slice(0,3).join("/");
  const session = await page.getByTestId("chat-panel").getAttribute("data-session-id");
  const view = await (await page.request.get(`${origin}/api/sessions/${session}`)).json();
  const run = view.runs.find((item) => item.prompt === "为重启恢复准备的候选");
  check(run?.action?.status === "pending", "真实重启后原会话找回待确认动作");
  const before = await (await page.request.get(`${origin}/api/business/documents/001`)).json();
  const actionUrl = `${origin}/api/actions/${run.action.id}/decision`;
  const decisions = await Promise.all([1,2].map(() => page.request.post(actionUrl, {data:{decision:"confirm"}})));
  const results = await Promise.all(decisions.map((response) => response.json()));
  check(decisions.every((response) => response.ok()), "并发重复确认都返回成功回执");
  check(results.filter((result) => result.replayed).length === 1, "并发重复确认仅一次实际提交");
  const saved = await (await page.request.get(`${origin}/api/business/documents/001`)).json();
  check(Number(saved.version) === Number(before.version) + 1, "正式版本只推进一次");
  // 并发确认由测试直接调用 API，不触发页面本地刷新信号；重载后验证权威回读。
  await page.reload({waitUntil:"domcontentloaded"});
  await page.waitForFunction((version) => document.querySelector('[data-testid="formal-note"]')?.textContent.includes(`v${version}`), saved.version, {timeout:30000});
  check(true, "重载页面从领域服务回读实际版本");
  check(!errors.length, "无页面异常");
  console.log(JSON.stringify({checks, errors}));
  return {checks, errors};
}
