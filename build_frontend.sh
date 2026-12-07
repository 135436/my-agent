#!/usr/bin/env bash
# 构建前端并同步到部署目录 backend/webapp（不生成 source map，避免源码泄露）
set -e
cd "$(dirname "$0")"

cd frontend
GENERATE_SOURCEMAP=false npm run build
cd ..

rm -rf backend/webapp
mkdir -p backend/webapp
cp -r frontend/build/. backend/webapp/
find backend/webapp -name "*.map" -delete

echo "完成：frontend/build 已同步到 backend/webapp（无 source map）。"
echo "提示：静态资源文件名带 hash，刷新浏览器即可加载新版本。"
