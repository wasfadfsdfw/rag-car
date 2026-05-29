# Task Plan

## Goal
从 MongoDB 中的父子文档结构拼接 full_content，先用 RAGAS TestsetGenerator 跑一批测试，
评估生成质量，再决定是否自定义生成逻辑。

## Phases

| Phase | Description | Status |
|-------|-------------|--------|
| 1 | 从 MongoDB 按筛选条件查询 parent，拼接 full_content | pending |
| 2 | 用 RAGAS TestsetGenerator 生成初批 QA 对 | pending |
| 3 | 人工评估生成质量，决定是否自定义生成逻辑 | pending |
| 4 | （如需）自定义生成：豆包生成问题 + 原文答案 + DeepSeek 打分 | pending |
| 5 | 人工二次筛选，形成最终测试集 | pending |

## Decisions
- 先用 RAGAS TestsetGenerator 验证质量，再决定是否自定义 —— 节省开发成本
- ground truth 答案必须来自文档原文，不能用 LLM 生成

## Errors Encountered
| Error | Attempt | Resolution |
|-------|---------|------------|
| — | — | — |
