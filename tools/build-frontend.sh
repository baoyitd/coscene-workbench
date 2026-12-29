#!/usr/bin/env bash
# 为每个配置实例构建前端 bundle（同一公共外壳 + 清单注入的领域页面）。
set -euo pipefail
cd "$(dirname "$0")/../frontend"
packages=$(python3 -c "
import json
for item in json.load(open('../config/instances.json'))['instances']:
    print(item['id'], item['package'])
")
while read -r instance package; do
  [ -z "$instance" ] && continue
  echo "构建实例前端: $instance <- $package"
  CF_INSTANCE="$instance" CF_MANIFEST="../$package/manifest.json" npm run build >/dev/null
done <<< "$packages"
ls -d dist/*/ | sed 's/^/输出: /'
