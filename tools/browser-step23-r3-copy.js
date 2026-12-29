// 浏览器验证 R3（CF-WO-009 R3-01）：公共界面模型来源文案如实——
// 登录页不再声称“不连接真实模型”、助手标题与外壳徽章为中性表述；
// 一次普通页面流程与一次对话流程（含模型替身路由回合）照常可用；
// 本机合成数据与本机模型协议替身。行为（会话/路由/业务/确认）不变。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const apiGet = async (path) => {
    const response = await page.request.get(origin + path);
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };

  // ---- 登录页（未登录态）：中性表述，不再无条件声称未连接真实模型 ----
  await page.goto(origin + "/", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  check(await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false), "登录页可见");
  const loginText = await page.locator(".login-card").innerText();
  check(loginText.includes("本机环境"), "登录页眉为中性“本机环境”");
  check(loginText.includes("以服务端装配配置为准"), "登录提示说明来源以装配配置为准");
  check(!loginText.includes("不连接真实模型"), "登录页不再声称“不连接真实模型”");
  check(!loginText.includes("合成数据"), "登录页不再无条件宣称合成数据");

  // ---- 登录并核验外壳徽章 ----
  await page.getByRole("textbox", { name: "账号" }).fill("alice");
  await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  const brand = await page.locator(".brand").innerText();
  check(brand.includes("领域智能工作台"), "外壳名称为中性“领域智能工作台”");
  check(!brand.includes("代码场景替身"), "外壳不再无条件宣称代码场景替身");

  // ---- 普通页面流程：详情页直存（不新增 Chat 消息）----
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await page.getByTestId("note-draft").fill("R3 文案核验备注");
  await page.getByTestId("direct-save").click();
  await page.waitForFunction(() => document.querySelector('[data-testid="page-notice"]')?.textContent.includes("普通页面保存成功"));
  check((await page.getByTestId("formal-note").innerText()).includes("R3 文案核验备注"), "普通页面保存照常可用");

  // ---- 对话流程一：显式只读场景，助手标题为中性“工作助手” ----
  await page.getByRole("button", { name: "资料列表", exact: true }).click();
  await page.locator(".domain-table tr.selectable").first().click();
  // CF-WO-011：默认入口为工作助手；本流程沿用显式选场景（高级选项内切换）
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-explicit").check();
  await page.getByTestId("send-run").waitFor({ state: "visible" });
  await page.locator('textarea[aria-label="工作请求"]').fill("读取所选资料");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() => document.querySelector('[data-testid="chat-history"]')?.textContent.includes("合规通过"));
  const historyText = await page.getByTestId("chat-history").innerText();
  check(historyText.includes("工作助手"), "助手消息标题存在");
  check(!historyText.includes("场景/模型替身"), "助手标题不再固定标注“场景/模型替身”");

  // ---- 对话流程二：模型协议替身路由回合，同样为中性标题 ----
  const resources = await apiGet("/api/test/model/resources");
  const modelBase = resources.default.base_url;
  check(modelBase.startsWith("http://127.0.0.1:"), "模型端点为本机可信替身：" + modelBase);
  const response = await page.request.post(modelBase + "/test/script", { data: [
    { content: JSON.stringify({ kind: "select", scene_id: "review_lab.read_document", params: {} }) },
  ] });
  check(response.ok(), "替身脚本预置 -> " + response.status());
  await page.getByTestId("chat-advanced").evaluate((el) => { el.open = true; });
  await page.getByTestId("mode-route").click();
  await page.locator('textarea[aria-label="工作请求"]').fill("读取当前资料");
  await page.getByTestId("send-run").click();
  await page.waitForFunction(() => document.querySelectorAll('[data-testid="document-result"]').length >= 2);
  const routeText = await page.getByTestId("chat-history").innerText();
  check(routeText.includes("工作助手") && !routeText.includes("场景/模型替身"),
        "模型路由回合的助手标题同样为中性“工作助手”");

  if (errors.length) throw new Error("页面控制台错误: " + errors.join(" | "));
  return { checks, errors };
}
