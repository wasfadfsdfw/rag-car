#!/bin/bash
echo "停止所有服务..."
kill $(ps aux | grep run_orchestrator | grep -v grep | awk '{print $2}') 2>/dev/null && echo "Orchestrator已停止"
kill $(ps aux | grep model_server | grep -v grep | awk '{print $2}') 2>/dev/null && echo "model_server已停止"
mongod --shutdown --dbpath /root/autodl-tmp/mongodb/data && echo "MongoDB已停止"
echo "所有服务已停止"
