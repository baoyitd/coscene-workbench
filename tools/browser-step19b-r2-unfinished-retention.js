// 浏览器验证 步骤19b（CF-WO-004 R2 整改验证）：
// 失败项确认显示后，完成 5 次成功 + 5 次不采用——失败事项仍能从原页面找回
// （不因其后成功被静默挤出），状态明确、记录与业务事实一致；刷新后仍在。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const progress = [];
  const wait = async (fn, arg, label) => {
    progress.push(label);
    try {
      await page.waitForFunction(fn, arg, { timeout: 30000 });
    } catch (error) {
      throw new Error(`等待超时 [${label}]（进度：${progress.join(" > ")}）: ${error.message.split("\n")[0]}`);
    }
  };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const apiGet = async (path) => {
    const response = await page.request.get(origin + path);
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };
  const activity = async () => apiGet(
    "/api/pages/review_lab.document/runs?object_type=review_lab.document&object_id=001");

  // 确认（bash 已注入 test_error）→ 失败项在页面活动显示
  const before = await activity();
  const failing = before.runs.find((run) => run.status === "waiting_action"
    && run.scene_id === "review_lab.review_note_agent");
  check(!!failing, "19b 失败候选可定位");
  const decided = await page.request.post(
    `${origin}/api/actions/${failing.action.id}/decision`, { data: { decision: "confirm" } });
  check(decided.ok(), "19b 失败候选确认提交");
  await wait(() => document.querySelector(
    '[data-testid="page-run-card"][data-status="continuation_failed"]'),
    undefined, "19b 失败项在页面活动显示（业务已保存，后续未完成）");
  const failingCard = await page.evaluate(() => {
    const card = document.querySelector(
      '[data-testid="page-run-card"][data-status="continuation_failed"]');
    return card ? card.innerText : "";
  });
  check(failingCard.includes("业务已保存，后续未完成"),
    "19b 失败项显示可理解状态：" + failingCard.slice(0, 80));

  // 再完成 5 次确认成功 + 5 次不采用（日常流量；每个运行各自取当前版本）
  for (let index = 0; index < 5; index += 1) {
    for (const [suffix, decision] of [["c", "confirm"], ["r", "reject"]]) {
      const docNow = await apiGet("/api/business/documents/001");
      const turn = await page.request.post(origin + "/api/runs", {
        data: {
          request_id: `r2-19-ok-${index}${suffix}`,
          scene_id: "review_lab.review_note_agent",
          prompt: "R2 日常运行",
          page: { page_id: "review_lab.document",
                  object: { type: "review_lab.document", id: "001", version: docNow.version },
                  draft: { note: `R2 日常草稿 ${index}${suffix}` },
                  draft_base_version: docNow.version },
          delay_ms: 10,
        },
      });
      check(turn.ok(), `日常运行受理 ${index}${suffix}`);
      const runId = (await turn.json()).id;
      for (let tries = 0; tries < 100; tries += 1) {
        const run = await apiGet(`/api/runs/${runId}`);
        if (run.status === "waiting_action") break;
        await page.waitForTimeout(60);
      }
      const run = await apiGet(`/api/runs/${runId}`);
      const outcome = await page.request.post(
        `${origin}/api/actions/${run.action.id}/decision`, { data: { decision } });
      check(outcome.ok(), `日常运行处理 ${index}${suffix}`);
    }
  }
  // 失败事项仍能从原页面找回（按运行 ID 精确断言）
  await wait((expected) => !!document.querySelector(
    `[data-testid="page-run-card"][data-status="continuation_failed"][data-run-id="${expected}"]`),
    failing.id, "19b 10 次日常完成后失败事项仍可找回");
  const retainedCard = await page.evaluate((expected) => {
    const card = document.querySelector(
      `[data-testid="page-run-card"][data-status="continuation_failed"][data-run-id="${expected}"]`);
    return card ? card.innerText : "";
  }, failing.id);
  check(retainedCard.includes("业务已保存，后续未完成"),
    "19b 失败事项不被随后成功记录挤出：" + retainedCard.slice(0, 80));
  const record = await apiGet(`/api/runs/${failing.id}`);
  check(record.status === "continuation_failed" && record.result === null
        && record.action.status === "committed",
    "19b 按运行 ID 的记录与状态一致（committed + 后续失败）");
  const doc = await apiGet("/api/business/documents/001");
  check(doc.note.includes("R2"), "19b 业务事实持续保存（不被失败回退）");
  // 刷新后仍可找回
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.getByRole("button", { name: "资料详情", exact: true }).click();
  await page.getByTestId("note-draft").waitFor();
  await wait((expected) => !!document.querySelector(
    `[data-testid="page-run-card"][data-status="continuation_failed"][data-run-id="${expected}"]`),
    failing.id, "19b 刷新后失败事项仍能从原页面找回");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
