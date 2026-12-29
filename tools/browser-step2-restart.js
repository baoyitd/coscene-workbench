// 浏览器验证 步骤2：review-lab 真实进程重启后的登录态/会话找回（W03、W11 本地动作恢复）。
// 前置：bash 层已重启 review-lab 进程；浏览器会话 Cookie 保留。
async (page) => {
  const checks = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => { if (response.status() >= 500) errors.push(`${response.status()} ${response.url()}`); });
  const check = (condition, detail) => { if (!condition) throw new Error(detail); checks.push(detail); };
  const origin = page.url().split("/").slice(0, 3).join("/");
  const api = async (path, options) => {
    const response = await page.request[options?.method === "POST" ? "post" : "get"](origin + path, options?.body ? { data: options.body } : {});
    check(response.ok(), `API ${path} -> ${response.status()}`);
    return response.json();
  };

  // 刷新页面（真实后端已重启）：仍登录且会话/消息可找回
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  await page.getByRole("button", { name: "资料列表", exact: true }).waitFor();
  check(true, "W03 真实重启后登录态仍在（数据库令牌）");
  const me = await api("/api/me");
  check(me.username === "alice", "W03 服务端身份正确：" + me.username);
  const sessions = await api("/api/sessions");
  check(sessions.length >= 2, "W03 重启后找回多个持久会话：" + sessions.length);
  let first = null;
  for (const item of sessions) {
    const view = await api(`/api/sessions/${item.id}`);
    if (view.messages.length > 0 && !first) first = view;
  }
  check(first !== null, "W03 重启后会话消息持久化可找回");
  check(first.messages.length > 0, "W03 重启后会话消息持久化：" + first.messages.length + " 条");
  const hasCandidate = first.runs.some((run) => run.action && run.action.status === "committed");
  check(hasCandidate, "W03 重启后已确认动作权威状态仍在（committed）");

  // W03 浏览器刷新页面重复确认不回写第二次：通过 API 重放同决定
  const action = first.runs.find((run) => run.action && run.action.status === "committed").action;
  const replay = await api(`/api/actions/${action.id}/decision`, { method: "POST", body: { decision: "confirm" } });
  check(replay.replayed === true, "W09/W11 浏览器重放同决定返回既有回执，不重复写入");
  check(replay.receipt && replay.receipt.decision === "confirmed", "W11 原回执一致");

  const result = { checks, errors };
  if (errors.length) throw new Error("页面错误/5xx: " + errors.join(" | "));
  console.log(JSON.stringify(result, null, 1));
  return result;
}