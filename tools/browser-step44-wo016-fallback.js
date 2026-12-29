// CF-WO-016：仅针对本单隔离报价库低毛利合成样本的真实浏览器检查。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.status()>=500)errors.push(`${r.status()} ${r.url()}`)});
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  const waitCardText=async text=>page.waitForFunction(value=>
    Array.from(document.querySelectorAll('[data-testid="pending-card"][data-status="pending"]'))
      .some(card=>card.textContent.includes(value)),text,{timeout:30000});
  await page.setViewportSize({width:1440,height:1000});
  if(await page.getByRole('textbox',{name:'账号'}).isVisible().catch(()=>false)){
    await page.getByRole('textbox',{name:'账号'}).fill('alice');
    await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');
    await page.getByRole('button',{name:'登录',exact:true}).click();
  }
  const catalog=await(await page.request.get(origin+'/api/catalog')).json();
  check(catalog.package_id==='pricing_lab','使用隔离报价领域');
  const priorSession=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByRole('button',{name:'新建会话',exact:true}).click();
  await page.waitForFunction(previous=>{
    const current=document.querySelector('[data-testid="chat-panel"]')?.getAttribute('data-session-id');
    return current && current!==previous;
  },priorSession);
  if(await page.getByText('我的会话（仅本人可见）').isVisible())await page.getByRole('button',{name:'会话列表'}).click();
  await page.getByRole('button',{name:'报价编辑',exact:true}).click();
  await page.getByTestId('discount-draft').fill('3');
  const before=await(await page.request.get(origin+'/api/business/quotes/Q101')).json();
  check(before.discount===3 && before.cost===8950 && before.base_price===10000,'合成低毛利样本');
  await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});
  await page.getByTestId('mode-explicit').check();
  await page.getByTestId('scene-select').selectOption('pricing_lab.suggest_discount');
  await page.getByRole('textbox',{name:'工作请求'}).fill('低毛利修订验证');
  await page.getByTestId('send-run').click();
  let card=page.locator('[data-testid="pending-card"][data-status="pending"]').last();
  await card.getByRole('button',{name:'修改建议'}).waitFor({timeout:30000});
  await card.getByRole('button',{name:'修改建议'}).click();
  check(await card.getByRole('button',{name:'确认保存'}).isDisabled(),'编辑期间不能确认旧候选');
  await card.getByRole('spinbutton',{name:'修订值'}).fill('10');
  await page.waitForFunction(()=>{
    const p=document.querySelector('[data-testid="amend-preview"]');
    return p?.textContent.includes('以修订值 10% 经毛利试算') && p.textContent.includes('调整候选为 5%');
  },null,{timeout:30000});
  const preview=await card.getByTestId('amend-preview').innerText();
  check(preview.includes('毛利过薄') && preview.includes('折后毛利'),'预览明示请求10%、候选5%、调整原因与领域试算');
  check(JSON.stringify(await(await page.request.get(origin+'/api/business/quotes/Q101')).json())===JSON.stringify(before),'确认前正式数据未变');
  await card.getByTestId('amend-preview').scrollIntoViewIfNeeded();
  await page.screenshot({path:'output/wo016-resume-pricing-fallback-preview.png'});
  await card.getByRole('button',{name:'应用修订'}).click();
  await waitCardText('调整候选为 5%');
  card=page.locator('[data-testid="pending-card"][data-status="pending"]').last();
  check((await card.innerText()).includes('以修订值 10% 经毛利试算') && (await card.innerText()).includes('毛利过薄'),'新候选卡明确输入、实际值与调整原因');
  await card.getByText('修订链',{exact:true}).click();
  await waitCardText('已被修订替换');
  check((await card.innerText()).includes('调整候选为 5%'),'修订链留存领域形成说明');
  await card.getByText('修订链',{exact:true}).scrollIntoViewIfNeeded();
  await page.screenshot({path:'output/wo016-resume-pricing-fallback-chain.png'});
  await card.getByRole('button',{name:'确认保存'}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="chat-panel"]')?.textContent.includes('已确认保存'),null,{timeout:30000});
  const after=await(await page.request.get(origin+'/api/business/quotes/Q101')).json();
  check(after.discount===5 && after.version!==before.version,'确认仅写入领域调整后的5%');
  check(errors.length===0,'无页面异常或5xx');
  return {checks,errors};
}
