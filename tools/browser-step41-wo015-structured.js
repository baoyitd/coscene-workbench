// 覆盖两领域可用的只读结构化结果，不使用真实外部资源。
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
  const review=catalog.package_id==='review_lab';
  check(review||catalog.package_id==='pricing_lab','识别领域');
  const session=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  const send=async(scene,prompt,testId)=>{
    await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});
    await page.getByTestId('mode-explicit').check();
    await page.getByTestId('scene-select').selectOption(scene);
    await page.getByRole('textbox',{name:'工作请求'}).fill(prompt);await page.getByTestId('send-run').click();
    const result=page.getByTestId(testId).last();await result.waitFor({timeout:30000});
    const view=await(await page.request.get(origin+'/api/sessions/'+session)).json();
    const run=view.runs.find(item=>item.prompt===prompt);
    check(run?.status==='succeeded'&&!run.action,`${scene} 只读运行成功`);
    return {run,result};
  };
  if(review){
    await page.getByRole('button',{name:'资料概览',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('[data-testid="context-line"]')?.textContent.includes('无对象'));
    const overview=await send('review_lab.overview_digest','补验资料概览结构','overview-result');
    const digest=overview.run.result.value.digest,text=await overview.result.innerText();
    check(text.includes(String(digest.documents))&&text.includes(String(digest.reports)), '概览数量来自领域摘要');
    await page.getByRole('button',{name:'资料详情',exact:true}).click();await page.getByTestId('note-draft').waitFor();
    await page.getByTestId('note-draft').fill('术语预检');
    const before=await(await page.request.get(origin+'/api/business/documents/001')).json();
    const remote=await send('review_lab.remote_verify','补验外部术语结构','remote-verify-result');
    const verdict=remote.run.result.value.remote_verify;
    check((await remote.result.innerText()).includes(String(verdict.length)),'外部校验长度来自领域核验结果');
    const model=(await(await page.request.get(origin+'/api/test/model/resources')).json()).default.base_url;
    await page.request.post(model+'/test/reset');
    await page.request.post(model+'/test/script',{data:[{content:JSON.stringify({kind:'select',scene_id:'review_lab.nl_trial_note',params:{}})}]});
    await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});await page.getByTestId('mode-route').check();
    await page.getByRole('textbox',{name:'工作请求'}).fill('补验备注草稿试算');await page.getByTestId('send-run').click();
    const trial=page.getByTestId('note-trial-result').last();await trial.waitFor({timeout:30000});
    const view=await(await page.request.get(origin+'/api/sessions/'+session)).json();
    const run=view.runs.find(item=>item.prompt==='补验备注草稿试算');
    check(run?.scene_id==='review_lab.nl_trial_note'&&run.result.value.trial==='passed','路由试算按实际选择形成结构卡');
    check((await trial.innerText()).includes('草稿未保存'),'备注试算明确未保存');
    await page.request.post(model+'/test/reset');
    await page.request.post(model+'/test/script',{data:[
      {content:JSON.stringify({kind:'select',scene_id:'review_lab.nl_explain',params:{}})},
      {tool_calls:[{name:'review_lab__read_document',arguments:{id:'001'}}]},
      {tool_calls:[{name:'review_lab__check_compliance',arguments:{note:before.note}}]},
      {content:'合成解释，详情以工具依据为准。'}]});
    await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});await page.getByTestId('mode-route').check();
    await page.getByRole('textbox',{name:'工作请求'}).fill('补验资料解释依据');await page.getByTestId('send-run').click();
    const explanation=page.getByTestId('document-explanation').last();await explanation.waitFor({timeout:30000});
    const explained=(await(await page.request.get(origin+'/api/sessions/'+session)).json()).runs.find(item=>item.prompt==='补验资料解释依据');
    const document=explained?.result?.value?.tool_results?.['review_lab.read_document'];
    await explanation.getByText('资料依据',{exact:true}).click();
    check(document&&document.title===before.title&&(await explanation.innerText()).includes(document.title),'资料解释依据来自实际工具返回');
    await page.getByTestId('note-draft').fill('包含违禁词');
    await page.request.post(model+'/test/reset');
    await page.request.post(model+'/test/script',{data:[{content:JSON.stringify({kind:'select',scene_id:'review_lab.nl_trial_note',params:{}})}]});
    await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});await page.getByTestId('mode-route').check();
    await page.getByRole('textbox',{name:'工作请求'}).fill('补验备注失败试算');await page.getByTestId('send-run').click();
    await page.waitForFunction(()=>Array.from(document.querySelectorAll('[data-testid="note-trial-result"]')).some(node=>node.textContent.includes('未通过')),null,{timeout:30000});
    const failedNote=(await(await page.request.get(origin+'/api/sessions/'+session)).json()).runs.find(item=>item.prompt==='补验备注失败试算');
    check(failedNote?.result?.value?.trial==='failed'&&!failedNote.action,'失败试算如实展示且不产生候选');
    const after=await(await page.request.get(origin+'/api/business/documents/001')).json();
    check(JSON.stringify(before)===JSON.stringify(after),'只读与试算未修改资料正式数据');
  }else{
    await page.getByRole('button',{name:'报价编辑',exact:true}).click();await page.getByTestId('discount-draft').waitFor();
    const before=await(await page.request.get(origin+'/api/business/quotes/Q101')).json();
    const quote=await send('pricing_lab.check_quote','补验报价事实结构','quote-check-result');
    const facts=quote.run.result.value,text=await quote.result.innerText();
    check(text.includes(String(facts.final_price))&&text.includes(String(facts.margin)), '报价价格与毛利来领域步骤');
    const model=(await(await page.request.get(origin+'/api/test/model/resources')).json()).default.base_url;
    await page.request.post(model+'/test/reset');
    await page.request.post(model+'/test/script',{data:[{content:JSON.stringify({kind:'select',scene_id:'pricing_lab.nl_trial_discount',params:{}})}]});
    await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});await page.getByTestId('mode-route').check();
    await page.getByRole('textbox',{name:'工作请求'}).fill('补验折扣草稿试算');await page.getByTestId('send-run').click();
    const trial=page.getByTestId('discount-trial-result').last();await trial.waitFor({timeout:30000});
    const view=await(await page.request.get(origin+'/api/sessions/'+session)).json();
    const run=view.runs.find(item=>item.prompt==='补验折扣草稿试算');
    check(run?.scene_id==='pricing_lab.nl_trial_discount'&&run.result.value.trial==='passed','路由试算按实际选择形成结构卡');
    check((await trial.innerText()).includes(String(run.result.value.margin))&&(await trial.innerText()).includes('草稿未保存'),'折扣试算取领域事实且明确未保存');
    await page.request.post(model+'/test/reset');
    await page.request.post(model+'/test/script',{data:[
      {content:JSON.stringify({kind:'select',scene_id:'pricing_lab.nl_explain_quote',params:{}})},
      {tool_calls:[{name:'pricing_lab__read_quote',arguments:{id:'Q101'}}]},
      {tool_calls:[{name:'pricing_lab__check_margin',arguments:{id:'Q101'}}]},
      {content:'合成报价解释，详情以工具依据为准。'}]});
    await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});await page.getByTestId('mode-route').check();
    await page.getByRole('textbox',{name:'工作请求'}).fill('补验报价解释依据');await page.getByTestId('send-run').click();
    const explanation=page.getByTestId('quote-explanation').last();await explanation.waitFor({timeout:30000});
    const explained=(await(await page.request.get(origin+'/api/sessions/'+session)).json()).runs.find(item=>item.prompt==='补验报价解释依据');
    const margin=explained?.result?.value?.tool_results?.['pricing_lab.check_margin'];
    check(margin&&String(await explanation.innerText()).includes(String(margin.margin)),'报价解释依据来自实际工具返回');
    await page.getByTestId('discount-draft').fill('50');
    await page.request.post(model+'/test/reset');
    await page.request.post(model+'/test/script',{data:[{content:JSON.stringify({kind:'select',scene_id:'pricing_lab.nl_trial_discount',params:{}})}]});
    await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});await page.getByTestId('mode-route').check();
    await page.getByRole('textbox',{name:'工作请求'}).fill('补验折扣失败试算');await page.getByTestId('send-run').click();
    await page.waitForFunction(()=>Array.from(document.querySelectorAll('[data-testid="discount-trial-result"]')).some(node=>node.textContent.includes('未通过')),null,{timeout:30000});
    const failed=(await(await page.request.get(origin+'/api/sessions/'+session)).json()).runs.find(item=>item.prompt==='补验折扣失败试算');
    check(failed?.result?.value?.trial==='failed'&&!failed.action,'失败试算如实展示且不产生候选');
    const after=await(await page.request.get(origin+'/api/business/quotes/Q101')).json();
    check(JSON.stringify(before)===JSON.stringify(after),'只读与试算未修改报价正式数据');
  }
  check(errors.length===0,'无页面异常或5xx');
  const finalView=await(await page.request.get(origin+'/api/sessions/'+session)).json();
  const prompts=review?['补验资料概览结构','补验外部术语结构','补验备注草稿试算','补验资料解释依据','补验备注失败试算']:
    ['补验报价事实结构','补验折扣草稿试算','补验报价解释依据','补验折扣失败试算'];
  const runIds=prompts.map(prompt=>finalView.runs.find(item=>item.prompt===prompt)?.id);
  check(runIds.every(Boolean),'全部测试运行身份可定位');
  return {checks,errors,domain:review?'review':'pricing',session,runIds};
}
