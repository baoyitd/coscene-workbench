// 仅供本轮隔离夹具：先形成资料派生候选，撤权及恢复由调用方操作夹具自有数据库。
async (page) => {
  const checks = [], errors = [], marker = "SOURCE_TEST_REVIEW_002";
  page.on("pageerror", e => errors.push(e.message));
  const check = (v, text) => { if (!v) throw new Error(text); checks.push(text); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  await page.goto(origin + "/documents"); await page.waitForTimeout(600);
  if (await page.getByRole("textbox",{name:"账号"}).isVisible().catch(() => false)) {
    await page.getByRole("textbox",{name:"账号"}).fill("alice");
    await page.getByRole("textbox",{name:"密码"}).fill("Synthetic-Alice-123");
    await page.getByRole("button",{name:"登录",exact:true}).click();
  }
  await page.getByTestId("note-draft").waitFor();
  const resources = await (await page.request.get(origin+"/api/test/model/resources")).json();
  const model=resources.default.base_url;
  await page.request.post(model+"/test/reset");
  await page.request.post(model+"/test/script",{data:[
    {tool_calls:[{name:"review_lab__read_document",arguments:{id:"002"}}]},
    {tool_calls:[{name:"select_scene",arguments:{scene_id:"review_lab.nl_propose_note",params:{note:marker}}}],content:"已形成候选。"}
  ]});
  const doc=await (await page.request.get(origin+"/api/business/documents/001")).json();
  const session=await (await page.request.post(origin+"/api/sessions",{data:{title:"来源保护资料样本"}})).json();
  const response=await page.request.post(`${origin}/api/sessions/${session.id}/turns`,{data:{
    request_id:"wo015-source-review",scene_id:"foundation.assist",prompt:"参考资料二形成备注候选",
    page:{page_id:"review_lab.document",object:{type:"review_lab.document",id:"001",version:doc.version},draft:{},draft_base_version:doc.version},delay_ms:1
  }});
  check(response.status()===202,"资料派生候选已受理");
  const id=(await response.json()).id;
  let run;
  for (let n=0; n<200; n++) {
    run=await (await page.request.get(`${origin}/api/runs/${id}`)).json();
    if (run.status === "waiting_action" && run.action) break;
    await page.waitForTimeout(100);
  }
  check(Boolean(run?.action),"资料候选动作已持久化");
  check(run.action.display.includes(marker),"授权时候选包含来源事实");
  await page.getByRole("button",{name:"退出",exact:true}).click();
  await page.getByRole("textbox",{name:"账号"}).fill("alice");
  await page.getByRole("textbox",{name:"密码"}).fill("Synthetic-Alice-123");
  await page.getByRole("button",{name:"登录",exact:true}).click();
  await page.getByRole("button",{name:"会话列表"}).click();
  await page.getByTestId("session-select").selectOption(session.id);
  await page.waitForFunction(marker=>document.querySelector('[data-testid="pending-card"]')?.textContent.includes(marker),marker,{timeout:30000});
  check(true,"授权时界面展示派生候选");
  console.log(JSON.stringify({checks,errors,session:session.id,run:id,action:run.action.id}));
  return {checks,errors,session:session.id,run:id,action:run.action.id};
}
