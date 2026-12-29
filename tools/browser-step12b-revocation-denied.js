// CF-WO-002 R2-02 步骤12b：领域明确拒绝（403）后——旧活动被清除、显示可理解
// 状态；受限期间隐藏草稿，恢复后由 step12c 验证草稿仍保留。
// 本步骤前夹具脚本已把资料 001 的合成策略改为受限。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };

  // 轮询遇到 403：旧候选/回执不得继续显示，出现权限提示
  await page.waitForFunction(() =>
    !document.querySelector('[data-testid="page-run-card"]'), undefined, { timeout: 10000 });
  check(true, "R2-02 403 后旧活动（候选/回执）不再显示");
  await page.getByTestId("activity-notice").waitFor({ timeout: 10000 });
  const notice = await page.getByTestId("activity-notice").innerText();
  check(notice.includes("限制") && notice.includes("找回"),
        "R2-02 显示可理解的权限变化提示：" + notice);
  check((await page.getByTestId("note-draft").count()) === 0,
        "R2-02 受限对象的草稿输入暂时隐藏，避免泄漏");
  const body = await page.locator("body").innerText();
  check(!body.includes("权限变化期间的未保存草稿") && !body.includes("[审阅建议]"),
        "R2-02 受限时页面不显示草稿与先前正式内容");
  // 页面不再把旧候选当作可处理结果
  check((await page.getByTestId("activity-confirm").count()) === 0
        && (await page.getByTestId("activity-reject").count()) === 0,
        "R2-02 不再显示可操作的旧候选按钮");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
