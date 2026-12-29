// 浏览器验证 步骤18c（CF-WO-004 R1 整改验证）：
// F01 后续失败在页面活动按"业务已保存，后续未完成"显示；已保存事实不回退。
// 失败注入已由 bash 层确定性构造（test_error）。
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

  // 确认页面直接候选（bash 已注入 test_error）→ 后续失败可见
  const pageRuns = await apiGet(
    "/api/pages/review_lab.document/runs?object_type=review_lab.document&object_id=001");
  const failingRun = pageRuns.runs.find((run) => run.status === "waiting_action"
    && run.scene_id === "review_lab.review_note_agent");
  check(!!failingRun, "18c 失败注入候选可定位");
  const decided = await page.request.post(
    `${origin}/api/actions/${failingRun.action.id}/decision`, { data: { decision: "confirm" } });
  check(decided.ok(), "18c 失败注入候选确认提交");
  await wait(() => {
    const cards = Array.from(document.querySelectorAll('[data-testid="page-run-card"]'));
    return cards.some((card) => card.getAttribute("data-status") === "continuation_failed"
      && card.textContent.includes("业务已保存，后续未完成"));
  }, undefined, "18c 后续失败在页面活动按'业务已保存，后续未完成'显示");
  const failedView = await apiGet(`/api/runs/${failingRun.id}`);
  check(failedView.status === "continuation_failed" && failedView.error
        && failedView.error.includes("业务已保存"),
    "18c 失败项保留可理解原因（业务已保存与后续未完成可区分）");
  // 已保存业务事实不被失败回退（18b 已保存；本候选按其自身版本保存后复查失败）
  const doc = await apiGet("/api/business/documents/001");
  check(doc.note.includes("失败注入草稿"),
    "18c 已确认业务事实保留，失败不回退：" + JSON.stringify(doc).slice(0, 120));
  // 状态仍出现在最近完成列表（页面活动数据即界面来源）
  const after = await apiGet(
    "/api/pages/review_lab.document/runs?object_type=review_lab.document&object_id=001");
  const shown = after.runs.find((run) => run.id === failingRun.id);
  check(!!shown && shown.status === "continuation_failed",
    "18c 失败项留在页面最近完成记录（与界面分类一致）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
