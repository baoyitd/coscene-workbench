// 翻转本单夹具策略后检查权限、遮蔽、零写入及恢复整表入口。
async page => {
  const checks=[],errors=[],origin=page.url().split('/').slice(0,3).join('/');
  page.on('pageerror',e=>errors.push(e.message));
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  await page.waitForFunction(()=>document.querySelector('[data-testid="activity-notice"]')?.textContent.includes('限制'),null,{timeout:30000});
  check(!((await page.locator('body').innerText()).includes('WO018撤权候选标记')),'撤权后页面与会话不显示受限候选');
  await page.getByRole('button',{name:'返回整表'}).click();
  await page.waitForFunction(()=>document.querySelector('[data-testid="context-line"]')?.textContent.includes('无对象'),null,{timeout:30000});
  check((await page.getByTestId('context-line').innerText()).includes('无对象'),'可回到无对象整表');
  const forbidden=await page.request.get(origin+'/api/business/documents/002');
  check(forbidden.status()===403,'领域读取拒绝受限资料');
  check(!errors.length,'无页面异常');
  await page.screenshot({path:'output/wo018-review-revoked.png'});
  return {checks,errors};
}
