// 构造修订后的待确认候选，供本单隔离夹具真实重启后找回。
async page => {
  const errors=[],checks=[];
  page.on('pageerror',e=>errors.push(e.message));
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  await page.getByRole('button',{name:'资料详情',exact:true}).click();
  const prior=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  if(!await page.getByRole('button',{name:'新建会话',exact:true}).isVisible().catch(()=>false))
    await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByRole('button',{name:'新建会话',exact:true}).click();
  await page.waitForFunction(old=>{
    const id=document.querySelector('[data-testid="chat-panel"]')?.getAttribute('data-session-id');
    return id && id!==old;
  },prior);
  if(await page.getByText('我的会话（仅本人可见）').isVisible())await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByTestId('note-draft').fill('重启初始草稿');
  if(await page.getByTestId('draft-stale-hint').isVisible().catch(()=>false))await page.getByTestId('acknowledge-stale').click();
  await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});
  await page.getByTestId('mode-explicit').check();
  await page.getByTestId('scene-select').selectOption('review_lab.suggest_note');
  await page.getByRole('textbox',{name:'工作请求'}).fill('WO016重启修订候选');
  await page.getByTestId('send-run').click();
  const card=page.locator('[data-testid="pending-card"][data-status="pending"]').last();
  await card.getByRole('button',{name:'修改建议'}).waitFor({timeout:30000});
  await card.getByRole('button',{name:'修改建议'}).click();
  await card.getByRole('textbox',{name:'修订值'}).fill('重启待确认修订');
  await page.waitForFunction(()=>document.querySelector('[data-testid="amend-preview"]')?.textContent.includes('修订值：重启待确认修订'),null,{timeout:30000});
  await card.getByRole('button',{name:'应用修订'}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="pending-card"][data-status="pending"]')?.textContent.includes('修订链'),null,{timeout:30000});
  const origin=page.url().split('/').slice(0,3).join('/');
  const session=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  const view=await(await page.request.get(`${origin}/api/sessions/${session}`)).json();
  const run=view.runs.find(item=>item.prompt==='WO016重启修订候选');
  const chain=await(await page.request.get(`${origin}/api/actions/${run.action.id}/history`)).json();
  check(chain.actions.length===2 && chain.actions[0].status==='superseded' && chain.actions[1].status==='pending','已形成旧版替换与新待确认');
  check(!errors.length,'无页面异常');
  return {checks,errors,session,run:run.id,action:run.action.id};
}
