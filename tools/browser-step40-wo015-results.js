// 两域只读结果业务化展示；校验结果事实、重载及跨页。
// 来源撤权/恢复由独占夹具执行器另行操作并验证，不在此脚本内宣称覆盖。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.status()>=500)errors.push(`${r.status()} ${r.url()}`)});
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  await page.setViewportSize({width:1440,height:900});
  if(await page.getByRole('textbox',{name:'账号'}).isVisible().catch(()=>false)){
    await page.getByRole('textbox',{name:'账号'}).fill('alice');
    await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');
    await page.getByRole('button',{name:'登录',exact:true}).click();
  }
  const catalog=await(await page.request.get(origin+'/api/catalog')).json();
  const review=catalog.package_id==='review_lab';
  check(review||catalog.package_id==='pricing_lab','识别领域');
  if(review){
    await page.getByRole('button',{name:'资料列表',exact:true}).click();
    const row=page.locator('tr.selectable').first();await row.waitFor();await row.click();
    await page.waitForFunction(()=>document.querySelector('[data-testid="context-line"]')?.textContent.includes('001'));
  }else{
    await page.getByRole('button',{name:'报价看板',exact:true}).click();
    await page.locator('table.domain-table tbody tr').first().waitFor();
  }
  const session=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  await page.getByTestId('chat-advanced').evaluate(el=>{el.open=true});
  await page.getByTestId('mode-explicit').check();
  await page.getByTestId('scene-select').selectOption(review?'review_lab.read_document':'pricing_lab.board_summary');
  await page.getByRole('textbox',{name:'工作请求'}).fill('业务化结果展示检查');await page.getByTestId('send-run').click();
  const result=page.getByTestId(review?'document-result':'board-result');await result.waitFor({timeout:30000});
  const view=await(await page.request.get(origin+'/api/sessions/'+session)).json();
  const run=view.runs.find(item=>item.prompt==='业务化结果展示检查'),value=run?.result?.value;
  check(run?.status==='succeeded'&&!run.action,'只读运行成功且没有候选');
  const text=await result.innerText();
  if(review){
    check(text.includes(value.document.title)&&text.includes(value.document.note)&&text.includes(String(value.compliance.length)), '资料标题、备注及长度取自领域事实');
    check((await result.locator('.result-summary span').count())===3,'资料摘要芯片可见');
  }else{
    check(text.includes(`共 ${value.count} 条`)&&text.includes('低于成本')&&text.includes('毛利过薄'),'报价摘要与分组事实可见');
    const table=result.getByRole('table',{name:'各报价折后毛利'});
    for(const [id,margin] of Object.entries(value.margins)){
      const row=table.locator('tbody tr').filter({hasText:id});
      check((await row.innerText()).includes(String(margin)),`报价 ${id} 毛利与领域事实一致`);
    }
    check(!(await result.innerText()).includes('status_note')&&!(await result.innerText()).includes('low_margin'),'默认内容不暴露内部字段名');
    await result.locator('summary').click();
    const explanation=await result.innerText();
    const translated=value.margin_note.replace(/low_margin=/g,'毛利过薄=').replace(/margins=/g,'毛利明细=').replace(/risk=/g,'低于成本=');
    check(explanation.includes(translated)&&!explanation.includes('low_margin='),'可展开领域口径的业务化说明，阈值与原事实一致');
  }
  await page.screenshot({path:`output/wo015-result-${review?'review':'pricing'}.png`});
  await page.getByRole('button',{name:review?'资料详情':'报价编辑',exact:true}).click();
  check(await result.isVisible(),'跨页仍可查看原回答结构');
  check((await page.getByTestId('chat-panel').getAttribute('data-session-id'))===session,'跨页仍为原会话');
  await page.reload();await page.getByTestId('chat-panel').waitFor();await result.waitFor({timeout:30000});
  check((await page.getByTestId('chat-panel').getAttribute('data-session-id'))===session,'刷新后原会话及结构化回答找回');
  check(errors.length===0,'无页面异常或5xx');
  return {checks,errors,domain:review?'review':'pricing',session,run:run.id};
}
