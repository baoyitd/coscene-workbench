// 真实重启后核验修订链与 pending 找回、确认及正式回读。
async page => {
  const errors=[],checks=[];
  page.on('pageerror',e=>errors.push(e.message));
  const check=(ok,label)=>{if(!ok)throw Error(label);checks.push(label)};
  await page.reload({waitUntil:'domcontentloaded'});
  await page.getByRole('button',{name:'资料详情',exact:true}).click();
  await page.getByTestId('note-draft').waitFor();
  const origin=page.url().split('/').slice(0,3).join('/');
  const session=await page.getByTestId('chat-panel').getAttribute('data-session-id');
  const view=await(await page.request.get(`${origin}/api/sessions/${session}`)).json();
  const run=view.runs.find(item=>item.prompt==='WO016重启修订候选');
  check(run?.action?.status==='pending' && run.action.payload.note==='[审阅建议] 重启待确认修订','进程重启后找回新 pending');
  const chain=await(await page.request.get(`${origin}/api/actions/${run.action.id}/history`)).json();
  check(chain.actions.length===2 && chain.actions[0].status==='superseded' && chain.actions[1].id===run.action.id,'旧版终态不进入待处理');
  const before=await(await page.request.get(`${origin}/api/business/documents/001`)).json();
  const result=await page.request.post(`${origin}/api/actions/${run.action.id}/decision`,{data:{decision:'confirm'}});
  check(result.ok() && (await result.json()).status==='committed','新候选确认成功');
  const after=await(await page.request.get(`${origin}/api/business/documents/001`)).json();
  check(after.note==='[审阅建议] 重启待确认修订' && Number(after.version)===Number(before.version)+1,'领域正式回读一次');
  check(!errors.length,'无页面异常');
  return {checks,errors};
}
