# Task Plan: Automotive RAG System — Orchestrator API & Frontend Integration

## Goal
完整的汽车维修手册 RAG 系统已上线运行，当前阶段专注于 Orchestrator API 完善和同事前端对接。

## Current Phase
Phase 9 — 前端对接调试

## Phases

### Phase 1-5: 系统构建（已完成）
- [x] Agent-1 Parser、Agent-2 Structurer、Agent-3 Indexer
- [x] Agent-4 Retriever（混合检索：向量 + BM25 + Reranker）
- [x] Agent-5 Assembler
- [x] Orchestrator 服务上线
- **Status:** complete

### Phase 6: 召回与 Prompt 优化（已完成）
- [x] 修复 /query/stream DTC 精确匹配逻辑（MongoDB ObjectId 类型问题）
- [x] /query/stream 加入 DTC 精确匹配
- [x] 统一输出章节格式（6节）
- [x] max_tokens 从 1024 调整为 3000
- **Status:** complete

### Phase 7: /query/dtc/stream 接口完善（已完成）
- [x] 单码/多码模式自动切换（is_multi）
- [x] 每个 Active 故障码单独检索
- [x] 加入 vehicle.engine、systems[].name、faultCodes[].description
- [x] 加入 language 字段（16种语言）
- [x] meta 事件结构化（含 vehicle/language/dtc_codes 对象数组）
- [x] 多码改为融合分析（4章节：故障码解释/原因分析/潜在问题/解决方案）
- [x] 章节标题按语言动态切换（_sections_titles/_multi_sections）
- [x] 所有中文硬编码注释改为 _i18n/_t 多语言字典
- [x] 车辆信息前置：后端硬输出 _vehicle_header（不依赖 LLM）
- [x] _vehicle_header 加标题（## 车辆信息 / ## Vehicle Information 等）
- [x] history_info 标签本地化
- [x] prompt 全部改为英文指令
- [x] API_DOC_DTC.md 精简版文档生成
- **Status:** complete

### Phase 8: 部署与运维
- [x] start_services.sh 统一使用 ragenv python 路径
- [x] model_server.py 默认模型路径改为 modelscope 本地路径
- [x] run_orchestrator.py 启动时自动 load_collection
- [ ] 多车型支持（project 参数扩展）
- **Status:** in_progress

### Phase 9: 前端对接调试
- [ ] 同事前端接入测试
- [ ] 验证单码/多码输出格式
- [ ] 验证多语言输出
- **Status:** in_progress

## 当前服务地址
- 外网：https://u879384-y2lv-b36c9aaf.westb.seetacloud.com:8443
- 内网：http://localhost:6006

## 接口清单
| 接口 | 用途 |
|------|------|
| GET /query/stream | 网页测试用，文本输入流式查询 |
| POST /query/dtc/stream | 同事前端接口，结构化 DTC 查询 |
| GET /health | 健康检查 |
| DELETE /history/{session_id} | 清除会话 |

## 关键决策
| 决策 | 原因 |
|------|------|
| 多码改为融合分析 | 同事反馈，逐个报告信息割裂 |
| 车辆信息后端硬输出 | LLM 不可靠，后端直接 yield token |
| 章节标题/注释全部本地化 | 非中文语言时不能混入中文 |
| 语言指令放 prompt 最前面 | LLM 对开头指令遵从度更高 |
| 参考视频章节保留 | 用户决定不改 |
| language 默认 ZH | 向后兼容 |

## Errors Encountered
| 错误 | 解决方案 |
|------|---------|
| MongoDB ObjectId vs 字符串类型不匹配 | hit_parent_ids 保留 ObjectId 类型 |
| /query/stream 不走 DTC 精确匹配 | 加入正则检测故障码 |
| prompt 语法错误（全角引号） | 改为单引号 |
| start_services.sh 用系统 python | 改用绝对路径 $PYTHON 变量 |
| 车辆信息前置 LLM 不执行 | 改为后端直接 yield token 硬输出 |
| 多语言输出混入中文 | prompt 改英文 + 章节标题本地化 + history_info 标签本地化 |
