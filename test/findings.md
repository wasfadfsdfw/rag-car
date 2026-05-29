# Findings

## 项目背景
- 数据：本田雅阁汽车维修手册 PDF（2008款、2016混合动力），含维修手册和电路图
- 已有：RAG 检索系统，PDF 已解析并存入 MongoDB，做了父子文档关联
- 目标：生成 QA 测试集，评估 RAG 系统质量

## MongoDB 数据结构
- 两个独立集合：parent_documents 和 child_documents
- 关联方式：child.parent_id = parent._id
- parent 字段：doc_type（顶层）、child_count（顶层）、system_category（在 metadata.system_category）
- child 排序字段：step_num（不是 order）
- 筛选条件：doc_type=procedural, child_count 10-30, 按 metadata.system_category 覆盖

## 覆盖面目标
- 每个 system_category 取 10 个 parent
- RAGAS 自动生成约 200 条 QA 作为基础评测集，总目标 300 对
- 人工核对后保留高质量问题

## API 配置（最终确认）
- 平台：SiliconFlow（统一入口）
- base_url：https://api.siliconflow.cn/v1
- 生成模型：deepseek-ai/DeepSeek-V3
- 评分模型：MiniMaxAI/MiniMax-M2.5
- env key：SILICONFLOW_API_KEY（原 DEEPSEEK_API_KEY / DOUBAO_API_KEY 已废弃）

## 已知坑（必须规避）
- **RAGAS 中文 prompt**：默认 prompt 是英文，直接跑中文文档会生成英文问题。必须覆盖 prompt 为中文，否则 API 费用白费。
- **断点续跑**：生成 200 条约调用 LLM 400-600 次，必须追加写入 CSV（`open(file, "a")` + `f.flush()`），不能等全部跑完再保存。
- **执行顺序**：先单独跑通 Phase 1 确认 docs 质量，再接 Phase 2，不要一次全跑。
