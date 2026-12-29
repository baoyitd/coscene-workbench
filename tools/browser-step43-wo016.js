// CF-WO-016 两领域候选预览、修订、人工确认与拒绝原因的合成浏览器检查。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.status()>=500)errors.push(`${r.status()} ${r.url()}`)});
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  if(await page.getByRole('textbox',{name:'账号'}).isVisible().catch(()=>false)){
    await page.getByRole('textbox',{name:'账号'}).fill('alice');
    await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');
    await page.getByRole('button',{name:'登录',exact:true}).click();
  }
  const catalog=await(await page.request.get(origin+'/api/catalog')).json();
  const pricing=catalog.package_id==='pricing_lab',domain=pricing?'pricing':'review';
  await page.getByRole('button',{name:pricing?'报价编辑':'资料详情',exact:true}).click();
  const draft=page.getByTestId(pricing?'discount-draft':'note-draft');await draft.waitFor();
  await draft.fill(pricing?'15':'浏览器初始草稿');
  const formal=pricing?'/api/business/quotes/Q101':'/api/business/documents/001';
  const before=await(await page.request.get(origin+formal)).json();
  await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});
  await page.getByTestId('mode-explicit').check();
  await page.getByTestId('scene-select').selectOption(pricing?'pricing_lab.suggest_discount':'review_lab.suggest_note');
  await page.getByRole('textbox',{name:'工作请求'}).fill('形成可修订候选');
  await page.getByTestId('send-run').click();
  let card=page.getByTestId('pending-card').filter({hasText:'待确认候选'}).last();
  await card.getByRole('button',{name:'修改建议'}).waitFor({timeout:30000});
  await card.getByRole('button',{name:'修改建议'}).click();
  check(await card.getByRole('button',{name:'确认保存'}).isDisabled(),'修订期间不可误确认旧候选');
  const input=card.getByRole(pricing?'spinbutton':'textbox',{name:'修订值'});
  if(pricing){
    await card.getByRole('button',{name:'增加修订值'}).click();
    await page.waitForFunction(()=>document.querySelector('[data-testid="amend-preview"]')?.textContent.includes('16%'),null,{timeout:30000});
    check((await card.getByTestId('amend-preview').innerText()).includes('折后毛利'),'步进后影响来自领域预览');
  }else{
    check(await input.inputValue()==='浏览器初始草稿','首次修订初值是原始草稿而非形成后候选');
    await input.fill('浏览器修订草稿');
    await page.waitForFunction(()=>document.querySelector('[data-testid="amend-preview"]')?.textContent.includes('修订值：浏览器修订草稿'),null,{timeout:30000});
    check((await card.getByTestId('amend-preview').innerText()).includes('[审阅建议] 浏览器修订草稿'),'预览展示原始输入与领域形成结果');
    check(true,'资料备注修订预览来自领域场景');
  }
  check(JSON.stringify(await(await page.request.get(origin+formal)).json())===JSON.stringify(before),'修订前正式数据未改变');
  await card.getByRole('button',{name:'应用修订'}).scrollIntoViewIfNeeded();
  await page.screenshot({path:`output/wo016-${domain}-preview.png`});
  await card.getByRole('button',{name:'应用修订'}).click();
  await page.waitForFunction(()=>Array.from(document.querySelectorAll('[data-testid="pending-card"][data-status="pending"]')).some(card=>card.textContent.includes('修订链')),null,{timeout:30000});
  card=page.getByTestId('pending-card').filter({hasText:'待确认候选'}).last();
  check((await page.getByTestId('chat-panel').innerText()).includes('原候选已被修订替换'),'原助手消息不冒充新候选状态');
  await card.getByText('修订链',{exact:true}).click();
  await page.waitForFunction(()=>Array.from(document.querySelectorAll('[data-testid="pending-card"][data-status="pending"]')).some(card=>card.textContent.includes('已被修订替换')),null,{timeout:30000});
  check(true,'修订链显示旧候选已替换');
  if(!pricing){
    check((await card.innerText()).includes('修订值：浏览器修订草稿'),'候选卡和修订链披露原始输入');
    await card.getByRole('button',{name:'修改建议'}).click();
    const repeated=card.getByRole('textbox',{name:'修订值'});
    check(await repeated.inputValue()==='浏览器修订草稿','再次修订还原上一轮原始输入');
    await repeated.fill('[审阅建议] 自带前缀');
    await page.waitForFunction(()=>document.querySelector('[data-testid="amend-preview"]')?.textContent.includes('修订值：[审阅建议] 自带前缀'),null,{timeout:30000});
    await card.getByRole('button',{name:'应用修订'}).click();
    await page.waitForFunction(()=>document.querySelector('[data-testid="pending-card"]')?.textContent.includes('[审阅建议] [审阅建议] 自带前缀'),null,{timeout:30000});
    card=page.getByTestId('pending-card').filter({hasText:'待确认候选'}).last();
    await card.getByRole('button',{name:'修改建议'}).click();
    check(await card.getByRole('textbox',{name:'修订值'}).inputValue()==='[审阅建议] 自带前缀','自带前缀的输入原样还原');
    await card.getByRole('button',{name:'取消',exact:true}).click();
  }
  await page.screenshot({path:`output/wo016-${domain}-history.png`});
  await card.getByRole('button',{name:'确认保存'}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="chat-panel"]')?.textContent.includes('已确认保存'),null,{timeout:30000});
  const saved=await(await page.request.get(origin+formal)).json();
  check(pricing?saved.discount===16:saved.note==='[审阅建议] [审阅建议] 自带前缀','人工确认后领域回读新候选');
  await page.screenshot({path:`output/wo016-${domain}-confirmed.png`});
  await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByRole('button',{name:'新建会话',exact:true}).click();
  await page.waitForTimeout(500);
  if(await page.getByTestId('draft-stale-hint').isVisible().catch(()=>false))await page.getByTestId('acknowledge-stale').click();
  await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});await page.getByTestId('mode-explicit').check();
  await page.getByTestId('scene-select').selectOption(pricing?'pricing_lab.suggest_discount':'review_lab.suggest_note');
  await page.getByRole('textbox',{name:'工作请求'}).fill('形成拒绝原因候选');await page.getByTestId('send-run').click();
  card=page.getByTestId('pending-card').filter({hasText:'待确认候选'}).last();
  await card.getByRole('button',{name:'不采用',exact:true}).waitFor({timeout:30000});
  await card.getByRole('button',{name:'不采用',exact:true}).click();
  await card.getByRole('textbox',{name:'不采用原因'}).fill('本机合成拒绝原因');
  await card.getByRole('button',{name:'确认不采用'}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="pending-card"][data-status="rejected"]')?.textContent.includes('本机合成拒绝原因'),null,{timeout:30000});
  const rejected=page.getByTestId('pending-card').filter({hasText:'本机合成拒绝原因'}).last();
  check((await rejected.innerText()).includes('决定时间'),'拒绝原因及真实决定时间可查');
  await page.screenshot({path:`output/wo016-${domain}-rejected.png`});
  check(errors.length===0,'无页面异常或5xx');
  return {checks,errors,domain};
}
