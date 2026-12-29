// CF-WO-002 R2-02 步骤12c：恢复允许后按领域规则可再次找回（本步骤前夹具脚本
// 已把资料 001 的合成策略改回 normal）。并回归单条轮询：恢复后请求速率正常。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  let activityRequests = 0;
  page.on("request", (req) => {
    if (req.url().includes("/api/pages/") && req.url().includes("/runs")) activityRequests += 1;
  });

  // 恢复允许：活动记录重新找回、提示消失
  await page.waitForFunction(() =>
    document.querySelector('[data-testid="page-run-card"]'), undefined, { timeout: 10000 });
  check(true, "R2-02 恢复访问后原活动按领域规则重新找回");
  await page.waitForFunction(() =>
    !document.querySelector('[data-testid="activity-notice"]'), undefined, { timeout: 10000 });
  check(true, "R2-02 权限提示在恢复后消失");
  // CF-WO-011 R1：已完成记录默认折叠——展开后回执仍在（找回数据不丢失）
  await page.getByTestId("activity-history").evaluate((el) => { el.open = true; });
  const cardTexts = await page.locator('[data-testid="page-run-card"]').allInnerTexts();
  check(cardTexts.some((text) => text.includes("已保存")),
        "R2-02 找回的活动包含此前已保存的回执");
  const draft = await page.getByTestId("note-draft").inputValue();
  check(draft === "权限变化期间的未保存草稿", "R2-02 恢复后未保存草稿仍保留");
  // 单条轮询回归：恢复后 2 秒内请求数仍为正常速率
  await page.waitForTimeout(1000);
  const start = activityRequests;
  await page.waitForTimeout(2000);
  const rate = activityRequests - start;
  check(rate >= 2 && rate <= 8, `R2-02 恢复后轮询仍为单链（2 秒 ${rate} 次）`);
  // 正式数据仍由领域服务回读
  const doc = await page.request.get(origin + "/api/business/documents/001").then((r) => r.json());
  check(doc.note.includes("[审阅建议]"), "R2-02 正式数据保持已确认值：" + doc.note);

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
