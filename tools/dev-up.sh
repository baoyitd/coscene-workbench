#!/usr/bin/env bash
# 开发启动：建库 → 迁移 → 构建前端 → 启动两个实例（各自进程，127.0.0.1）。
# 只使用本工具创建的 cf-product-db 容器与 cf_product_ 前缀数据库。
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f config/dev.env ]; then
  cp config/dev.env.example config/dev.env
  echo "已生成 config/dev.env（本机合成环境默认值）"
fi
set -a; source config/dev.env; set +a

if ! docker ps --format '{{.Names}}' | grep -qx cf-product-db; then
  echo "PostgreSQL 容器 cf-product-db 未运行；请先执行 tools/bootstrap.sh"
  exit 1
fi

backend/.venv/bin/python tools/db.py --instance review-lab create
backend/.venv/bin/python tools/db.py --instance pricing-lab create
backend/.venv/bin/python tools/db.py --instance review-lab migrate
backend/.venv/bin/python tools/db.py --instance pricing-lab migrate
tools/build-frontend.sh

# 实例启动时自动执行迁移（公共 + 领域命名空间）并登记绑定；
# 账号由服务端维护入口同步（合成口令仅本机使用）。
backend/.venv/bin/python tools/accounts.py --instance review-lab sync-dev
backend/.venv/bin/python tools/accounts.py --instance pricing-lab sync-dev

mkdir -p output run
for pair in "review-lab 15201" "pricing-lab 15202"; do
  set -- $pair
  instance=$1; port=$2
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "端口 $port 已被占用；请先运行 tools/dev-down.sh 或释放端口"
    exit 1
  fi
  (cd backend && nohup .venv/bin/python -m foundation.server --instance "$instance" --port "$port" \
    > "../output/instance-$instance.log" 2>&1 &)
  for _ in $(seq 1 30); do
    pid=$(pgrep -f "foundation.server --instance $instance --port $port" | head -1) && break
    sleep 0.3
  done
  echo "${pid:-unknown}" > "run/$instance.pid"
  # F05：登记进程归属（pid + 启动时间 + 命令行特征），dev-down 只停止登记内进程
  backend/.venv/bin/python tools/ledger.py record-process "$instance" "$pid" \
    "foundation.server --instance $instance --port $port"
  echo "启动 $instance (pid $pid) → http://127.0.0.1:$port"
done

for pair in "review-lab 15201" "pricing-lab 15202"; do
  set -- $pair
  for _ in $(seq 1 90); do
    if curl -fsS "http://127.0.0.1:$2/api/health" >/dev/null 2>&1; then break; fi
    sleep 0.5
  done
  curl -fsS "http://127.0.0.1:$2/api/health" >/dev/null || {
    echo "$1 启动失败，查看 output/instance-$1.log"; exit 1; }
done

# CF-WO-005：外部服务本机合成替身（独立进程，进程内合成存储与故障注入；
# 与实例数据库彼此独立）。真实供应商认证/联调不在本切片范围。
standin_port=15210
if lsof -nP -iTCP:"$standin_port" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "端口 $standin_port 已被占用；请先运行 tools/dev-down.sh 或释放端口"
  exit 1
fi
(cd backend && nohup .venv/bin/python -m standin --port "$standin_port" \
  > "../output/standin-doc_exchange.log" 2>&1 &)
for _ in $(seq 1 30); do
  pid=$(pgrep -f "standin --port $standin_port" | head -1) && break
  sleep 0.3
done
echo "${pid:-unknown}" > "run/standin-doc_exchange.pid"
backend/.venv/bin/python tools/ledger.py record-process "standin-doc_exchange" "$pid" \
  "standin --port $standin_port"
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:$standin_port/test/stats" >/dev/null 2>&1; then break; fi
  sleep 0.5
done
curl -fsS "http://127.0.0.1:$standin_port/test/stats" >/dev/null || {
  echo "合成替身启动失败，查看 output/standin-doc_exchange.log"; exit 1; }

# CF-WO-006：模型协议替身（独立进程，OpenAI chat completions 合成子集；
# 响应脚本与请求捕获在进程内，非真实模型）。真实模型接入需另行明确授权。
model_port=15211
if lsof -nP -iTCP:"$model_port" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "端口 $model_port 已被占用；请先运行 tools/dev-down.sh 或释放端口"
  exit 1
fi
(cd backend && nohup .venv/bin/python -m modelstandin --port "$model_port" \
  > "../output/modelstandin-default.log" 2>&1 &)
for _ in $(seq 1 30); do
  pid=$(pgrep -f "modelstandin --port $model_port" | head -1) && break
  sleep 0.3
done
echo "${pid:-unknown}" > "run/modelstandin-default.pid"
backend/.venv/bin/python tools/ledger.py record-process "modelstandin-default" "$pid" \
  "modelstandin --port $model_port"
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:$model_port/test/stats" >/dev/null 2>&1; then break; fi
  sleep 0.5
done
curl -fsS "http://127.0.0.1:$model_port/test/stats" >/dev/null || {
  echo "模型协议替身启动失败，查看 output/modelstandin-default.log"; exit 1; }

echo "两个实例与合成替身已就绪：http://127.0.0.1:15201 http://127.0.0.1:15202（外部替身 http://127.0.0.1:$standin_port，模型替身 http://127.0.0.1:$model_port）"
