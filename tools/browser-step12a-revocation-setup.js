// CF-WO-002 R2-02 步骤12a：产生页面活动与未保存草稿（随后由夹具脚本翻转合成策略）。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");

  await page.goto(origin + "/documents", { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  if (await page.getByRole("textbox", { name: "账号" }).isVisible().catch(() => false)) {
    await page.getByRole("textbox", { name: "账号" }).fill("alice");
    await page.getByRole("textbox", { name: "密码" }).fill("Synthetic-Alice-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
  }
  await page.getByTestId("note-draft").waitFor();
  // 页面直接运行候选并确认：产生含回执的活动记录
  if (!await page.getByTestId("page-run-suggest_note").isVisible().catch(() => false)) await page.getByTestId("more-page-ops").locator("summary").click();
  await page.getByTestId("page-run-suggest_note").click();
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"][data-status="waiting_action"]'));
  await page.getByTestId("activity-confirm").first().click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-testid="formal-note"]');
    return el && el.textContent.includes("[审阅建议]");
  });
  check(true, "R2-02 页面活动已产生（已确认候选含回执）");
  // 输入未保存草稿（验证权限变化后草稿不受清动作影响）
  await page.getByTestId("note-draft").fill("权限变化期间的未保存草稿");
  check(true, "R2-02 未保存草稿已输入");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
