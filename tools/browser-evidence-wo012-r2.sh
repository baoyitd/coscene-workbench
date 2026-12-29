#!/usr/bin/env bash
# CF-WO-012 R2 整改的浏览器证据（整改单 §3：用户可见错误文案改变）：
# 真实浏览器（playwright-cli）在**本轮自建隔离夹具**中：
# - 复跑步骤28（R1 交付脚本，行为未变的失败反馈回归：凭据标记不进用户出口）；
# - 新增步骤29（R2 变化点：未注册工具名的动态文本不再进入用户可见失败反馈，
#   运行错误为宿主固定文案，动态名进 diagnostic；普通页面仍可用）。
# 只使用 tools/browser-fixture.py 本轮创建的随机临时库、随机端口与子进程；
# 不停止、不删除任何既有实例进程、数据库或容器。证据写入 output/cf-wo-012/browser-r2。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${CF_BROWSER_OUT:-output/cf-wo-012/browser-r2}"
mkdir -p "$OUT"

: "${PLAYWRIGHT_CLI:=playwright-cli}"
SESSION=cf-product-wo012-r2
# browser-fixture 要求状态文件位于 run/ 内；使用本轮专用文件名，不触碰既有状态/pid
STATE="run/browser-evidence-wo012-r2-state.json"

step() { echo "== $1 =="; }

step "启动夹具：随机临时库 + 随机端口 + 夹具子进程（CF_DB_ADMIN_URL 指定本轮隔离库服务）"
info=$(backend/.venv/bin/python tools/browser-fixture.py start --state "$STATE")
echo "$info" | tee "$OUT/fixture-start.json"
REVIEW=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['review_url'])" "$info")
trap 'backend/.venv/bin/python tools/browser-fixture.py stop --state "$STATE" >/dev/null 2>&1 || true' EXIT

"$PLAYWRIGHT_CLI" --session="$SESSION" close >/dev/null 2>&1 || true

step "步骤28（R1 脚本复跑，行为未变回归）：失败反馈（凭据标记不进用户出口）+ 普通页面仍可用"
"$PLAYWRIGHT_CLI" --session="$SESSION" open "$REVIEW/documents" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step28-wo012-r1.js | tee "$OUT/step28-raw.txt"

step "步骤29（R2 变化点）：未注册工具名动态文本不进用户可见失败反馈 + 普通页面仍可用"
"$PLAYWRIGHT_CLI" --session="$SESSION" run-code --filename tools/browser-step29-wo012-r2.js | tee "$OUT/step29-raw.txt"

step "截图与结构化结果"
"$PLAYWRIGHT_CLI" --session="$SESSION" screenshot --filename "$OUT/step29-review-documents.png" >/dev/null 2>&1 || true
"$PLAYWRIGHT_CLI" --session="$SESSION" close >/dev/null 2>&1 || true
OUT="$OUT" backend/.venv/bin/python - <<'PY'
import json, os, re
out = os.environ["OUT"]
for name in ("step28", "step29"):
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
