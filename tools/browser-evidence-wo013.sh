#!/usr/bin/env bash
# CF-WO-013 的浏览器证据（工单 §4：用户可见改动在真实浏览器验证）：
# 真实浏览器（playwright-cli）在**本轮自建隔离夹具**中：
# - 步骤30（W01，pricing-lab 看板）：报价汇总 display 与字段语义一致
#   （低于成本=risk、毛利过薄=low_margin、margins 可核验），事实与语义真实
#   进入模型输入（本机替身捕获），_sources 不透传；
# - 步骤31（W02，review-lab 资料页）：旧草稿被拒绝时 Chat 说明原因与下一步
#   （宿主固定安全文案，无动态版本号），失败即停、无候选、无写入；按指引
#   "已核对最新数据"后同一请求可正常形成候选。
# 合成样本 Q103（毛利 100 分、未低于成本）/Q104（低于成本）由本脚本插入
# **本轮夹具自建库**（CF_DB_ADMIN_URL 指向本轮隔离数据库服务，严禁指向任何
# 体验/他人数据库）。只使用 tools/browser-fixture.py 本轮创建的随机临时库、
# 随机端口与子进程；不停止、不删除任何既有实例进程、数据库或容器。
# 证据写入 output/cf-wo-013/browser。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${CF_BROWSER_OUT:-output/cf-wo-013/browser}"
mkdir -p "$OUT"

: "${PLAYWRIGHT_CLI:=playwright-cli}"
: "${CF_DB_ADMIN_URL:?须显式提供本轮隔离数据库服务（如 postgresql://cf_product:cf_product_local@127.0.0.1:55930/postgres）}"
export CF_DB_ADMIN_URL
SESSION=cf-product-wo013
# browser-fixture 要求状态文件位于 run/ 内；使用本轮专用文件名，不触碰既有状态/pid
STATE="run/browser-evidence-wo013-state.json"

step() { echo "== $1 =="; }

step "启动夹具：随机临时库 + 随机端口 + 夹具子进程（CF_DB_ADMIN_URL 指定本轮隔离库服务）"
info=$(backend/.venv/bin/python tools/browser-fixture.py start --state "$STATE")
echo "$info" | tee "$OUT/fixture-start.json"
REVIEW=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['review_url'])" "$info")
PRICING=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['pricing_url'])" "$info")
trap 'backend/.venv/bin/python tools/browser-fixture.py stop --state "$STATE" >/dev/null 2>&1 || true' EXIT

step "向本轮夹具 pricing 库插入 W01 合成样本（Q103 毛利 100 分未低于成本；Q104 低于成本）"
STATE_FILE="$STATE" backend/.venv/bin/python - <<'PY'
import json, os
import psycopg

state = json.load(open(os.environ["STATE_FILE"]))
db = state["instances"]["pricing-lab"]["db"]
admin = os.environ["CF_DB_ADMIN_URL"]
base = admin.rsplit("/", 1)[0]
rows = [
    # (id, channel, base_price, cost, discount, status) — Q103 final 7600/margin 100；Q104 final 7200<cost 7800
    ("Q103", "华北市直", 8000, 7500, 5, "draft"),
    ("Q104", "西南经销", 8000, 7800, 10, "reviewed"),
]
with psycopg.connect(f"{base}/{db}", autocommit=True) as conn:
    for row in rows:
        conn.execute(
            "INSERT INTO pricing_lab_quotes"
            " (id, revision, channel, base_price, cost, discount, status)"
            " VALUES (%s, 1, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET base_price = EXCLUDED.base_price,"
            " cost = EXCLUDED.cost, discount = EXCLUDED.discount, status = EXCLUDED.status",
            row)
    count = conn.execute("SELECT count(*) FROM pricing_lab_quotes").fetchone()[0]
print(f"夹具库 {db} 报价样本数：{count}（种子 2 + 合成 2）")
assert count == 4
PY

"$PLAYWRIGHT_CLI" --session="$SESSION" close >/dev/null 2>&1 || true

step "步骤30（W01，pricing-lab）：报价汇总的业务事实依据与模型输入证据"
"$PLAYWRIGHT_CLI" --session="$SESSION" open "$PRICING/board" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step30-wo013-pricing.js | tee "$OUT/step30-raw.txt"

step "步骤31（W02，review-lab）：旧草稿拒绝的原因/下一步反馈与核对后恢复"
"$PLAYWRIGHT_CLI" --session="$SESSION" open "$REVIEW/documents" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step31-wo013-review.js | tee "$OUT/step31-raw.txt"

step "截图与结构化结果"
"$PLAYWRIGHT_CLI" --session="$SESSION" screenshot --filename "$OUT/step31-review-documents.png" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" open "$PRICING/board" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" screenshot --filename "$OUT/step30-pricing-board.png" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" close >/dev/null 2>&1 || true
OUT="$OUT" backend/.venv/bin/python - <<'PY'
import json, os, re
out = os.environ["OUT"]
for name in ("step30", "step31"):
    raw = open(f"{out}/{name}-raw.txt").read()
    m = re.search(r'\{"checks":\s*\[.*?\],\s*"errors":\s*\[.*?\]\}', raw, re.S)
    if not m:
        raise SystemExit(f"{name} 未产生结构化结果")
    data = json.loads(m.group(0))
    if data["errors"]:
        raise SystemExit(f"{name} 存在页面错误/5xx: {data['errors']}")
    open(f"{out}/{name}.json", "w").write(json.dumps(data, ensure_ascii=False, indent=1))
    print(f"{name}: {len(data['checks'])} 项通过")
PY

step "清理夹具（只清理本轮登记资源）"
backend/.venv/bin/python tools/browser-fixture.py stop --state "$STATE"
trap - EXIT
echo "浏览器证据已写入 $OUT"
