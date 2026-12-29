// 本人规则行权限被撤后，混合页面清除对象内容并可返回整表。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  await page.waitForFunction(()=>document.querySelector('[data-testid="activity-notice"]')?.textContent.includes('限制'),null,{timeout:30000});
  check(!(await page.locator('body').innerText()).includes('WO018本人渠道'),'规则撤权后页面不展示原对象');
  await page.getByRole('button',{name:'返回规则整表'}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="context-line"]')?.textContent.includes('无对象'),null,{timeout:30000});
  check(!(await page.locator('body').innerText()).includes('WO018本人渠道'),'返回整表后不泄露已撤权规则');
  check(!errors.length,'无页面异常');
  await page.screenshot({path:'output/wo018-pricing-rule-revoked.png'});
  return {checks,errors};
}
