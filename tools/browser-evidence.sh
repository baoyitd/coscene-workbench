#!/usr/bin/env bash
# 浏览器证据（F05 安全版）：真实浏览器（playwright-cli）执行十九段验证并写入 output/。
# 覆盖 W01–W08 的浏览器部分 + W03/W11 的真实进程重启部分 + 第一至六轮整改
# + CF-WO-002 页面直接运行与找回（步骤9/10）+ R1-02 轮询链（步骤11）
# + R2-02 领域拒绝后的页面行为（步骤12a/b/c，策略翻转只作用于夹具自有临时库）
# + CF-WO-003 会话管理与历史（步骤13/14）、R1/R2 界面整改（步骤15/16）
# + CF-WO-004 标准 Agent 页面闭环（步骤17a）与真实进程重启后的继续恢复（步骤17b）
# + CF-WO-007 受限写辅助的领域实际使用（步骤22 pricing.rules/rule 页面）
# + CF-WO-012 自然协作候选生成与事实表达（步骤27/27b：早终止、失败分类、状态语义）。
# 只使用 tools/browser-fixture.py 在本轮创建的随机临时库、随机端口与子进程；
# 不停止、不删除任何既有实例进程、数据库或容器，不复用固定名称资源。
# CF-WO-003：数据库服务用 CF_DB_ADMIN_URL 指定；证据目录可用 CF_BROWSER_OUT
# 重定向（默认 output/browser，避免覆盖既有证据）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${CF_BROWSER_OUT:-output/browser}"
mkdir -p "$OUT"

: "${PLAYWRIGHT_CLI:=playwright-cli}"
SESSION=cf-product-s01
STATE="run/browser-evidence-state.json"

step() { echo "== $1 =="; }

step "启动夹具：随机临时库 + 随机端口 + 夹具子进程"
info=$(backend/.venv/bin/python tools/browser-fixture.py start --state "$STATE")
echo "$info"
REVIEW=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['review_url'])" "$info")
PRICING=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['pricing_url'])" "$info")
trap 'backend/.venv/bin/python tools/browser-fixture.py stop --state "$STATE" >/dev/null 2>&1 || true' EXIT

"$PLAYWRIGHT_CLI" --session="$SESSION" close >/dev/null 2>&1 || true

step "步骤1：review-lab 登录/三页面/Chat/普通保存/候选确认/回读"
"$PLAYWRIGHT_CLI" --session="$SESSION" open "$REVIEW" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step1-review.js | tee "$OUT/step1-raw.txt"

step "真实重启 review-lab 进程（只重启夹具自己的子进程；W03/W11 浏览器部分）"
backend/.venv/bin/python tools/browser-fixture.py restart-review --state "$STATE" | tee -a "$OUT/restart.txt"

step "步骤2：重启后刷新找回会话"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step2-restart.js | tee "$OUT/step2-raw.txt"

step "步骤3：pricing-lab 第二领域 + 双实例 Cookie"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-new "$PRICING" >/dev/null 2>&1 || "$PLAYWRIGHT_CLI" --session="$SESSION" goto "$PRICING"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step3-pricing.js | tee "$OUT/step3-raw.txt"

step "步骤4（F06/F07 整改）：分析页草稿保留/快照核验/跨页迟到候选找回"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 0 >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step4-remediation.js | tee "$OUT/step4-raw.txt"

step "步骤5（F06 整改）：报价页切对象草稿隔离/直存版本更新"
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$PRICING" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step5-pricing-drafts.js | tee "$OUT/step5-raw.txt"

step "步骤6（R2-04 整改）：异步回读不覆盖新草稿/一次性定位不抢占选择"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 0 >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step6-r2-async.js | tee "$OUT/step6-raw.txt"

step "步骤7（R3-04/R4-05 整改）：旧草稿未经核对不能保存/在途保存不丢新输入"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step7-r3-draft.js | tee "$OUT/step7-raw.txt"

step "步骤8（R4-05 整改）：旧草稿追加输入不重绑/显式核对后可继续/旧回读不覆盖新保存"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step8-r4-draft-readback.js | tee "$OUT/step8-raw.txt"

step "步骤9（CF-WO-002）：页面直接运行/无 Chat 消息/确认回读/切对象归属/刷新找回/无对象概览页"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step9-page-direct.js | tee "$OUT/step9-raw.txt"

step "步骤10（CF-WO-002）：pricing 无对象看板直接运行 + 报价页候选切对象隔离与找回"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 1 >/dev/null 2>&1 || "$PLAYWRIGHT_CLI" --session="$SESSION" tab-new "$PRICING" >/dev/null 2>&1
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$PRICING/board" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step10-board-direct.js | tee "$OUT/step10-raw.txt"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 0 >/dev/null 2>&1 || true

step "步骤11（CF-WO-002 R1-02）：连续运行/确认后页面活动轮询不累积，切页找回与处理仍可用"
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW/list" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step11-polling.js | tee "$OUT/step11-raw.txt"

flip_visibility() {
  # 只在夹具自有的随机临时库翻转 review_lab 合成策略（browser-fixture 登记，用后清理）
  # CF-WO-003：服务地址由 CF_DB_ADMIN_URL 派生（与夹具同一服务），不再固定 55441
  backend/.venv/bin/python - "$1" "$STATE" <<'PY'
import json, os, sys
import psycopg
state = json.load(open(sys.argv[2]))
db = state["dbs"][0]
assert db.startswith("cf_product_brow_review_"), f"非夹具自有库: {db}"
admin = os.environ.get(
    "CF_DB_ADMIN_URL",
    "postgresql://cf_product:cf_product_local@127.0.0.1:55441/postgres")
base = admin.rsplit("/", 1)[0]
with psycopg.connect(f"{base}/{db}", autocommit=True) as conn:
    conn.execute("UPDATE review_lab_documents SET visibility=%s WHERE id='001'",
                 (sys.argv[1],))
print(f"合成策略已设为 {sys.argv[1]}: {db}")
PY
}

step "步骤12a（CF-WO-002 R2-02）：产生页面活动与未保存草稿"
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW/documents" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step12a-revocation-setup.js | tee "$OUT/step12a-raw.txt"

step "步骤12b：翻转合成策略（夹具自有库）后检查 403 页面行为"
flip_visibility restricted | tee -a "$OUT/step12-raw.txt"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step12b-revocation-denied.js | tee "$OUT/step12b-raw.txt"

step "步骤12c：恢复允许后重新找回 + 单条轮询回归"
flip_visibility normal | tee -a "$OUT/step12-raw.txt"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step12c-revocation-restored.js | tee "$OUT/step12c-raw.txt"

step "步骤13（CF-WO-003 W01）：会话改名/刷新持久/空名反馈/在途与待确认删除保护/删除后不卡死"
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW/list" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step13-session-mgmt.js | tee "$OUT/step13-raw.txt"

step "步骤14（CF-WO-003 W02）：历史来源逐条可辨认、简化预算截断提示、未超限不误提示"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step14-history-origin.js | tee "$OUT/step14-raw.txt"

step "步骤15（CF-WO-003 R1 整改）：交错回答的请求归属可见、延迟删除响应不覆盖新会话工作"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step15-r1-remediation.js | tee "$OUT/step15-raw.txt"

step "步骤16（CF-WO-003 R2 整改）：相同文字请求序号归属、删除以最新列表为准、重复点击当前导航"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step16-r2-remediation.js | tee "$OUT/step16-raw.txt"

step "步骤17a（CF-WO-004）：标准 Agent 页面闭环（本地替身，真实框架）"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step17a-agent-closed-loop.js | tee "$OUT/step17a-raw.txt"

step "17b 准备：注入 test_hold → 确认（committed + continuation_ready）"
PREP=$(backend/.venv/bin/python - "$STATE" <<'PY'
import json, os, sys
import psycopg
state = json.load(open(sys.argv[1]))
db = state["dbs"][0]
assert db.startswith("cf_product_brow_review_"), f"非夹具自有库: {db}"
admin = os.environ.get("CF_DB_ADMIN_URL",
    "postgresql://cf_product:cf_product_local@127.0.0.1:55441/postgres")
base = admin.rsplit("/", 1)[0]
with psycopg.connect(f"{base}/{db}", autocommit=True) as conn:
    row = conn.execute(
        "SELECT id, action_id, continuation FROM foundation_runs WHERE request_id=%s",
        ("s04-held-continuation",)).fetchone()
    assert row, "17b 准备：未找到运行 s04-held-continuation"
    run_id, action_id, spec = row
    assert spec, "17b 准备：运行没有继续声明"
    spec = dict(spec)
    spec["input"] = {"document_id": "001", "test_hold": True}
    conn.execute("UPDATE foundation_runs SET continuation=%s WHERE id=%s",
                 (psycopg.types.json.Json(spec), run_id))
    print(json.dumps({"run_id": run_id, "action_id": action_id}))
PY
)
RUN_ID=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['run_id'])" "$PREP")
ACTION_ID=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['action_id'])" "$PREP")
COOKIE_JAR=$(mktemp)
trap 'rm -f "$COOKIE_JAR"; backend/.venv/bin/python tools/browser-fixture.py stop --state "$STATE" >/dev/null 2>&1 || true' EXIT
curl -fsS -c "$COOKIE_JAR" -X POST -d "username=alice&password=Synthetic-Alice-123" \
  "$REVIEW/api/auth/login" >/dev/null
curl -fsS -b "$COOKIE_JAR" -c "$COOKIE_JAR" -X POST -H 'Content-Type: application/json' \
  -d '{"decision":"confirm"}' "$REVIEW/api/actions/$ACTION_ID/decision" | tee "$OUT/step17-prep-decision.json" >/dev/null
HELD=$(curl -fsS -b "$COOKIE_JAR" "$REVIEW/api/runs/$RUN_ID")
echo "$HELD" | python3 -c "
import json, sys
run = json.loads(sys.stdin.read())
assert run['status'] == 'continuation_ready', f\"应为已确认尚未开始: {run['status']}\"
assert run['result'] is None
print('17b 准备完成：committed + continuation_ready（屏障持有，未开始）')"

step "真实重启 review-lab 进程（夹具子进程级 SIGKILL + 重启；CF-WO-004 W02）"
backend/.venv/bin/python tools/browser-fixture.py restart-review --state "$STATE" | tee -a "$OUT/restart.txt"
rm -f "$COOKIE_JAR"

step "步骤17b（CF-WO-004）：新进程恢复已确认尚未开始的继续并回读"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step17b-agent-restart.js | tee "$OUT/step17b-raw.txt"

tamper_continuation_input() {
  # 按 request_id 定位运行并注入继续输入（确定性测试构造；夹具自有库，前缀断言）
  backend/.venv/bin/python - "$1" "$2" "$STATE" <<'PY'
import json, os, sys
import psycopg
request_id, payload, state_path = sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]
state = json.load(open(state_path))
db = state["dbs"][0]
assert db.startswith("cf_product_brow_review_"), f"非夹具自有库: {db}"
admin = os.environ.get("CF_DB_ADMIN_URL",
    "postgresql://cf_product:cf_product_local@127.0.0.1:55441/postgres")
base = admin.rsplit("/", 1)[0]
with psycopg.connect(f"{base}/{db}", autocommit=True) as conn:
    row = conn.execute(
        "SELECT id, continuation FROM foundation_runs WHERE request_id=%s",
        (request_id,)).fetchone()
    assert row, f"未找到运行 {request_id}"
    spec = dict(row[1] or {})
    spec["input"] = payload
    conn.execute("UPDATE foundation_runs SET continuation=%s WHERE id=%s",
                 (psycopg.types.json.Json(spec), row[0]))
print(f"已注入继续输入: {request_id} -> {payload}")
PY
}

step "步骤18a（CF-WO-004 R1）：构造 Chat 待确认候选"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step18a-r1-construct.js | tee "$OUT/step18a-raw.txt"

step "18 注入：Chat 候选继续输入 test_hold"
tamper_continuation_input "r1-18-chat-candidate" '{"document_id": "001", "test_hold": true}' | tee -a "$OUT/step18-inject.txt"

step "步骤18b（CF-WO-004 R1）：删除保护拒绝/待继续找回与完成/页面直接候选"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step18b-r1-verification.js | tee "$OUT/step18b-raw.txt"

step "18 注入：页面直接候选继续输入 test_error"
tamper_continuation_input "r1-18-page-candidate" '{"document_id": "001", "test_error": true}' | tee -a "$OUT/step18-inject.txt"

step "步骤18c（CF-WO-004 R1）：后续失败在页面活动的显示与事实不回退"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step18c-r1-failure.js | tee "$OUT/step18c-raw.txt"

step "步骤19a（CF-WO-004 R2）：构造'后续未完成'运行的待确认候选"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step19a-r2-unfinished-construct.js | tee "$OUT/step19a-raw.txt"

step "19 注入：失败保留候选继续输入 test_error"
tamper_continuation_input "r2-19-unfinished" '{"document_id": "001", "test_error": true}' | tee -a "$OUT/step19-inject.txt"

step "步骤19b（CF-WO-004 R2）：其后 10 次日常完成后失败事项仍能从原页面找回"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step19b-r2-unfinished-retention.js | tee "$OUT/step19b-raw.txt"

step "步骤20a（CF-WO-005）：同步/异步/远端发布在真实页面与 Chat 的完整闭环"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step20a-external-flows.js | tee "$OUT/step20a-raw.txt"

step "20b 准备：在另一真实进程受理异步任务（编号已保存、处理中）"
REVIEW="$REVIEW" OUT="$OUT" backend/.venv/bin/python - <<'PY'
import json, os, time
import urllib.request

base = os.environ["REVIEW"]
out = os.environ["OUT"]
import http.cookiejar
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

def call(path, data=None, raw=False):
    body = None
    headers = {}
    if data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    if path == "/api/auth/login":
        body = b"username=alice&password=Synthetic-Alice-123"
        body, headers = body, {"Content-Type": "application/x-www-form-urlencoded"}
    req = urllib.request.Request(base + path, data=body, headers=headers)
    resp = opener.open(req, timeout=10)
    text = resp.read()
    return json.loads(text) if text else {}

call("/api/auth/login", {})
session = call("/api/sessions", {"title": "浏览器重启复核"})["id"]
version = call("/api/business/documents/001")["version"]
run = call(f"/api/sessions/{session}/turns", {
    "request_id": "s05-browser-restart-review",
    "scene_id": "review_lab.remote_review_task", "prompt": "浏览器重启复核",
    "page": {"page_id": "review_lab.document",
             "object": {"type": "review_lab.document", "id": "001", "version": version},
             "draft": {"note": "浏览器重启复核草稿"}, "draft_base_version": version},
    "delay_ms": 5})
for _ in range(100):
    view = call(f"/api/runs/{run['id']}")
    if view["status"] == "waiting_external":
        break
    time.sleep(0.1)
assert view["status"] == "waiting_external", f"预置应为受理中: {view['status']}"
assert view["external_calls"] and view["external_calls"][0]["task_id"], "预置应有已保存编号"
with open(f"{out}/step20-prep.json", "w") as f:
    json.dump({"run_id": run["id"], "session": session,
               "task_id": view["external_calls"][0]["task_id"]}, f)
print("20b 预置完成：异步任务已受理且编号已保存（另一真实进程）")
PY

step "真实重启 review-lab 进程（夹具子进程级 SIGKILL + 重启；CF-WO-005 W03）"
backend/.venv/bin/python tools/browser-fixture.py restart-review --state "$STATE" | tee -a "$OUT/restart.txt"
rm -f "$COOKIE_JAR" 2>/dev/null || true

step "步骤20b（CF-WO-005）：真实重启后的外部事项找回、刷新与确认"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step20b-external-restart.js | tee "$OUT/step20b-raw.txt"

step "步骤21（CF-WO-006）：由工作请求选择场景——补问后继续、候选确认回读、切页归属、显式入口与模型失败"
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW/documents" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step21-nl-routing.js | tee "$OUT/step21-raw.txt"

step "步骤22（CF-WO-007）：受限写辅助的领域实际使用——普通直存增删改回读、AI 候选确认、confirm 策略拒绝"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 1 >/dev/null 2>&1 || "$PLAYWRIGHT_CLI" --session="$SESSION" tab-new "$PRICING" >/dev/null 2>&1
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$PRICING/rules" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step22-write-assist.js | tee "$OUT/step22-raw.txt"

step "步骤24（CF-WO-011）：工作助手默认入口——查询解释、多轮、候选确认、模型故障、键盘选择"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 0 >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW/documents" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step24-assistant.js | tee "$OUT/step24-raw.txt"

step "步骤25（CF-WO-011）：报价领域工作助手——毛利解释、草稿试算、领域规则候选"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 1 >/dev/null 2>&1 || "$PLAYWRIGHT_CLI" --session="$SESSION" tab-new "$PRICING" >/dev/null 2>&1
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$PRICING/quotes" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step25-pricing-assistant.js | tee "$OUT/step25-raw.txt"

step "步骤26（CF-WO-011 R1）：冲突澄清、确认入口去重、主次操作分组、窄屏助手入口"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step26-r1-experience.js | tee "$OUT/step26-raw.txt"

step "步骤27（CF-WO-012）：候选不再等待额外模型回复、不一致选择明确失败、超时分类文案与跨页历史"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 0 >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW/documents" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step27-wo012-assistant.js | tee "$OUT/step27-raw.txt"

step "步骤27b（CF-WO-012）：报价领域状态语义（status_label/status_note）与看板页跨页历史"
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 1 >/dev/null 2>&1 || "$PLAYWRIGHT_CLI" --session="$SESSION" tab-new "$PRICING" >/dev/null 2>&1
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$PRICING/quotes" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step27b-wo012-pricing.js | tee "$OUT/step27b-raw.txt"

step "截图与结构化结果"
"$PLAYWRIGHT_CLI" --session="$SESSION" screenshot --filename "$OUT/pricing-lab.png" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" tab-select 0 >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" goto "$REVIEW/list" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" screenshot --filename "$OUT/review-lab.png" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" close >/dev/null 2>&1 || true
OUT="$OUT" backend/.venv/bin/python - <<'PY'
import json, os, re
out = os.environ["OUT"]
for f in ["step1", "step2", "step3", "step4", "step5", "step6", "step7", "step8", "step9", "step10", "step11", "step12a", "step12b", "step12c", "step13", "step14", "step15", "step16", "step17a", "step17b", "step18a", "step18b", "step18c", "step19a", "step19b", "step20a", "step20b", "step21", "step22", "step24", "step25", "step26", "step27", "step27b"]:
    raw = open(f"{out}/{f}-raw.txt").read()
    m = re.search(r'\{"checks":\s*\[.*?\],\s*"errors":\s*\[.*?\]\}', raw, re.S)
    if not m:
        raise SystemExit(f"{f} 未产生结构化结果")
    data = json.loads(m.group(0))
    if data["errors"]:
        raise SystemExit(f"{f} 存在页面错误/5xx: {data['errors']}")
    open(f"{out}/{f}.json", "w").write(json.dumps(data, ensure_ascii=False, indent=1))
    print(f"{f}: {len(data['checks'])} 项通过")
PY

step "清理夹具（只清理本轮登记资源）"
backend/.venv/bin/python tools/browser-fixture.py stop --state "$STATE"
trap - EXIT

step "汇总"
cat > "$OUT/summary.md" <<EOF
# 浏览器证据汇总（自动生成）
- step1: review-lab 登录、三页面+Chat、普通保存不进 Chat、候选确认与回读、草稿不覆盖
- step2: 真实重启 review-lab 进程后刷新找回会话与权威状态（夹具子进程级重启）
- step3: pricing-lab 第二领域页面/规则、无对象只读、confirm 策略拒绝、双实例 Cookie 名
- step4: 整改 F06/F07：分析页草稿保留与版本提示、发送到服务端快照核验、跨页迟到候选来源与找回
- step5: 整改 F06：报价页切对象草稿隔离与恢复、直存后版本更新且后续请求使用新版本
- step6: 整改 R2-04：延迟回读不覆盖新草稿、一次性定位后确认他对象不抢占当前选择与草稿
- step7: 整改 R3-04/R4-05：旧草稿未经核对保存被阻止、可辨认核对后可继续、在途保存期间新输入保留且后续回读不覆盖
- step8: 整改 R4-05/L02/L03：旧草稿追加输入不悄悄重绑（资料/分析页）、显式核对后重新锚定并正常受理、挂起旧回读在新保存后释放不回退页面与输入
- step9: CF-WO-002 页面直接运行（review）：按钮发起候选/只读、无 Chat 消息、确认回读、切对象归属、刷新找回待确认、无对象概览页
- step10: CF-WO-002 页面直接运行（pricing）：无对象看板只读、报价页候选切对象隔离、切回找回并确认回读
- step11: CF-WO-002 R1-02：同一对象连续运行与确认后活动轮询不累积（单链），切页找回与处理仍可用
- step12a/b/c: CF-WO-002 R2-02：产生活动与草稿 → 夹具库翻转合成策略后 403 清活动+权限提示+草稿保留 → 恢复后重新找回且轮询单链
- step13: CF-WO-003 W01：本人会话改名与刷新/重登持久、空名明确反馈、在途/待确认时服务端拒绝删除、处理完成后删除成功、删除当前与最后一个会话后界面不卡死、业务事实保留
- step14: CF-WO-003 W02：用户与助手消息逐条显示页面/对象来源、跨页历史保留、超过简化预算时明确截断提示（消息数/字符数，非模型 token）、未超限不误提示
- step15: CF-WO-003 R1 整改：同页面/对象交错回答（乙先甲后）每条回答可见引用所属请求；受控延迟删除响应期间切换/新建会话后响应不覆盖新工作；正常删除与待确认拒绝回归
- step16: CF-WO-003 R2 整改：两次相同文字/相同前缀请求按会话内序号 #N 可辨认回答归属；受控延迟删除后以最新本地列表为准不用迟到列表覆盖新工作；重复点击已激活导航保留快照/草稿/待确认事项
- step17a: CF-WO-004：标准 Agent 页面闭环（本地替身、真实 LangChain Agent＋LangGraph）：真实工具调用形成候选、确认回读、继续完成可见、两角色顺序、拒绝不继续
- step17b: CF-WO-004：真实进程重启（SIGKILL+重启）后，已确认尚未开始的继续按明确规则恢复完成，业务事实与来源跨进程保留
- step18a/b/c: CF-WO-004 R1：在执行继续时删除被拒并明确提示、待继续/失败状态从原页面找回（刷新后仍在）、释放后完成可区分、删除放行、后续失败按'业务已保存，后续未完成'显示且事实不回退
- step19a/b: CF-WO-004 R2：其后 10 次日常成功/不采用后，'业务已保存、后续未完成'事项仍能从原页面找回（按运行 ID 精确断言、刷新仍在），按运行 ID 的记录与业务事实一致
- step20a: CF-WO-005：同步只读/计算与可查询异步（Chat）及远端发布（页面直接）的完整闭环——编号持久化、刷新只查原任务不重复提交、在途会话删除拒绝、确认前远端零提交、确认后发送一次且远端回执可见、本地事务不受远端影响；R2-01 真实浏览器双击"刷新状态"幂等不误标、确认后刷新不重构建；R3-01 不采用后迟到/重复刷新不误标、不产新候选、不覆盖拒绝决定
- step20b: CF-WO-005：真实子进程 SIGKILL+重启后外部事项在原页面/对象找回、刷新只查原任务、完成后候选归属原对象、确认保存且远端提交次数不增加
- step21: CF-WO-006：由工作请求选择场景——歧义补问可见且零写入、补问后同会话继续完成试算（模型输入含原问题与补问）、候选确认前零写入/确认后领域回读、切页后迟到结果归原页面对象、模型菜单过滤、显式选场景不经模型、模型 5xx 错误可见且普通保存不受影响
- step22: CF-WO-007：受限写辅助的领域实际使用——规则页普通直存新增/更新/删除与重载回读、领域规则失败可见且无写入、规则编辑页 AI 候选确认前零写入/确认后回读新版本、confirm 策略新操作拒绝页面直存
- step24: CF-WO-011：工作助手默认入口——自然提问真实工具回答、多轮历史、select_scene 候选确认前零写入/确认后回读、模型 5xx 清楚告知且普通保存可用、列表键盘 Enter/方向键选择
- step25: CF-WO-011（pricing）：报价助手毛利解释（真实报价数据）、草稿折扣真实进入试算参数、领域规则候选确认后回读
- step26: CF-WO-011 R1：对话与草稿冲突时澄清不形成候选/一致后形成 15% 候选并确认回读、同一候选唯一确认入口、页面活动面板只读化、主次操作分组、窄屏助手浮动入口可到达且无横向溢出
- step27: CF-WO-012（review）：选择记录后恰好一次模型请求（不再等待额外回复）、合成探针形态下预置给第二次请求的 500 不被消费且候选照常形成、同消息文字保留为前导说明且不并入候选、同轮不一致多选择明确失败零写入、超时失败的用户可理解文案（类别+结果+下一步，不再把工具调用上限说成失败原因）与 diagnostic 留痕、失败期普通保存不受影响、跨页历史带[来源:]进入模型输入
- step27b: CF-WO-012（pricing）：报价对象事实与工具输出携带已保存业务状态语义（status_label）、汇总结果附 status_note、领域业务说明与跨页历史规则随系统消息下发、看板页跨页历史可用
EOF
echo "浏览器证据已写入 $OUT"
