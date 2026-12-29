#!/usr/bin/env bash
# 前端构建检查：锁定依赖 + 为两个实例构建 bundle，写入 output/ 证据（默认）。
# CF-WO-003：输出文件可用 CF_FRONTEND_OUT 重定向（不覆盖既有证据）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${CF_FRONTEND_OUT:-output/frontend-build.txt}"
mkdir -p "$(dirname "$OUT")"
(cd frontend && npm ci --prefer-offline 2>&1 | tail -2)
tools/build-frontend.sh 2>&1 | tee "$OUT" | tail -6
node -e '
const fs = require("fs");
for (const id of ["review-lab", "pricing-lab"]) {
  const html = fs.readFileSync(`frontend/dist/${id}/index.html`, "utf8");
  const js = fs.readdirSync(`frontend/dist/${id}/assets`).filter((f) => f.endsWith(".js"));
  if (!js.length) throw new Error(`缺少 ${id} 的前端产物`);
  console.log(`${id}: ${html.length}B html, ${js.length} 个 js 产物`);
}'
echo "前端构建证据写入 $OUT"
