#!/usr/bin/env bash
# 停止本工具启动并登记在 run/ledger.json 中的实例进程（F05）。
# 只停止账本内且现场核验一致（命令行特征 + 启动时间）的进程，防 PID 复用误杀；
# 不使用 pkill/命令片段兜底；无法核验归属的进程一律保留并明确说明。
set -euo pipefail
cd "$(dirname "$0")/.."

LEDGER="backend/.venv/bin/python tools/ledger.py"
[ -x backend/.venv/bin/python ] || LEDGER="python3 tools/ledger.py"

stopped=0
for key in $($LEDGER list | python3 -c "import json,sys; print(' '.join(json.load(sys.stdin)['processes']))" 2>/dev/null); do
  if pid=$($LEDGER verify-process "$key"); then
    kill "$pid" && echo "停止 $key (pid $pid)"
    $LEDGER forget-process "$key"
    stopped=$((stopped + 1))
  else
    rc=$?
    if [ "$rc" -eq 2 ]; then
      $LEDGER forget-process "$key"  # 进程已退出，仅清理登记
    fi
    # rc=1 无记录 / rc=3 核验不一致（疑似 PID 复用或他人进程）：保留，不处理
  fi
done
[ "$stopped" -eq 0 ] && echo "没有可核验归属的运行中实例进程（保留一切未登记进程）"
# 清理已退出进程的遗留 pid 文件；pid 仍存活的文件保留并说明（不据此杀进程）
for pidfile in run/*.pid; do
  [ -e "$pidfile" ] || continue
  pid=$(cat "$pidfile")
  if ps -p "$pid" >/dev/null 2>&1; then
    echo "保留 $(basename "$pidfile")：pid $pid 仍存活但无账本登记，不停止（归属不可核验）"
  else
    rm -f "$pidfile" && echo "清理已退出进程的 pid 文件: $(basename "$pidfile")"
  fi
done
sleep 1

if [ "${1:-}" = "--drop-databases" ]; then
  for instance in review-lab pricing-lab; do
    backend/.venv/bin/python tools/db.py --instance "$instance" drop || true
  done
fi
