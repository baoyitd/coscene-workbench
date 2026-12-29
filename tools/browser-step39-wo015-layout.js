// 报价底部 Chat 布局与可访问性：使用干净隔离夹具和合成数据。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.status()>=500)errors.push(`${r.status()} ${r.url()}`)});
  const check=(v,s)=>{if(!v)throw Error(s);checks.push(s)};
  await page.setViewportSize({width:1440,height:900});await page.waitForTimeout(600);
  if(await page.getByRole('textbox',{name:'账号'}).isVisible().catch(()=>false)){
    await page.getByRole('textbox',{name:'账号'}).fill('alice');await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');await page.getByRole('button',{name:'登录',exact:true}).click();
  }
  await page.getByRole('button',{name:'报价看板',exact:true}).click();
  const row=page.locator('.domain-table tbody tr').first();await row.locator('summary').click();await row.getByRole('button',{name:'定位报价并继续工作'}).click();
  await page.getByTestId('discount-draft').waitFor();
  const before=await(await page.request.get(origin+'/api/business/quotes/Q101')).json();
  await page.getByTestId('discount-draft').fill('15');await page.getByTestId('chat-advanced').evaluate(e=>{e.open=true});
  await page.getByTestId('mode-explicit').check();await page.getByTestId('scene-select').selectOption('pricing_lab.suggest_discount');
  const send=page.getByTestId('send-run');
  check(await send.evaluate(el=>{const r=el.getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return hit===el||el.contains(hit)}),'高级设置展开时发送可点击');
  await page.getByRole('textbox',{name:'工作请求'}).fill('底部布局验收候选');await send.click();
  const card=page.locator('[data-testid="pending-card"][data-status="pending"]').last();await card.locator('button.confirm').waitFor({timeout:30000});
  const s=await page.getByTestId('chat-panel').getAttribute('data-session-id'),v=await(await page.request.get(origin+'/api/sessions/'+s)).json(),r=v.runs.find(x=>x.prompt==='底部布局验收候选');
  check(r?.action&&Number(before.discount)!==Number(r.action.payload.discount),'领域旧值与建议值不同');
  check((await card.locator('.candidate-diff del').innerText()).includes(String(before.discount)) && (await card.locator('.candidate-diff strong').innerText()).includes(String(r.action.payload.discount)),'差异与领域事实对应');
  const after=await(await page.request.get(origin+'/api/business/quotes/Q101')).json();check(before.discount===after.discount&&before.version===after.version,'确认前正式数据不变');
  check(!(await page.getByTestId('chat-advanced').evaluate(e=>e.open))&&await page.getByTestId('mode-explicit').isChecked(),'请求受理后设置收起且选择保留');
  await page.waitForFunction(()=>{const e=document.querySelector('[data-testid="pending-card"][data-status="pending"]');if(!e)return false;const a=e.getBoundingClientRect(),b=e.closest('.history').getBoundingClientRect();return a.top>=b.top&&a.bottom<=b.bottom},null,{timeout:5000});
  const geometry=await page.evaluate(()=>{const q=s=>{const e=document.querySelector(s),r=e?.getBoundingClientRect();return r&&{top:r.top,bottom:r.bottom,height:r.height}};return {viewport:innerHeight,domain:q('[data-testid="domain-page"]'),chat:q('[data-testid="chat-panel"]'),history:q('[data-testid="chat-history"]'),card:q('[data-testid="pending-card"][data-status="pending"]'),form:q('.chat-card form'),input:q('textarea[aria-label="工作请求"]'),send:q('[data-testid="send-run"]')}});
  const inside=(a,b)=>a&&b&&a.top>=b.top-1&&a.bottom<=b.bottom+1;
  check(geometry.domain.top>=0&&geometry.domain.bottom<=geometry.viewport&&geometry.chat.top>=0&&geometry.chat.bottom<=geometry.viewport,'业务页与底部 Chat 在视口');
  check(inside(geometry.card,geometry.history)&&inside(geometry.input,geometry.form)&&inside(geometry.send,geometry.form)&&inside(geometry.form,geometry.chat),'候选、输入和发送均未裁切');
  const domain=page.getByTestId('domain-page');const scroll=await domain.evaluate(e=>{e.scrollTop=e.scrollHeight;return {top:e.scrollTop,client:e.clientHeight,scroll:e.scrollHeight}});
  check(scroll.scroll<=scroll.client||scroll.top>0,'业务内容可独立滚动到末尾');
  const chat=page.getByTestId('chat-panel'),handle=page.getByRole('separator',{name:'调整工作助手高度'}),h0=(await chat.boundingBox()).height,b=await handle.boundingBox();
  await page.mouse.move(b.x+b.width/2,b.y+b.height/2);await page.mouse.down();await page.mouse.move(b.x+b.width/2,b.y+b.height/2+40,{steps:5});await page.mouse.up();await page.waitForTimeout(200);
  const h1=(await chat.boundingBox()).height;check(h1<h0-10,'向下拖动顶部把手缩小 Chat');
  const b2=await handle.boundingBox();await page.mouse.move(b2.x+b2.width/2,b2.y+b2.height/2);await page.mouse.down();await page.mouse.move(b2.x+b2.width/2,b2.y+b2.height/2-40,{steps:5});await page.mouse.up();await page.waitForTimeout(200);
  const h2=(await chat.boundingBox()).height;check(h2>h1+10,'向上拖动顶部把手扩大 Chat');
  await page.getByRole('button',{name:'收起工作助手'}).click();check(await page.getByRole('button',{name:'展开工作助手'}).isVisible(),'底部可折叠');await page.getByRole('button',{name:'展开工作助手'}).click();
  check(await page.getByRole('textbox',{name:'工作请求'}).isVisible(),'底部可恢复');
  await page.setViewportSize({width:390,height:844});await page.waitForTimeout(600);
  check(await page.evaluate(()=>document.documentElement.scrollWidth===document.documentElement.clientWidth),'窄屏无横向溢出');
  check(!errors.length,'无页面异常或5xx');return {checks,errors,before:before.discount,proposed:r.action.payload.discount,geometry,heights:[h0,h1,h2]};
}
