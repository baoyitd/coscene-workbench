// 浏览器验证 步骤17b（CF-WO-004 W02/W03）：真实进程重启后的继续恢复。
// 前置：bash 层已把17a候选的继续输入注入 test_hold、确认（committed + continuation_ready），
// 并真实重启 review-lab 进程（夹具子进程级 SIGKILL + 重启）。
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

  // 刷新页面（真实后端已重启）：仍登录
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  const me = await apiGet("/api/me");
  check(me.username === "alice", "17b 真实重启后登录态仍在：" + me.username);

  // 已确认尚未开始的继续：新进程按明确规则恢复并完成
  // （会话列表按 ID 排序非创建顺序：全量扫描定位含目标候选的会话）
  const sessions = await apiGet("/api/sessions");
  let view = null;
  let heldRun = null;
  for (const item of sessions) {
    const candidateView = await apiGet(`/api/sessions/${item.id}`);
    const found = candidateView.runs.find((run) => run.prompt.includes("为重启恢复准备的候选"));
    if (found) {
      view = candidateView;
      heldRun = found;
      break;
    }
  }
  check(!!heldRun, "17b 重启后会话与候选找回（原用户/原对象）");
  for (let index = 0; index < 100; index += 1) {
    const run = await apiGet(`/api/runs/${heldRun.id}`);
    if (run.status === "succeeded") break;
    if (run.status === "continuation_interrupted" || run.status === "failed") {
      throw new Error("恢复路径意外状态: " + run.status + " " + run.error);
    }
    await page.waitForTimeout(150);
    if (index === 99) throw new Error("恢复未完成");
  }
  const recovered = await apiGet(`/api/runs/${heldRun.id}`);
  check(recovered.status === "succeeded" && recovered.result.continuation === true,
    "17b 已确认尚未开始的继续在新进程恢复并完成");
  check(recovered.result.display.includes("复查完成"), "17b 继续结果如实：" + recovered.result.display);
  const doc = await apiGet("/api/business/documents/001");
  check(doc.note.includes("重启恢复草稿"),
    "17b 业务事实跨进程保留（已保存，后续完成）：" + JSON.stringify(doc));

  // 界面：刷新后历史显示确认与后续完成（来源保留）
  const historyText = await page.getByTestId("chat-history").innerText();
  check(historyText.includes("已确认保存") && historyText.includes("后续已完成"),
    "17b 刷新后会话显示确认与后续完成（归属原对象）");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}
