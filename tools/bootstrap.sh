#!/usr/bin/env bash
# 隔离环境引导：创建本工具专属的 PostgreSQL 容器、安装锁定的 Python/Node 依赖。
# F05：创建的容器带管理标签并登记入账本；复用的已有容器不接管、不登记（清理
# 脚本不会删除它）。锁定依赖安装失败即明确报错退出，不静默回退非锁定安装。
set -euo pipefail
cd "$(dirname "$0")/.."

DB_NAME=cf-product-db
DB_PORT=${CF_DB_PORT:-55441}
LEDGER="python3 tools/ledger.py"

if ! docker ps -a --format '{{.Names}}' | grep -qx "$DB_NAME"; then
  docker run -d --name "$DB_NAME" \
    --label cf.product.managed=product-tools \
    -e POSTGRES_USER=cf_product \
    -e POSTGRES_PASSWORD=cf_product_local \
    -e POSTGRES_DB=postgres \
    -p 127.0.0.1:${DB_PORT}:5432 \
    postgres:16-alpine
  # R2-03：登记不可变容器 ID；同名替换的容器不会被清理脚本误删
  cid=$(docker inspect -f '{{.Id}}' "$DB_NAME")
  $LEDGER record-container "$DB_NAME" postgres:16-alpine "$cid"
  echo "等待 PostgreSQL 就绪…"
  for _ in $(seq 1 60); do
    if docker exec "$DB_NAME" pg_isready -U cf_product >/dev/null 2>&1; then break; fi
    sleep 1
  done
  docker exec "$DB_NAME" pg_isready -U cf_product
  # R6-02：只在确实由本工具创建的这一刻记录服务定位与标识；
  # 复用路径绝不把另一服务自动补记为该容器的已核验归属
  sysid=$(docker exec "$DB_NAME" psql -U cf_product -d postgres -Atc \
          "SELECT system_identifier FROM pg_control_system()")
  $LEDGER record-service "$DB_NAME" "127.0.0.1:${DB_PORT}" "$sysid"
else
  echo "复用已存在的 ${DB_NAME}（无本工具创建登记则不接管：不会启动/停止/删除它；"
  echo "  账本既有服务身份记录保持原样，不被当前 ADMIN_URL 自动改写）"
  if docker inspect -f '{{index .Config.Labels "cf.product.managed"}}' "$DB_NAME" 2>/dev/null \
       | grep -qx "product-tools"; then
    docker start "$DB_NAME" >/dev/null
  elif ! docker ps --format '{{.Names}}' | grep -qx "$DB_NAME"; then
    echo "错误：同名容器存在但未运行且无本工具管理标签，拒绝代为启动（归属不可核验）" >&2
    exit 1
  fi
fi

echo "== Python 依赖（uv 锁定安装，失败即中止）=="
if ! (cd backend && uv sync --frozen); then
  echo "错误：锁定依赖安装失败（uv sync --frozen）。不静默回退为非锁定安装；" >&2
  echo "请先人工核对并更新锁文件（如 uv lock），再重跑本脚本。" >&2
  exit 1
fi

echo "== 前端依赖（npm 锁定安装，失败即中止）=="
if [ -f frontend/package-lock.json ]; then
  (cd frontend && npm ci)
else
  echo "错误：缺少 frontend/package-lock.json；请先人工生成并提交锁文件（npm install --package-lock-only），再重跑。" >&2
  exit 1
fi

echo "bootstrap 完成。下一步：tools/dev-up.sh"
