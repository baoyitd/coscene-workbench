// CF-WO-015：两领域定位、草稿归属、底部 Chat、会话面板轮询及真实候选状态。
// 必须由本轮隔离夹具执行；只使用合成数据与其本机替身。
async (page) => {
  const checks = [], errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, text) => { if (!condition) throw new Error(text); checks.push(text); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const login = async () => {
    await page.waitForTimeout(600);
    if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
      await page.getByRole("textbox", { name: "账号" }).fill("alice");
      await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
      await page.getByRole("button", { name: "登录", exact: true }).click();
    }
  };
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(origin + "/list");
  await login();
  await page.locator('.domain-table tr.selectable').first().waitFor();
  const second = page.locator('.domain-table tr.selectable').nth(1);
  const secondId = (await second.locator('td').first().innerText()).trim();
  await second.locator('summary').click();
  await second.getByRole('button', {name: '定位资料并继续工作'}).click();
  await page.waitForFunction((id) => document.querySelector('[data-testid="context-line"]')?.textContent.includes(id), secondId);
  check((await page.getByTestId('context-line').innerText()).includes('来自资料列表'), 'A 资料行定位绑定原对象（裁定2）');
  await page.getByTestId('note-draft').fill('对象二草稿');
  await page.getByRole('button', {name: '资料列表', exact: true}).click();
  const first = page.locator('.domain-table tr.selectable').first();
  await first.locator('summary').click();
  await first.getByRole('button', {name: '定位资料并继续工作'}).click();
  await page.waitForFunction(() => document.querySelector('[data-testid="context-line"]')?.textContent.includes('对象 001'));
  check((await page.getByTestId('note-draft').inputValue()) !== '对象二草稿', '对象一不混入对象二草稿');
  await page.getByRole('button', {name: '资料列表', exact: true}).click();
  const again = page.locator('.domain-table tr.selectable').nth(1);
  await again.locator('summary').click();
  await again.getByRole('button', {name: '定位资料并继续工作'}).click();
  await page.waitForFunction((id) => document.querySelector('[data-testid="context-line"]')?.textContent.includes(id), secondId);
  check((await page.getByTestId('note-draft').inputValue()) === '对象二草稿', '切回对象二保留其未保存草稿');
  await page.getByRole('button', {name: '审阅分析', exact: true}).click();
  await page.getByRole('button', {name: '收起工作助手'}).click();
  check(await page.getByRole('button', {name: '展开工作助手'}).isVisible(), 'bottom Chat 可折叠');
  await page.getByRole('button', {name: '展开工作助手'}).click();
  const handle = page.getByRole('separator', {name: '调整工作助手高度'});
  const initialHeight = await page.getByTestId('chat-panel').getAttribute('style');
  await handle.focus(); await page.keyboard.press('ArrowUp');
  check((await page.getByTestId('chat-panel').getAttribute('style')) !== initialHeight, 'bottom Chat 可调整高度');
  await page.getByRole('button', {name: '会话列表'}).click();
  check(await page.getByText('我的会话（仅本人可见）').isVisible(), 'B 会话面板可用');
  await page.getByRole('button', {name:'新建会话',exact:true}).click();
  await page.waitForTimeout(300);
  const requests = [];
  const selectedSession = await page.getByTestId('chat-panel').getAttribute('data-session-id');
  const marker = (request) => { if (request.url().includes('/api/sessions/') && request.method() === 'GET') requests.push(request.url()); };
  page.on('request', marker);
  await page.waitForTimeout(1400);
  const opened = requests.filter((url) => !url.endsWith('/' + selectedSession)).length;
  check(opened > 0, '面板打开时读取其他本人会话');
  await page.getByRole('button', {name: '会话列表'}).click();
  await page.waitForTimeout(700);
  requests.length = 0;
  await page.waitForTimeout(1400);
  check(requests.filter((url) => !url.endsWith('/' + selectedSession)).length === 0, '面板关闭后停止其他会话轮询');
  page.off('request', marker);
  await page.getByRole('button', {name: '收起工作助手'}).click();
  await page.reload();
  await page.getByRole('button', {name: '展开工作助手'}).waitFor();
  await page.setViewportSize({width:390,height:844});
  await page.getByTestId('assistant-fab').waitFor({state:'visible'});
  await page.getByTestId('assistant-fab').click();
  await page.waitForTimeout(500);
  check(await page.evaluate(() => document.activeElement?.getAttribute('aria-label') === '工作请求'), '窄屏折叠持久态可由浮动入口展开并聚焦');
  await page.setViewportSize({width:1440,height:900});
  check(!(await page.getByTestId('assistant-fab').isVisible()), '桌面浮动入口保持隐藏');
  check(errors.length === 0, '无页面异常或5xx');
  console.log(JSON.stringify({checks, errors}));
  return {checks, errors};
}
