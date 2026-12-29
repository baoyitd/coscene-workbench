// 本单资料夹具：构造可选页选中对象的候选及同会话无对象汇总。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  if(await page.getByRole('textbox',{name:'账号'}).isVisible().catch(()=>false)){
    await page.getByRole('textbox',{name:'账号'}).fill('alice');
    await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');
    await page.getByRole('button',{name:'登录',exact:true}).click();
  }
  await page.getByRole('button',{name:'资料协同列表',exact:true}).click();
  const old=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  if(!await page.getByRole('button',{name:'新建会话',exact:true}).isVisible().catch(()=>false))await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByRole('button',{name:'新建会话',exact:true}).click();
  await page.waitForFunction(previous=>{const id=document.querySelector('[data-testid="chat-panel"]')?.getAttribute('data-session-id');return id && id!==previous},old);
  if(await page.getByText('我的会话（仅本人可见）').isVisible())await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByTestId('chat-advanced').evaluate(e=>{e.open=true});await page.getByTestId('mode-explicit').check();
  await page.getByTestId('scene-select').selectOption('review_lab.overview_digest');
  await page.getByRole('textbox',{name:'工作请求'}).fill('撤权前整表');await page.getByTestId('send-run').click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="chat-panel"]')?.textContent.includes('份资料'),null,{timeout:30000});
  await page.getByRole('button',{name:'在本页选中 002'}).click();
  await page.getByRole('textbox',{name:'列表备注草稿'}).fill('WO018撤权候选标记');
  await page.getByTestId('chat-advanced').evaluate(e=>{e.open=true});await page.getByTestId('mode-explicit').check();
  await page.getByTestId('scene-select').selectOption('review_lab.suggest_note');
  await page.getByRole('textbox',{name:'工作请求'}).fill('撤权候选');await page.getByTestId('send-run').click();
  const card=page.locator('[data-testid="pending-card"][data-status="pending"]').last();
  await card.getByRole('button',{name:'确认保存'}).waitFor({timeout:30000});
  const session=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  const state=await(await page.request.get(`${origin}/api/sessions/${session}`)).json();
  const run=state.runs.find(item=>item.prompt==='撤权候选');
  check(run?.action?.status==='pending' && run.snapshot.object.id==='002','候选属于002');
  check(state.runs.some(item=>item.snapshot.object===null),'同会话保留无对象运行');
  return {checks,errors,session,action:run.action.id,run:run.id};
}
