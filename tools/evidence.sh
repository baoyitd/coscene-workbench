#!/usr/bin/env bash
# 一键证据：backend（后端自动化）| browser（真实浏览器，含真实进程重启）。
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-all}" in
  backend)  tools/test-backend.sh ;;
  frontend) tools/test-frontend.sh ;;
  browser)  tools/browser-evidence.sh ;;
  all)      tools/test-frontend.sh && tools/test-backend.sh && tools/browser-evidence.sh ;;
  *) echo "用法: tools/evidence.sh [backend|frontend|browser|all]"; exit 1 ;;
esac
