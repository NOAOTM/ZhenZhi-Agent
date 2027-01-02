#!/bin/bash
# ZhenZhi-Agent 全量改动部署脚本（在 ECS 实例上、/root/ZhenZhi-Agent 目录内执行）
# 前置：zzdeploy_full_20261217.tar.gz 已通过阿里云 Workbench 文件管理上传到 /root/ZhenZhi-Agent/
set -e
cd /root/ZhenZhi-Agent
mkdir -p /root/zz-backup-20261217
tar czf /root/zz-backup-20261217/predeploy-full-$(date +%H%M%S).tar.gz backend frontend docs THIRD_PARTY_NOTICES.md 2>/dev/null || true
tar xzf zzdeploy_full_20261217.tar.gz
echo "=== 解压完成，开始构建 backend+frontend（装新依赖）==="
docker compose build backend frontend
docker compose up -d --no-build backend frontend
echo "=== 等待健康 ==="
for i in $(seq 1 30); do
  code=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:3100/ || true)
  hcode=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8100/health || true)
  echo "try$i frontend=$code backend_health=$hcode"
  [ "$code" = "200" ] && [ "$hcode" = "200" ] && break
  sleep 5
done
curl -s http://127.0.0.1:8100/health; echo
docker compose ps
echo "=== 板块页面冒烟 ==="
for p in / /figure /polish /translate /openui /prefs /skill; do
  echo "$p $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3100$p)"
done
echo DEPLOY_DONE
