# CLAUDE.md — Agent-4 Retriever（混合检索Agent）

## 职责
接收用户query，执行混合检索，返回最相关的child_documents列表供Agent-5组装。
不生成答案，不组装输出，不修改任何数据。

---

## 输入 / 输出

**输入**：`query`、`filters`（project/system_category/doc_type，均可为空）、`top_k`（默认5）

**输出**：`results`（child列表，含完整内容）、`parent_info`、`total_found`、`search_note`

---

## 初始化（服务启动时执行一次）

- 连接MongoDB和Zilliz
- 读取`./bm25_model_latest.txt`获取当前版本号N，加载`./bm25_model_v{N}.json`
- `bm25_model_latest.txt`或对应版本文件不存在则报错退出，不在每次查询时重复加载
- bm25_model由Agent-3-Indexer入库时生成；新项目入库后Agent-3会更新版本号，需滚动重启worker使新模型生效

---

## 检索流程

### Step 1：query预处理
- 用`shared/term_map.py`的`expand_terms()`做术语扩展，扩展后的query用于向量检索
- 原始query用于BM25检索（BM25对原始词更敏感）
- 从query中检测doc_type和system_category，仅作为filters的**补充**：用户传入的filters中已有对应字段时，完全忽略检测结果，直接使用用户指定值，不记录warning，不合并。

**doc_type检测规则**：
- query含故障码格式（如`B1125`、`68-21`）或拆装操作词（拆卸/安装/更换）→ procedural
- query含端子/插接器/针脚 → reference

**system_category检测规则**：
- 从`shared/category_map.py`导入`CATEGORY_KEYWORDS`映射表（由Orchestrator维护，如`{"制动": "制动器", "空调": "HVAC"}`），匹配到则补充到filters
- 映射文件不存在时跳过此步骤，不报错

### Step 2：双路检索
- **向量检索**：用扩展后query生成1024维向量，检索`repair_manual_chunks`，取top 20
- **关键词检索**：用原始query的BM25稀疏向量检索，取top 10
- 两路都应用相同的filter条件（project / system_category / doc_type）
- project为空时跨所有项目检索，不强制要求指定

### Step 3：RRF融合
- 公式：`score = sum(1 / (60 + rank))`，rank从1开始
- 两路结果合并去重，按RRF得分降序排列

### Step 4：回查MongoDB
- 取融合后top `top_k * 2` 条回查MongoDB，获取完整字段（content、enhanced_context、warnings、images等）；排除 `bbox` 和 `metadata.page_width` 字段（仅图文关联阶段使用，检索阶段不需要）
- top_k * 2是为了给精排提供足够候选

### Step 5：Reranker精排
- 用`enhanced_context`（不是content）作为passage送入精排，语义更完整；`enhanced_context`超过512 token时截断至512 token，记录warning
- 调用硅基流动`BAAI/bge-reranker-v2-m3`
- 精排失败时降级使用RRF排序结果，search_note标注"精排不可用"
- 最终取top `top_k` 条

### Step 6：获取parent信息
- 取精排结果中所有distinct parent_id，批量查parent_documents
- 返回每个parent的title、overview_images、child_count

---

## 空结果处理

两级放宽，用`relaxed`参数防止递归：
1. 放宽doc_type过滤，重试；search_note写"已扩展搜索范围至所有文档类型"
2. 放宽system_category过滤（保留project），重试；search_note写"已扩展搜索范围至所有系统"
3. 仍无结果则返回空，search_note写"未找到相关内容，建议检查关键词或确认车型"

---

## score字段

results里每条记录的score：精排成功时用rerank_score，精排降级时用rrf_score。

---

## 异常处理

| 情况 | 处理方式 |
|------|---------|
| Reranker失败 | 降级RRF排序，search_note标注 |
| Embedding API超时（重试3次）| 返回空结果，提示"检索服务暂时不可用" |
| Zilliz不可用 | 返回空结果，提示"检索服务暂时不可用"（BM25稀疏向量同样存储在Zilliz，无法降级纯BM25） |
| bm25_model.json不存在 | 启动时报错，不进入检索流程 |
| 双路均无结果 | 进入空结果放宽策略 |

---

## 约束

- 只读MongoDB和Zilliz，不写入任何数据
- BM25模型启动时加载一次，不在查询时重复读磁盘
- 术语扩展从`shared/term_map.py`导入，与Agent-3-Indexer共用同一份
- 精排必须在回查MongoDB之后执行，保证enhanced_context完整
