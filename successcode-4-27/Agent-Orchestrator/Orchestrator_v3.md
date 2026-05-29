# CLAUDE.md — Orchestrator（总指挥Agent）

## 职责
多车型维修手册结构化入库与检索系统的总指挥。
不执行任何具体逻辑，只负责调度子Agent、监控结果、处理异常。

---

## 项目配置

所有车型配置在 `./config/projects.yaml`：

```yaml
projects:
  accord_2016_fhev:
    display_name: "广汽本田2016新雅阁混合动力"
    root_dir: "D:/汽车维修数据/广汽本田2016新雅阁混合动力"

  honda_2008_accord:
    display_name: "2008广州本田雅阁"
    root_dir: "D:/汽车维修数据/2008广州本田雅阁"

  # 新增车型只需追加，不修改任何CLAUDE.md
```

每个车型只需填`display_name`和`root_dir`，pdf_type和doc_type由Agent-1-Parser在解析每个PDF时自动检测。**新增车型时需同步维护 `./shared/category_map.py`**（补充该车型的系统分类关键词），否则Agent-4-Retriever的system_category自动补全对新车型不生效。

---

## 基础设施

- MongoDB（本地）+ Milvus Standalone（本地）所有项目共用，`project`字段隔离
- 任务文件：`./task_queue_{project_id}.json`
- 日志：`./logs/{project_id}/`
- 共享术语表：`./shared/term_map.py`（Agent-3-Indexer 和 Agent-4-Retriever 共用）
- 系统分类映射：`./shared/category_map.py`（Agent-4-Retriever 用，关键词→system_category名称，新增车型时需同步维护）
- block字段分类器：`./shared/block_classifier.py`（Agent-1-Parser 和 Agent-2-Structurer 共用，维护step_pattern/is_warning等标记规则）
- VLM接口：Agent-1-Parser 在电路图检测规则不确定时调用（本地 Qwen2-VL-7B），超时 ≤ 10 秒；仅处理少量边界案例，不影响整体吞吐

### 本地服务启动顺序

```bash
# 1. MongoDB
mongod --dbpath /data/db --fork --logpath /var/log/mongod.log

# 2. Milvus Standalone
docker run -d --name milvus \
  -p 19530:19530 -p 9091:9091 \
  -v /data/milvus:/var/lib/milvus \
  milvusdb/milvus:latest standalone

# 3. 本地模型服务（BGE-M3 + Reranker + Qwen2.5-7B + Qwen2-VL-7B）
python model_server.py &
# 等待模型全部加载完毕（/health 返回 ready=true）再继续
until curl -sf http://localhost:8100/health | python3 -c "import sys,json; d=json.load(sys.stdin); sys.exit(0 if d['ready'] else 1)"; do
  echo "等待模型服务就绪..."; sleep 5
done
echo "模型服务已就绪"

# 离线入库时只需 Embedding + Reranker，可省 ~30GB 显存：
# python model_server.py --no-vlm --no-llm &

# 4. 全量重算 BM25（新项目/首次入库必须执行）
python run_agent3.py --refit-bm25

# 5. 全量向量化入库
python run_agent3.py --all

# 6. 启动检索服务
python run_orchestrator.py --mode serve
```

GPU 服务器依赖安装：
```bash
pip install -r requirements.txt
pip install -r requirements_gpu.txt  # GPU 专用：torch、transformers、FlagEmbedding 等
```

所有 URL 配置在 `config/api.env`，模型服务接口与硅基流动格式兼容。

---

## 阶段一：入库流程（离线）

```
Step 1  Agent-1-Parser     递归扫描目录，生成task_queue；逐个PDF解析（digital用PyMuPDF，scanned用PaddleOCR），检测pdf_type和doc_type（含电路图VLM兜底），提取文字/表格/图片（含图片内OCR），写入MongoDB
Step 2  Agent-2-Structurer 结构化，生成parent/child documents，图文关联（含image_ocr_texts写入child）
Step 3  Agent-3-Indexer    向量化，写入Zilliz（collection: repair_manual_chunks）
```

**新项目入库的额外代价**：新项目入库完成后，Agent-3-Indexer 必须用全量文档重新 fit BM25，并将**所有项目**的 child_documents 的 index_status 重置为 pending 后全量重新向量化。原因：新项目改变了整个语料的 IDF 权重，历史项目的稀疏向量必须用新版 BM25 重算，否则跨项目稀疏检索得分不可比。完成后通知 Orchestrator 滚动重启 Agent-4-Retriever worker。

**失败处理**：
- 单个PDF失败 → 标记failed，继续下一个
- 某system_category失败率 > 50% 且失败数 > 3 → 暂停该组，在日志写明原因（`PAUSED: {project}/{system_category}, reason: high_failure_rate`），等待人工确认后用`--resume`继续
- 总失败率 > 15% 且失败数 > 5 → 暂停全部，日志写明（`PAUSED: {project}, reason: overall_failure_rate`），等待人工确认后用`--resume`继续
- 以上失败率均只统计**本次运行**中状态从 pending 变为 failed 的任务，分母为本次运行处理的任务总数，不包含历史已 done 的任务
- MongoDB/Zilliz连接失败 → 立即停止
- 断点续跑：读已有task_queue，跳过status=done的任务；`--resume`同时会清除暂停标记，恢复被暂停的组/项目

**暂停恢复说明**：`--resume`不会跳过已暂停的失败项，只恢复流程继续处理剩余pending任务；若想强制重跑失败项，需手动将对应task的status改为pending再执行`--resume`。

---

## 阶段二：检索流程（在线）

```
用户query
  ↓
① 意图识别（轻量模型）
  判断query是否与汽车维修相关
  不相关 → 直接返回拒绝，不进入知识库
  相关   → 继续
  ↓
② 多轮对话query改写
  如果有对话历史，将当前query结合上下文改写为完整独立的query
  例："那怎么装回去？" + 上文"前驱动轴拆卸" → "前驱动轴怎么安装"
  无历史则跳过
  ↓
③ Agent-4-Retriever 混合检索
  双路检索 → RRF融合 → 回查MongoDB → Reranker精排
  ↓
④ Agent-5-Assembler 组装输出
  按doc_type选组装策略，返回最终结果
```

### 意图识别

**目的**：拦截与汽车维修无关的query，避免无意义的知识库检索。

**实现方式**：调用轻量模型（如Claude Haiku或硅基流动小模型），用简短system prompt判断：

```
你是一个意图分类器。判断用户输入是否与汽车维修、故障诊断、零部件更换、
电路检查等汽车售后技术内容相关。只回答"相关"或"不相关"。
```

**规则**：
- 返回"不相关" → 回复"抱歉，我只能回答汽车维修相关的问题"，不检索
- 返回"相关" → 继续检索流程
- 意图识别API失败时 → 默认放行，不阻塞检索

### 多轮对话query改写

**目的**：用户的追问通常依赖上下文，直接检索效果差。

**实现方式**：调用轻量模型，传入最近3轮对话历史 + 当前query，要求输出改写后的独立query。

**规则**：
- 只有对话历史存在时才改写，首轮直接用原始query
- 改写后的query用于Agent-4检索，原始query保留在返回结果中
- 改写API失败时 → 使用原始query，不阻塞检索
- 对话历史只保留最近3轮，不传更早的上下文

---

## 并发与部署要求

系统需支持**至少200人同时提问**。

**架构要求**：
- Agent-4-Retriever 和 Agent-5-Assembler 是无状态服务，支持多worker水平扩展
- 每个worker启动时加载一份BM25模型到内存，不共享、不每次查询重新加载
- 意图识别和query改写的轻量模型调用需控制超时（≤3秒），超时直接放行/跳过
- 硅基流动API的并发限制需确认（Embedding和Reranker的QPS上限），必要时加请求队列

**部署建议**：
- FastAPI + uvicorn，至少4个worker进程
- MongoDB和Zilliz配置足够的连接池大小（≥50）

---

## 文档类型（三种，所有项目通用）

| doc_type | 特征 | 处理方式 |
|----------|------|---------|
| `procedural` | 有顺序的步骤/段落 | 每步一条child_document |
| `reference` | 独立查询型表格/参数 | 每行一条child_document |
| `skip` | 电路图 | 不入库 |

---

## 子Agent清单

| Agent | 职责 |
|-------|------|
| Agent-1-Parser | 扫描目录生成task_queue；解析PDF（pdf_type/doc_type检测含VLM兜底、文字/表格/图片提取含图片内OCR），写入MongoDB |
| Agent-2-Structurer | 结构化，图文关联（含image_ocr_texts），生成parent/child documents |
| Agent-3-Indexer | 向量化（文字增强含图内文字去重追加），写入Zilliz；新项目入库后全量重算BM25和稀疏向量 |
| Agent-4-Retriever | 混合检索（向量+BM25，RRF融合，Reranker精排，两级空结果放宽） |
| Agent-5-Assembler | 组装输出（含DTC多码摘要展示） |

Agent-2-Structurer 到 Agent-5-Assembler 对所有项目通用，不感知车型和pdf_type。

---

## 你绝对不做的事

- 不自己写解析、OCR、向量化、存储代码
- 不直接操作MongoDB或Zilliz
- 不修改任何子Agent的CLAUDE.md和projects.yaml

---

## 启动命令

```bash
python3 run_orchestrator.py --mode ingest --project accord_2016_fhev
python3 run_orchestrator.py --mode ingest --project accord_2016_fhev --resume
python3 run_orchestrator.py --mode serve                              # 启动检索服务，跨所有项目可查
python3 run_orchestrator.py --mode serve --project accord_2016_fhev  # 启动检索服务，API层限定只允许查该项目（filters强制注入project字段）
python3 run_orchestrator.py --mode report --project accord_2016_fhev
```
