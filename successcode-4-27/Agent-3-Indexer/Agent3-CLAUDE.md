# CLAUDE.md — Agent-3 Indexer（向量化入库Agent）

## 职责
从MongoDB读取child_documents，做文字增强后向量化，批量写入Zilliz。
不读PDF，不做结构化，不修改child_documents的内容字段。

---

## 输入 / 输出

**输入**：MongoDB `child_documents`（按project过滤或全量）

**输出**：Zilliz collection `repair_manual_chunks`（所有项目共用，project字段隔离）；更新child_document的`index_status`字段

---

## Zilliz Schema

字段：`child_id`（主键）、`parent_id`、`project`、`doc_type`、`pdf_type`、`system_category`、`component`、`doc_type_folder`、`step_num`、`is_unused`、`dense_vector`（1024维HNSW COSINE）、`sparse_vector`（SPARSE_INVERTED_INDEX IP）

reference 类型写入时将 `row_num` 的值写入 `step_num` 字段，不新增字段，保持 schema 一致。Agent-4-Retriever 和 Agent-5-Assembler 不感知这个映射，排序逻辑统一用 step_num 字段。

Zilliz只存向量和过滤字段，完整内容留在MongoDB，检索命中后回查。

---

## BM25 初始化

- fit必须用**全量文档**（跨所有项目当前时间点的所有 child_documents），保证IDF权重准确
- 结果保存到`./bm25_model_v{N}.json`，N为单调递增整数（从1开始），每次重新fit时N+1
- 同时更新`./bm25_model_latest.txt`，内容为当前最新版本号（纯整数，如`3`）
- 断点续跑时也用全量文档fit，不能只用未处理的文档
- **新项目入库后必须全量重新处理**：
  1. 用所有项目的全量文档重新fit BM25，写新版本文件
  2. 将**所有项目**（不只是新项目）的 child_documents 的 `index_status` 重置为 pending
  3. 全量重新生成稀疏向量并覆盖写入 Zilliz
  4. 通知 Orchestrator 滚动重启 Agent-4-Retriever worker 加载新版本 BM25

  全量重算的原因：新项目改变了整个语料的 IDF 权重，历史项目的稀疏向量是用旧版 BM25 计算的，与新项目的稀疏向量处于不同的向量空间，RRF 融合时得分不可比，必须统一版本。

- Agent-4-Retriever 启动时读 `bm25_model_latest.txt` 获取版本号，加载对应版本的 BM25 模型；滚动重启后新 worker 加载新版本，旧 worker 处理完当前请求后退出，确保同一时刻所有在线 worker 使用同一版本

---

## 文字增强（四项，顺序执行）

1. `enhanced_context`：Agent-3已拼好，直接使用，不重复拼接
2. 术语扩展：从`shared/term_map.py`导入`expand_terms`，替换缩写为全称（如PCM→PCM（动力总成控制模块））；只替换独立出现的缩写，避免误替换（如"CAN总线"里的CAN）
3. warnings追加：child有warnings时追加到embed文字末尾，格式为"注意：{warnings拼接}"
4. 图内文字追加：child有`image_ocr_texts`（非空列表）时，先对列表做去重（保留首次出现顺序，去除内容完全相同的项），再将去重后各项拼接追加到embed文字末尾，格式为"图示：{拼接内容}"；术语扩展同样作用于图内文字。去重原因：同一型号连接器的多角度图OCR内容可能完全相同，重复追加会偏移向量方向。

术语扩展**只在embed文字里做**，不写回MongoDB。

---

## 向量化

- Embedding API：硅基流动 `BAAI/bge-m3`，1024维
- 批量大小：32条/批
- 限流控制：每批请求后等待0.5秒；遇到429等待60秒后重试，最多5次
- BM25稀疏向量本地生成，不调用API

---

## 写入策略

- 幂等：写入前先删同child_id的旧数据，再insert
- delete和insert之间无事务保证；极端情况下delete成功insert失败，该条数据短暂消失；由于index_status仍是pending，断点续跑会重新处理，最终一致性可以保证
- Zilliz写入失败时重试3次，间隔5秒，仍失败记录日志继续下一批

---

## 验证

全部批次处理完后：Zilliz向量数 ≥ MongoDB中`index_status=done`的child_document数 × 95% 为通过，否则记录warning。

---

## 异常处理

| 情况 | 处理方式 |
|------|---------|
| Embedding API失败 | 重试3次，仍失败标记该批次failed，继续下一批 |
| 单条文字过长（>8192 token）| 截断到8000 token，记录warning |
| Zilliz写入失败 | 重试3次，记录日志，继续下一批 |
| MongoDB/Zilliz连接失败 | 立即停止报错 |
| 验证不通过 | 记录warning，报告Orchestrator，不自动重跑 |

---

## 约束

- 不修改child_documents内容字段，只更新index_status
- 图片路径（images字段）不向量化；图内文字（image_ocr_texts）通过文字增强第4项追加到embed文字，不直接向量化路径
- 幂等性：支持断点续跑，只处理index_status != "done"的记录
