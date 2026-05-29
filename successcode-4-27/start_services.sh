#!/bin/bash
# start_services.sh — 一键启动所有服务

# 环境变量
export HF_ENDPOINT=https://hf-mirror.com
export HF_HOME=/root/autodl-tmp/cache/huggingface
export BASE_URL="https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443"

WORK_DIR=/root/autodl-tmp/work
LOG_DIR=$WORK_DIR/logs
PYTHON=/root/autodl-tmp/envs/ragenv/bin/python3

mkdir -p $LOG_DIR

# --------------------------------------------------------------------------- #
# 1. MongoDB
# --------------------------------------------------------------------------- #
echo "[1/5] 启动 MongoDB..."
mongod --dbpath /root/autodl-tmp/mongodb/data \
       --logpath /root/autodl-tmp/mongodb/log/mongod.log \
       --bind_ip 127.0.0.1 \
       --fork
echo "MongoDB 启动完成"

# --------------------------------------------------------------------------- #
# 2. Milvus
# --------------------------------------------------------------------------- #
echo "[2/5] 启动 Milvus..."
nohup $PYTHON -c "
from milvus import default_server
default_server.set_base_dir('/root/autodl-tmp/milvus_data')
default_server.wait_for_started = False
default_server.start()
import time
while True: time.sleep(60)
" > /root/autodl-tmp/milvus.log 2>&1 &

echo "等待 Milvus 就绪..."
while true; do
    status=$(curl -s http://localhost:9091/healthz 2>/dev/null)
    if [ "$status" = "OK" ]; then
        echo "Milvus 已就绪"
        break
    fi
    echo "  等待Milvus... $status"
    sleep 10
done

# --------------------------------------------------------------------------- #
# 3. model_server（Embedding + Reranker + Classifier + LLM + VLM）
# --------------------------------------------------------------------------- #
echo "[3/5] 启动 model_server..."
nohup $PYTHON $WORK_DIR/model_server.py > $LOG_DIR/model_server.log 2>&1 &
# 等待model_server就绪（最多等400秒）
echo "等待 model_server 就绪..."
for i in $(seq 1 60); do
    if curl -sf http://localhost:8100/health > /dev/null 2>&1; then
        echo "model_server 已就绪"
        break
    fi
    echo "  等待中... ($((i*5))秒)"
    sleep 5
done

# 检查 model_server 是否就绪
echo "检查 model_server 状态..."
curl -sf http://localhost:8100/health | $PYTHON -c "
import sys, json
d = json.load(sys.stdin)
print(f'  Embedding: {d.get(\"embedding\")}')
print(f'  Reranker:  {d.get(\"reranker\")}')
print(f'  Classifier: {d.get(\"classifier\")}')
print(f'  LLM:       {d.get(\"llm\")}')
print(f'  VLM:       {d.get(\"vlm\")}')
" || echo "  model_server 未就绪，请检查日志"

# --------------------------------------------------------------------------- #
# 4. Orchestrator（FastAPI 服务，端口 8000）
# --------------------------------------------------------------------------- #
echo "[4/5] 启动 Orchestrator..."
nohup $PYTHON $WORK_DIR/run_orchestrator.py --mode serve > $LOG_DIR/orchestrator.log 2>&1 &

# 等待Orchestrator就绪（最多等30秒）
echo "等待 Orchestrator 就绪..."
for i in $(seq 1 6); do
    if curl -sf http://localhost:6006/health > /dev/null 2>&1; then
        echo "Orchestrator 已就绪"
        break
    fi
    echo "  等待中... ($((i*5))秒)"
    sleep 5
done

# --------------------------------------------------------------------------- #
# 5. 健康检查
# --------------------------------------------------------------------------- #
echo "[5/5] 健康检查..."
echo ""
echo "=========================================="
echo "  服务启动完成"
echo "=========================================="
echo ""
echo "  model_server:  http://localhost:8100"
echo "  Orchestrator:  http://localhost:6006"
echo ""
echo "  API 接口:"
echo "    GET  /query          — 同步查询"
echo "    GET  /query/stream   — 流式查询(SSE)"
echo "    GET  /health         — 健康检查"
echo "    GET  /images/{path}  — 图片访问"
echo ""
echo "  测试命令:"
echo "    curl 'http://localhost:6006/query?query=刹车片怎么更换&project=accord_2016_fhev'"
echo "    curl -N 'http://localhost:6006/query/stream?query=刹车片怎么更换&project=accord_2016_fhev'"
echo ""
echo "  日志:"
echo "    model_server:  $LOG_DIR/model_server.log"
echo "    orchestrator:  $LOG_DIR/orchestrator.log"
echo ""