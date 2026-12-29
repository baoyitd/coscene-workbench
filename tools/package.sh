#!/usr/bin/env bash
# CF-WO-008：从固定源码提交构建可复现的最小交付归档（本机手工分发材料）。
#
# 内容 = git 跟踪的 product/ 全部文件（backend 含测试、config 模板、frontend 源码与
# 锁文件、tools、docs、README）+ VERSION.txt（源码/契约/包版本记录）。
# 天然不含：数据库、运行账本、.env/凭据、node_modules/.venv/dist/output 等
# 未跟踪生成物，以及仓库中 product/ 之外的资料。
#
# 用法：tools/package.sh [--commit <sha>] [--output <dir>]
# 产物：<output>/cf-product-<short12>.tar.gz（顶层目录 cf-product-<short12>/product/...）
set -euo pipefail
PRODUCT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$PRODUCT_ROOT/.." && pwd)"
cd "$PRODUCT_ROOT"

COMMIT=""
OUTPUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --commit) COMMIT="$2"; shift 2 ;;
    --output) OUTPUT="$2"; shift 2 ;;
    *) echo "用法: tools/package.sh [--commit <sha>] [--output <dir>]" >&2; exit 1 ;;
  esac
done
COMMIT=${COMMIT:-$(git rev-parse HEAD)}
OUTPUT=${OUTPUT:-output/package}
SHORT=$(git rev-parse --short=12 "$COMMIT")
NAME="cf-product-$SHORT"
mkdir -p "$OUTPUT"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
git -C "$REPO_ROOT" archive "$COMMIT" product | tar -x -C "$WORK"
CONTRACT=$(python3 -c "
import re
text = open('$WORK/product/backend/foundation/__init__.py').read()
print(re.search(r'CONTRACT = \"([^\"]+)\"', text).group(1))")
PYREQ=$(python3 -c "
import re
text = open('$WORK/product/backend/pyproject.toml').read()
print(re.search(r'requires-python = \"([^\"]+)\"', text).group(1))")
# R1-02：Node 要求与锁定构建依赖的 engines 一致（取 vite/rolldown 的声明并集），
# 不写低于锁定依赖约束的“>= 20”；实际验证环境另在交付文档记录。
NODEREQ=$(python3 -c "
import json
lock = json.load(open('$WORK/product/frontend/package-lock.json'))
reqs = set()
for key, entry in lock['packages'].items():
    if key in ('node_modules/vite', 'node_modules/rolldown') and entry.get('engines', {}).get('node'):
        reqs.add(entry['engines']['node'])
print(' + '.join(sorted(reqs)) if reqs else '>= 22')")
{
  echo "package: ${NAME}"
  echo "source_commit: ${COMMIT}"
  echo "contract: ${CONTRACT}"
  echo "python: ${PYREQ}（uv 锁定安装 backend/uv.lock）"
  echo "node: ${NODEREQ}（按锁定构建依赖 vite/rolldown 的 engines 声明；npm 锁定安装 frontend/package-lock.json）"
  echo "postgresql: 16（独立服务，测试以 postgres:16-alpine 验证）"
  echo "created_by: tools/package.sh @ $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$WORK/product/VERSION.txt"

# 顶层目录为 cf-product-<short>/product/...（macOS bsdtar 无 --transform）；
# COPYFILE_DISABLE=1 避免 bsdtar 写入 macOS AppleDouble（._*）元数据条目（R1-02）
mkdir -p "$WORK/${NAME}"
mv "$WORK/product" "$WORK/${NAME}/"
COPYFILE_DISABLE=1 tar -czf "$OUTPUT/$NAME.tar.gz" -C "$WORK" "${NAME}"
ls -l "$OUTPUT/$NAME.tar.gz"
echo "SHA256: $(shasum -a 256 "$OUTPUT/$NAME.tar.gz" | awk '{print $1}')"
