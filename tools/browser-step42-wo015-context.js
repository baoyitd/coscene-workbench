// 当前会话历史来源与隔离说明：真实运行/来源，独立合成夹具。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  await page.setViewportSize({width:1440,height:900});
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.status()>=500)errors.push(`${r.status()} ${r.url()}`)});
  const check=(v,s)=>{if(!v)throw Error(s);checks.push(s)};
  if(await page.getByRole('textbox',{name:'账号'}).isVisible().catch(()=>false)){
    await page.getByRole('textbox',{name:'账号'}).fill('alice');
    await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');
    await page.getByRole('button',{name:'登录',exact:true}).click();
  }
  const catalog=await(await page.request.get(origin+'/api/catalog')).json();
  const review=catalog.package_id==='review_lab',domain=review?'review':'pricing';
  check(review||catalog.package_id==='pricing_lab','识别领域');
  const sid=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  await page.getByRole('button',{name:'会话列表'}).click();
  await page.locator('.session-privacy summary').click();
  check((await page.locator('.session-privacy').innerText()).includes('候选仅发起人可确认'),'可查看会话与候选隔离说明');
  await page.screenshot({path:`output/wo015-privacy-${domain}.png`});
  await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByRole('button',{name:review?'资料详情':'报价编辑',exact:true}).click();
  await page.getByTestId(review?'note-draft':'discount-draft').waitFor();
  const send=async(scene,prompt,testId)=>{
    await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});
    await page.getByTestId('mode-explicit').check();
    await page.getByTestId('scene-select').selectOption(scene);
    await page.getByRole('textbox',{name:'工作请求'}).fill(prompt);await page.getByTestId('send-run').click();
    await page.getByTestId(testId).last().waitFor({timeout:30000});
    return (await(await page.request.get(origin+'/api/sessions/'+sid)).json()).runs.find(x=>x.prompt===prompt);
  };
  const first=await send(review?'review_lab.remote_verify':'pricing_lab.check_quote','来源提示第一问',review?'remote-verify-result':'quote-check-result');
  check(first?.status==='succeeded','第一页面真实只读运行完成');
  check(await page.getByTestId('cross-page-history').count()===0,'空历史不伪称跨页');
  await page.getByRole('button',{name:review?'资料概览':'报价看板',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="context-line"]')?.textContent.includes('无对象'));
  if(!review){
    await page.setViewportSize({width:1280,height:720});
    const table=page.getByRole('region',{name:'报价表格（可用左右方向键滚动）'});
    const size=await table.evaluate(el=>({client:el.clientWidth,scroll:el.scrollWidth}));
    if(size.scroll<=size.client)throw Error('窄桌面报价表未提供局部横向滚动');
    await table.focus();await page.keyboard.press('End');
    await page.waitForFunction(()=>document.querySelector('.quote-table-wrap')?.scrollLeft>0,null,{timeout:3000});
    await table.locator('tbody tr').first().locator('summary').click();
    if(!await table.getByRole('button',{name:'定位报价并继续工作'}).isVisible())throw Error('行内操作不可达');
    await table.locator('tbody tr').first().locator('summary').click();
    await table.evaluate(el=>{el.scrollLeft=0});
    await page.setViewportSize({width:1440,height:900});
  }
  const second=await send(review?'review_lab.overview_digest':'pricing_lab.board_summary','来源提示第二问',review?'overview-result':'board-result');
  const view=await(await page.request.get(origin+'/api/sessions/'+sid)).json();
  const selected=(second?.snapshot?.history_ids||[]).map(id=>view.messages.find(m=>m.id===id)).filter(Boolean);
  check(selected.some(m=>m.run_id===first.id&&m.page_id===first.page_id),'服务端本次实际选入第一页面来源');
  const hint=page.locator('.message.user').filter({hasText:'来源提示第二问'}).getByTestId('cross-page-history');
  const previousLabel=review?'资料详情':'报价编辑';
  await hint.waitFor({timeout:10000});check((await hint.innerText()).includes(previousLabel),'界面按本次受理历史明示跨页来源');
  await hint.scrollIntoViewIfNeeded();
  if(!await hint.evaluate(el=>{const r=el.getBoundingClientRect(),h=el.closest('.history').getBoundingClientRect();return r.top>=h.top&&r.bottom<=h.bottom}))
    throw Error('跨页提示未完整显示于对话滚动区');
  await page.screenshot({path:`output/wo015-cross-${domain}.png`});
  await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByRole('button',{name:'新建会话',exact:true}).click();
  await page.waitForFunction(id=>document.querySelector('[data-testid="chat-panel"]')?.getAttribute('data-session-id')!==id,sid);
  check(await page.getByTestId('cross-page-history').count()===0,'切换新会话不混入旧来源');
  await page.getByTestId('session-select').selectOption(sid);
  await page.waitForFunction(id=>document.querySelector('[data-testid="chat-panel"]')?.getAttribute('data-session-id')===id,sid);
  await hint.waitFor({timeout:10000});check((await hint.innerText()).includes(previousLabel),'切回原会话按原记录恢复来源');
  check(errors.length===0,'无页面异常或5xx');
  return {checks,errors,domain,session:sid,first:first.id,second:second.id};
}
