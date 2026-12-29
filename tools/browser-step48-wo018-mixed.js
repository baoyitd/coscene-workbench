// 可选对象混合页面：整表、行级候选与跳转退路，均使用本单合成夹具。
async page => {
  const errors=[],checks=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.status()>=500)errors.push(`${r.status()} ${r.url()}`)});
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  if(await page.getByRole('textbox',{name:'账号'}).isVisible().catch(()=>false)){
    await page.getByRole('textbox',{name:'账号'}).fill('alice');
    await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');
    await page.getByRole('button',{name:'登录',exact:true}).click();
  }
  const catalog=await(await page.request.get(origin+'/api/catalog')).json();
  const pricing=catalog.package_id==='pricing_lab';
  await page.getByRole('button',{name:pricing?'报价协同看板':'资料协同列表',exact:true}).click();
  const context=page.getByTestId('context-line');
  await page.waitForFunction(()=>document.querySelector('[data-testid="context-line"]')?.textContent.includes('无对象'),null,{timeout:30000});
  await page.getByTestId('more-page-ops').locator('summary').click();
  await page.getByTestId(pricing?'page-run-board_summary':'page-run-overview_digest').click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="page-run-card"][data-status="succeeded"]'),null,{timeout:30000});
  check((await context.innerText()).includes('无对象'),'整表请求无对象成功');
  const id=pricing?'Q101':'001';
  await page.getByRole('button',{name:`在本页选中 ${id}`}).click();
  await page.waitForFunction(id=>document.querySelector('[data-testid="context-line"]')?.textContent.includes(id),id,{timeout:30000});
  if(pricing){
    const open=await page.getByTestId('more-page-ops').evaluate(e=>e.open);
    if(!open)await page.getByTestId('more-page-ops').locator('summary').click();
    await page.getByTestId('page-run-check_quote').click();
    await page.waitForFunction(()=>Array.from(document.querySelectorAll('[data-testid="page-run-card"][data-status="succeeded"]')).some(card=>card.textContent.includes('当前折扣下折后')),null,{timeout:30000});
    check(true,'选中行在同页完成只读毛利试算');
  }else{
    const open=await page.getByTestId('more-page-ops').evaluate(e=>e.open);
    if(!open)await page.getByTestId('more-page-ops').locator('summary').click();
    await page.getByTestId('page-run-read_document').click();
    await page.waitForFunction(()=>Array.from(document.querySelectorAll('[data-testid="page-run-card"][data-status="succeeded"]')).some(card=>card.textContent.includes('资料 001')),null,{timeout:30000});
    check(true,'选中行在同页完成只读查询');
  }
  const draft=page.getByRole(pricing?'spinbutton':'textbox',{name:pricing?'看板折扣草稿':'列表备注草稿'});
  await draft.fill(pricing?'15':'同页行级草稿');
  await page.getByRole('button',{name:`在本页选中 ${pricing?'Q102':'002'}`}).click();
  await page.getByRole('button',{name:`在本页选中 ${id}`}).click();
  check(await draft.inputValue()===(pricing?'15':'同页行级草稿'),'切换行后原对象草稿按原基准恢复');
  await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});
  await page.getByTestId('mode-explicit').check();
  await page.getByTestId('scene-select').selectOption(pricing?'pricing_lab.suggest_discount':'review_lab.suggest_note');
  await page.getByRole('textbox',{name:'工作请求'}).fill('同页形成行级候选');
  await page.getByTestId('send-run').click();
  const card=page.locator('[data-testid="pending-card"][data-status="pending"]').last();
  await card.getByRole('button',{name:'确认保存'}).waitFor({timeout:30000});
  check((await context.innerText()).includes(id),'选中对象绑定同页请求');
  const before=await(await page.request.get(origin+(pricing?'/api/business/quotes/Q101':'/api/business/documents/001'))).json();
  check(pricing?before.discount===10:before.note==='原始备注','候选未确认时正式数据不变');
  await page.screenshot({path:`output/wo018-${pricing?'pricing':'review'}-mixed.png`});
  await card.getByRole('button',{name:'确认保存'}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="chat-panel"]')?.textContent.includes('已确认保存'),null,{timeout:30000});
  const after=await(await page.request.get(origin+(pricing?'/api/business/quotes/Q101':'/api/business/documents/001'))).json();
  check(pricing?after.discount===15:after.note==='[审阅建议] 同页行级草稿','人工确认后领域正式回读');
  await page.getByRole('button',{name:'查看整表',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="context-line"]')?.textContent.includes('无对象'),null,{timeout:30000});
  await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});
  check(await page.getByTestId('scene-select').inputValue()===(pricing?'pricing_lab.board_summary':'review_lab.overview_digest'),'回到整表后显式场景回到无对象场景');
  await page.getByRole('button',{name:pricing?'定位报价并继续工作':'定位资料并继续工作'}).first().click();
  await page.waitForFunction(expected=>location.pathname===expected,pricing?'/quotes':'/documents',{timeout:30000});
  check(true,'原定位对象页退路仍可用');
  check(!errors.length,'无页面异常或5xx');
  return {checks,errors,domain:pricing?'pricing':'review'};
}
