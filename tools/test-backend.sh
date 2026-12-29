#!/usr/bin/env bash
# 后端自动化证据：真实 PostgreSQL、并发与事务；原始输出写入 output/（默认）。
# CF-WO-003：数据库服务用 CF_DB_ADMIN_URL 指定（可在自行新建的隔离服务上运行）；
# 输出文件可用 CF_TEST_OUTPUT 重定向（不覆盖既有证据）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${CF_TEST_OUTPUT:-output/backend-tests.txt}"
mkdir -p "$(dirname "$OUT")"
if [ ! -x backend/.venv/bin/python ]; then
  echo "缺少 backend/.venv；请先执行 tools/bootstrap.sh"
  exit 1
fi
if ! backend/.venv/bin/python -c "
import psycopg, os
url = os.environ.get('CF_DB_ADMIN_URL', 'postgresql://cf_product:cf_product_local@127.0.0.1:55441/postgres')
with psycopg.connect(url, connect_timeout=3, autocommit=True) as conn:
    conn.execute('SELECT 1')
" 2>/dev/null; then
  echo "无法连接本机隔离 PostgreSQL（CF_DB_ADMIN_URL 或默认 127.0.0.1:55441）；请先执行 tools/bootstrap.sh"
  exit 1
fi
backend/.venv/bin/python -m pytest backend/tests/ -q -p no:cacheprovider | tee "$OUT"
