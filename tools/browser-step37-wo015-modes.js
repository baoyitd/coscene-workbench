// 两领域 A/B/C/D 主要交互；截图只记录合成夹具的实际界面。
async (page) => {
  const checks = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", response => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (ok, name) => { if (!ok) throw new Error(name); checks.push(name); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  await page.setViewportSize({width:1440,height:900});
  await page.waitForTimeout(700);
  if (await page.getByRole("textbox", {name:"账号"}).isVisible().catch(() => false)) {
    await page.getByRole("textbox", {name:"账号"}).fill("alice");
    await page.getByRole("textbox", {name:"密码"}).fill("Synthetic-Alice-123");
    await page.getByRole("button", {name:"登录",exact:true}).click();
  }
  const catalog = await (await page.request.get(origin + "/api/catalog")).json();
  const review = catalog.package_id === "review_lab";
  const domain = review ? "review" : "pricing";
  const oldSession = await page.getByTestId("chat-panel").getAttribute("data-session-id");
  if (!await page.getByRole("button", {name:"新建会话",exact:true}).isVisible().catch(() => false)) {
    await page.getByRole("button", {name:"会话列表"}).click();
  }
  await page.getByRole("button", {name:"新建会话",exact:true}).click();
  await page.waitForFunction(previous => {
    const id = document.querySelector('[data-testid="chat-panel"]')?.getAttribute("data-session-id");
    return id && id !== previous;
  }, oldSession);
  if (await page.getByText("我的会话（仅本人可见）").isVisible()) {
    await page.getByRole("button", {name:"会话列表"}).click();
  }
  const sessionId = await page.getByTestId("chat-panel").getAttribute("data-session-id");
  if (review) {
    await page.getByRole("button",{name:"资料列表",exact:true}).click();
    await page.locator(".domain-table tr.selectable").first().locator("summary").click();
    await page.getByRole("button",{name:"定位资料并继续工作"}).click();
    await page.getByTestId("note-draft").waitFor();
    await page.getByTestId("note-draft").fill("模式验证草稿");
  } else {
    await page.getByRole("button",{name:"报价看板",exact:true}).click();
    await page.locator(".domain-table tbody tr").first().locator("summary").click();
    await page.getByRole("button",{name:"定位报价并继续工作"}).click();
    await page.getByTestId("discount-draft").waitFor();
    await page.getByTestId("discount-draft").fill("15");
  }
  check((await page.getByTestId("context-line").innerText()).includes("来自"), "A 行内定位对象页（C-02 裁定2）");
  const objectId = review ? "001" : "Q101";
  const objectPath = review ? `/api/business/documents/${objectId}` : `/api/business/quotes/${objectId}`;
  const beforeResponse = await page.request.get(origin + objectPath);
  check(beforeResponse.ok(), "C 正式对象可读取");
  const formalBefore = await beforeResponse.json();
  const objectType = review ? "review_lab.document" : "pricing_lab.quote";
  const pageId = review ? "review_lab.document" : "pricing_lab.quote";
  const priorPageResponse = await page.request.get(`${origin}/api/pages/${pageId}/runs?object_type=${objectType}&object_id=${objectId}`);
  check(priorPageResponse.ok(), "C 已读取取证对象活动");
  const priorPageRuns = await priorPageResponse.json();
  check(Array.isArray(priorPageRuns.runs) && !priorPageRuns.runs.some(run => run.action?.status === "pending"),
    "C 取证对象没有其他在途候选");
  await page.screenshot({path:`output/wo015-modes/${domain}-A.png`});
  await page.getByRole("button",{name:"会话列表"}).click();
  check(await page.getByText("我的会话（仅本人可见）").isVisible(),"B 会话面板（C-02 现场处置5）");
  await page.screenshot({path:`output/wo015-modes/${domain}-B.png`});
  await page.getByRole("button",{name:"会话列表"}).click();
  await page.getByTestId("chat-advanced").evaluate(e=>{e.open=true});
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("scene-select").selectOption(review ? "review_lab.suggest_note" : "pricing_lab.suggest_discount");
  await page.getByRole("textbox",{name:"工作请求"}).fill("形成模式验证候选");
  await page.getByTestId("send-run").click();
  const card=page.locator('[data-testid="pending-card"][data-status="pending"]').last();
  await card.locator("button.confirm").waitFor({timeout:30000});
  const afterResponse = await page.request.get(origin + objectPath);
  const conversationResponse = await page.request.get(`${origin}/api/sessions/${sessionId}`);
  check(afterResponse.ok() && conversationResponse.ok(), "C 正式对象及会话可回读");
  const formalAfter = await afterResponse.json();
  const conversation = await conversationResponse.json();
  const run = conversation.runs.find(item => item.prompt === "形成模式验证候选");
  const field = review ? "note" : "discount";
  check(formalBefore.version === formalAfter.version && formalBefore[field] === formalAfter[field],
    "C 确认前领域正式数据不变（C-02 裁定3）");
  check(run?.action?.status === "pending" && run.action.payload?.[field] != null && formalBefore[field] != null
    && String(run.action.payload[field]) !== String(formalBefore[field]),
    "C 领域候选与正式值确实不同");
  check(await card.locator(".candidate-diff del").count() > 0 && await card.locator(".candidate-diff strong").count() > 0,
    "C 真实旧值与候选新值形成差异预览");
  const oldValue = (await card.locator(".candidate-diff del").first().innerText()).trim();
  const newValue = (await card.locator(".candidate-diff strong").first().innerText()).trim();
  const displayValue = value => review ? String(value) : `${value}%`;
  check(oldValue === displayValue(formalBefore[field]) && newValue === displayValue(run.action.payload[field])
    && oldValue !== newValue, "C 截图差异与领域新旧值一致");
  check((await card.locator(".candidate-diff").innerText()).includes(review ? "备注" : "折扣"),
    "C 候选差异使用领域业务名称");
  if (!review) {
    const trial = [...run.steps].reverse().find(step => step.tool === "pricing_lab.check_margin"
      && step.status === "succeeded" && step.input?.id === run.action.target.id
      && step.output?.discount === run.action.payload.discount);
    const impact = await card.locator('.candidate-impact').innerText();
    if (!trial || !impact.includes(String(trial.output.final_price)) || !impact.includes(String(trial.output.margin)))
      throw Error("候选影响未采用与冻结折扣和目标一致的领域试算");
  }
  await page.waitForFunction(() => {
    const el = Array.from(document.querySelectorAll('[data-testid="pending-card"][data-status="pending"]')).at(-1);
    if (!el) return false;
    const r = el.getBoundingClientRect(), box = el.closest('.history').getBoundingClientRect();
    return r.top >= box.top && r.bottom <= box.bottom;
  }, null, {timeout: 5000});
  check(true, "C 候选卡在对话滚动区完整可见");
  await page.screenshot({path:`output/wo015-modes/${domain}-C.png`});
  await card.getByRole("button",{name:"不采用"}).click();
  await card.getByRole("button",{name:"确认不采用",exact:true}).click();
  const rejected=page.locator('[data-testid="pending-card"][data-status="rejected"]').last();
  await rejected.waitFor({timeout:30000});
  await rejected.getByText("动作详情",{exact:true}).click();
  await page.waitForTimeout(500);
  check((await rejected.innerText()).includes("不采用"),"D 拒绝与动作详情（C-03 裁定5）");
  await page.screenshot({path:`output/wo015-modes/${domain}-D.png`});
  check(errors.length===0,"无页面异常或5xx");
  console.log(JSON.stringify({checks,errors,domain}));
  return {checks,errors,domain};
}
