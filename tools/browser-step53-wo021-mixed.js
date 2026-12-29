// CF-WO-021：在本轮隔离夹具逐域检查未改动、编辑、确认与失败记录。
async page => {
  const checks = [], errors = [], requests = [];
  const origin = page.url().split('/').slice(0,3).join('/');
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', response => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().split('?')[0] === origin + '/api/runs') {
      try { requests.push(request.postDataJSON()); } catch { errors.push('无法解析场景请求'); }
    }
  });
  const check = (condition, name) => { if (!condition) throw Error(name); checks.push(name); };
  if (await page.getByRole('textbox', {name:'账号'}).isVisible().catch(() => false)) {
    await page.getByRole('textbox', {name:'账号'}).fill('alice');
    await page.getByRole('textbox', {name:'密码'}).fill('Synthetic-Alice-123');
    await page.getByRole('button', {name:'登录', exact:true}).click();
  }
  const catalog = await (await page.request.get(origin + '/api/catalog')).json();
  const pricing = catalog.package_id === 'pricing_lab';
  const id = pricing ? 'Q101' : '001', scene = pricing ? 'suggest_discount' : 'suggest_note';
  const field = pricing ? 'discount' : 'note', formal = pricing ? 10 : '原始备注';
  const business = pricing ? '/api/business/quotes/Q101' : '/api/business/documents/001';
  await page.getByRole('button', {name:pricing?'报价协同看板':'资料协同列表', exact:true}).click();
  await page.getByRole('button', {name:`在本页选中 ${id}`}).click();
  await page.waitForFunction(id => document.querySelector('[data-testid="context-line"]')?.textContent.includes(id), id);
  await page.getByTestId('more-page-ops').locator('summary').click();
  await page.getByTestId(`page-run-${scene}`).click();
  const card = page.locator('[data-testid="page-run-card"][data-status="waiting_action"]').last();
  await card.waitFor({timeout:30000});
  const first = requests.at(-1);
  check(first.page.draft[field] === formal && first.page.draft_base_version === '1', '未改动输入提交初值及真实基准');
  check((await card.innerText()).includes('以页面草稿') && (await card.innerText()).includes('与当前正式值相同'), '候选显示草稿来源及正式值相同');
  check((await card.getByTestId('run-status-badge').innerText()).includes('待确认'), '待确认状态徽标');
  check((await (await page.request.get(origin + business)).json())[field] === formal, '确认前正式值不变');
  await card.getByTestId('activity-confirm').click();
  await page.waitForFunction(({field,expected}) => fetch(location.origin + (field==='discount'?'/api/business/quotes/Q101':'/api/business/documents/001'))
    .then(r=>r.json()).then(row => row[field] === expected && row.version === '2'),
    {field, expected:pricing?10:'[审阅建议] 原始备注'}, {timeout:30000});
  check(true, '人工确认后正式数据回读');
  await page.waitForFunction(() => document.querySelector('[data-testid="context-line"]')?.textContent.includes('v2'), null, {timeout:30000});
  await page.getByRole('button', {name:`在本页选中 ${id}`}).click();
  const draft = page.getByRole(pricing?'spinbutton':'textbox', {name:pricing?'看板折扣草稿':'列表备注草稿'});
  await draft.fill(pricing?'15':'编辑后的备注');
  await page.getByTestId(`page-run-${scene}`).click();
  const edited = page.locator('[data-testid="page-run-card"][data-status="waiting_action"]').last();
  await edited.waitFor({timeout:30000});
  const editedRequest = requests.at(-1);
  check(editedRequest.page.draft[field] === (pricing?15:'编辑后的备注') && editedRequest.page.draft_base_version === '2', '编辑值与新基准如实提交');
  check((await edited.innerText()).includes('以页面草稿') && !(await edited.innerText()).includes('与当前正式值相同'), '编辑候选来源无虚假相同标记');
  if (pricing) {
    await draft.fill('0');
    await page.getByTestId(`page-run-${scene}`).click();
    await page.waitForFunction(() => document.querySelector('[data-testid="activity-history"] [data-testid="page-run-card"][data-status="failed"]'), null, {timeout:30000});
    const history = page.getByTestId('activity-history');
    check((await history.locator('summary').first().innerText()).includes('运行记录（'), '历史名称为运行记录');
    await history.locator('summary').first().click();
    const failure = history.locator('[data-testid="page-run-card"][data-status="failed"]').last();
    check((await failure.getByTestId('run-status-badge').innerText()) === '失败', '失败记录状态徽标');
  }
  check(errors.length === 0, '无浏览器异常或 5xx');
  return {domain:pricing?'pricing':'review', checks, errors};
}
