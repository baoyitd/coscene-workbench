// CF-WO-016：页面直接候选的拒绝留痕与页面找回（本机合成夹具）。
async page => {
  const checks=[],errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.status()>=500)errors.push(`${r.status()} ${r.url()}`)});
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  if(await page.getByRole('textbox',{name:'账号'}).isVisible().catch(()=>false)){
    await page.getByRole('textbox',{name:'账号'}).fill('alice');
    await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');
    await page.getByRole('button',{name:'登录',exact:true}).click();
  }
  await page.getByRole('button',{name:'资料详情',exact:true}).click();
  await page.getByTestId('note-draft').fill('页面直接拒绝留痕');
  await page.getByTestId('more-page-ops').evaluate(el=>{el.open=true});
  await page.getByTestId('page-run-suggest_note').click();
  const card=page.getByTestId('page-run-card').filter({hasText:'待确认'}).last();
  await card.getByTestId('activity-reject').waitFor({timeout:30000});
  await card.getByRole('button',{name:'修改建议'}).click();
  check(await card.getByRole('textbox',{name:'修订值'}).inputValue()==='页面直接拒绝留痕','页面候选支持就地修订并还原原草稿');
  await card.getByRole('button',{name:'取消',exact:true}).click();
  await card.getByTestId('activity-reject').click();
  await card.getByRole('textbox',{name:'不采用原因'}).fill('页面拒绝留痕');
  await card.getByRole('button',{name:'确认不采用',exact:true}).click();
  await page.waitForFunction(()=>Array.from(document.querySelectorAll('[data-testid="page-run-card"]'))
    .some(card=>card.dataset.status==='rejected' && card.textContent.includes('页面拒绝留痕')),null,{timeout:30000});
  await page.getByTestId('activity-history').evaluate(el=>{el.open=true});
  const history=page.getByTestId('activity-history');
  check((await history.innerText()).includes('页面拒绝留痕') && (await history.innerText()).includes('决定人：') && (await history.innerText()).includes('决定时间：'),'页面完成记录展示拒绝原因和决定元数据');
  await page.screenshot({path:'output/wo016-resume-review-page-reject.png'});
  check(errors.length===0,'无页面异常或5xx');
  return {checks,errors};
}
