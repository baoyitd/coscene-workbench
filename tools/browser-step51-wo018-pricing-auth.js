// 报价领域的真实行权限探针：两个合成账号、本人规则与他人规则。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  const bobLogin=await page.request.post(origin+'/api/auth/login',{form:{username:'bob',password:'Synthetic-Bob-123'}});
  check(bobLogin.ok(),'第二名合成用户独立登录');
  const other=await page.request.post(origin+'/api/domain/operations/pricing_lab.create_rule',{data:{channel:'WO018他人渠道三',ceiling:30}});
  check(other.ok(),'第二用户创建私有规则');
  const rule=await other.json();
  await page.request.post(origin+'/api/auth/logout');
  await page.reload({waitUntil:'domcontentloaded'});
  await page.getByRole('textbox',{name:'账号'}).waitFor({timeout:30000});
  await page.getByRole('textbox',{name:'账号'}).fill('alice');
  await page.getByRole('textbox',{name:'密码'}).fill('Synthetic-Alice-123');
  await page.getByRole('button',{name:'登录',exact:true}).click();
  await page.getByRole('button',{name:'规则协同列表',exact:true}).waitFor({timeout:30000});
  const own=await page.request.post(origin+'/api/domain/operations/pricing_lab.create_rule',{data:{channel:'WO018本人渠道',ceiling:20}});
  check(own.ok(),'当前用户创建本人规则');
  await page.getByRole('button',{name:'规则协同列表',exact:true}).click();
  await page.getByRole('button',{name:'在本页选中 WO018本人渠道'}).waitFor({timeout:30000});
  check(!(await page.locator('body').innerText()).includes('WO018他人渠道'),'列表不展示他人规则');
  await page.getByTestId('more-page-ops').locator('summary').click();
  await page.getByTestId('page-run-rules_overview').click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="page-run-card"][data-status="succeeded"]')?.textContent.includes('本人可见规则共 1 条'),null,{timeout:30000});
  check(true,'无对象整表仅统计本人规则');
  const forged=await page.request.post(origin+'/api/runs',{data:{request_id:'wo018-forged-rule',scene_id:'pricing_lab.suggest_ceiling',
    page:{page_id:'pricing_lab.rules_mixed',object:{type:'pricing_lab.discount_rule',id:rule.id,version:rule.version},
      draft:{ceiling:25},draft_base_version:rule.version},delay_ms:5}});
  check(forged.status()===404,'伪造他人行目标被领域拒绝');
  await page.getByRole('button',{name:'在本页选中 WO018本人渠道'}).click();
  check((await page.getByTestId('context-line').innerText()).includes('对象'),'本人行可绑定同页上下文');
  const ownRule=await own.json();
  await page.screenshot({path:'output/wo018-pricing-rule-auth.png'});
  check(!errors.length,'无页面异常');
  return {checks,errors,own:ownRule.id};
}
