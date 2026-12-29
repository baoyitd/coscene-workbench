#!/usr/bin/env bash
# 只清理本工具创建且身份可核验的资源（F05/R2-03/R3-03/R4-04）：
# 实例进程（核验后停止）、账本登记的数据库、账本登记的容器（按已核验不可变 ID）。
# 复用的已有资源与他人资源一律保留并明确说明；绝不按固定名称/前缀删除。
# R4-04：任一删除被拒、失败、身份不可证明或仍有未核验资源时，保留其数据库
# 服务及账本并返回非零；库目录核验必须使用活动账本（CF_LEDGER_FILE）；
# 缺少执行核验所需的解释器/依赖时不得跳过保护继续删除。
set -euo pipefail
cd "$(dirname "$0")/.."

tools/dev-down.sh || true
if [ "${1:-}" = "--keep-database" ]; then
  echo "保留数据库容器与逻辑库"
  exit 0
fi

PY="backend/.venv/bin/python"
[ -x "$PY" ] || PY=""
if [ -z "$PY" ]; then
  # 缺少解释器：无法执行数据库归属核验，不得跳过保护删除容器（R4-04/S08）
  echo "缺少后端解释器 backend/.venv/bin/python，无法执行数据库归属核验：" \
       "保留数据库服务、账本与容器" >&2
  exit 1
fi

db_failed=0
for instance in review-lab pricing-lab; do
  # db.py drop 自带身份核验：未登记、归属矛盾或不可核验的库会拒绝删除并说明；
  # 在已核验的同一服务上库已消失时按规则清账（视为该库已清理）
  if ! "$PY" tools/db.py --instance "$instance" drop; then
    db_failed=1
  fi
done

# R4-04：数据库删除被拒/失败时，不得继续停止/删除承载这些库的数据库服务
if [ "$db_failed" -ne 0 ]; then
  echo "存在未能清理或归属不可核验的数据库：保留数据库容器与账本，先人工核对" >&2
  exit 1
fi

# 即使容器由本轮创建，服务上仍有未核验数据库时不得关停共享服务；
# 核验使用与实际操作一致的活动账本（CF_LEDGER_FILE），"名字在账本里"
# 不等于身份已验证（R4-04/S08）。
container_kept=0
if docker ps -a --format '{{.Names}}' | grep -qx cf-product-db; then
  if ! extra_dbs=$("$PY" tools/db.py check-service); then
    echo "数据库服务不可达，无法核验容器内资源：保留容器 cf-product-db" >&2
    exit 1
  fi
  if [ -n "$extra_dbs" ]; then
    echo "容器内仍有未核验数据库（${extra_dbs}）：保留容器 cf-product-db，避免关停共享服务" >&2
    exit 1
  fi
  # R5-04：证明所查数据库服务与目标容器对应（账本记录的服务定位与标识；
  # 缺字段的旧账本、错配或服务替换都保留并非零）
  if ! "$PY" tools/db.py check-container --container cf-product-db; then
    echo "无法证明数据库服务与容器 cf-product-db 对应：保留容器与账本" >&2
    exit 1
  fi
  # R4-04/S09：检查与删除都基于同一个已核验的不可变容器 ID；检查后同名替换
  # 或 ID/标签不符时保留登记并明确失败，不得按名称删除另一容器。
  recorded_id=$("$PY" tools/ledger.py container-id cf-product-db || true)
  current_id=$(docker inspect -f '{{.Id}}' cf-product-db 2>/dev/null || true)
  current_label=$(docker inspect -f '{{index .Config.Labels "cf.product.managed"}}' cf-product-db 2>/dev/null || true)
  if [ -n "$recorded_id" ] && [ "$recorded_id" = "$current_id" ] && [ "$current_label" = "product-tools" ]; then
    if docker rm -f "$current_id"; then
      "$PY" tools/ledger.py forget-container cf-product-db
      echo "已删除本工具创建且身份一致的容器 cf-product-db"
    else
      echo "容器 cf-product-db 删除失败：保留账本登记，先人工核对" >&2
      container_kept=1
    fi
  else
    echo "保留容器 cf-product-db：登记 ID 与当前不一致或缺少管理标签，归属不可核验" >&2
    container_kept=1
  fi
fi

if [ "$container_kept" -ne 0 ]; then
  exit 1
fi
