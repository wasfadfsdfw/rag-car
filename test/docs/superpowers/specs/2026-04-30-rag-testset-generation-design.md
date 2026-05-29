# RAG 测试集生成设计文档

**日期**：2026-04-30  
**项目**：本田雅阁汽车维修手册 RAG 系统评估测试集

---

## 背景

已有一套基于本田雅阁维修手册 PDF 的 RAG 检索系统，PDF 已解析并存入 MongoDB，采用父子文档结构。需要构建 QA 测试集以评估 RAG 系统的检索和回答质量。

---

## 目标

- 生成约 300 条高质量 QA 对（问题 + ground truth 答案 + 来源 chunk）
- 覆盖不同 system_category（发动机、制动、空调等）
- 答案必须来自文档原文，不使用 LLM 参数知识作为 ground truth

---

## 数据结构

**MongoDB 集合：**
- `parent_documents`：顶层文档，字段包括 `doc_type`、`child_count`、`metadata.system_category`
- `child_documents`：子文档，通过 `parent_id` 关联 parent，按 `step_num` 排序

**Parent 筛选条件：**
- `doc_type = "procedural"`（步骤类文档，比 reference 类更易生成有意义的问题）
- `child_count` 在 10–30 之间（内容量适中，不超 token 限制）
- 按 `metadata.system_category` 分组，每组取 10 个 parent

---

## 方案：两阶段混合生成

### Phase 1：MongoDB 查询 + 拼接 full_content

```python
from pymongo import MongoClient

client = MongoClient("...")
db = client["your_db"]

pipeline = [
    {"$match": {
        "doc_type": "procedural",
        "child_count": {"$gte": 10, "$lte": 30}
    }},
    {"$group": {
        "_id": "$metadata.system_category",
        "parents": {"$push": "$$ROOT"}
    }}
]

results = list(db.parent_documents.aggregate(pipeline))

docs = []
for group in results:
    category = group["_id"]
    parents = group["parents"][:10]  # 每组最多取 10 个
    for parent in parents:
        children = list(
            db.child_documents
            .find({"parent_id": parent["_id"]})
            .sort("step_num", 1)
        )
        full_content = "\n".join(c["content"] for c in children)
        docs.append({
            "content": full_content,
            "metadata": {
                "source": str(parent["_id"]),
                "system_category": category,
                "doc_type": parent["doc_type"],
            }
        })
```

### Phase 2：RAGAS TestsetGenerator 生成 200 条 QA

**⚠️ 中文 prompt 问题（必须处理，否则会生成英文问题）**

RAGAS TestsetGenerator 的默认 prompt 是英文，直接跑中文文档会生成英文问题，甚至出现中英混杂。必须覆盖默认 prompt 为中文，否则 API 费用白费。

```python
from langchain_openai import ChatOpenAI
from langchain.schema import Document
from ragas.llms import LangchainLLMWrapper
from ragas.testset import TestsetGenerator
from ragas.testset.transforms.prompts import (
    # 根据实际 ragas 版本找到对应的 prompt 类覆盖
    # 常见需要覆盖的：question_gen_prompt, answer_gen_prompt
)

# 用 DeepSeek 驱动生成（成本低）
llm = ChatOpenAI(
    model="deepseek-chat",
    base_url="https://api.deepseek.com",
    api_key="your_deepseek_key"
)
generator_llm = LangchainLLMWrapper(llm)

langchain_docs = [
    Document(page_content=d["content"], metadata=d["metadata"])
    for d in docs
]

# 覆盖为中文 prompt（以实际 ragas 版本 API 为准）
generator = TestsetGenerator(
    llm=generator_llm,
    # language="chinese" 或手动替换 prompt —— 以实际版本文档为准
)
```

**⚠️ 断点续跑（必须实现，防止中途失败丢失进度）**

RAGAS 生成 200 条约需调用 LLM 400–600 次，网络超时或 API 限流风险高。每处理完一个 parent 立即追加写入，不要等全部完成再保存：

```python
import csv
import os

output_file = "testset_v1.csv"
fieldnames = ["question", "answer", "contexts", "ground_truth", "source", "system_category"]

# 追加模式，支持中断后继续
write_header = not os.path.exists(output_file)
with open(output_file, "a", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=fieldnames)
    if write_header:
        writer.writeheader()

    for doc in langchain_docs:
        try:
            result = generator.generate_with_langchain_docs([doc], testset_size=2)
            for row in result.to_pandas().to_dict("records"):
                writer.writerow(row)
                f.flush()  # 立即写入磁盘
        except Exception as e:
            print(f"跳过 {doc.metadata['source']}：{e}")
            continue
```

**执行顺序**：先单独跑通 Phase 1（确认 docs 数量和内容质量），再接 Phase 2，不要一次全跑。

### Phase 3：人工质量评估（抽样 20–30 条）

按三个维度打分（1–5 分）：

| 维度 | 标准 |
|------|------|
| 答案可查 | 答案是否能在原文 chunk 中找到对应依据 |
| 问题自然 | 中文表达是否符合真实用户提问习惯 |
| 难度分布 | 是否混合了事实题/步骤题/判断题 |

**决策阈值**：三个维度平均分 ≥ 3/5 → 继续使用 RAGAS；否则切换自定义流水线。

### Phase 4（备选）：自定义生成流水线

若 RAGAS 质量不达标，改用：

```
full_content
  → 豆包 Pro：按问题分类模板生成候选问题（锚定 chunk 原文）
  → ground truth = 从原文中提取对应段落（非 LLM 生成）
  → DeepSeek + chunk 原文：对 QA 对打分（0–5 分）
  → 过滤低分（< 3 分）
  → 人工审核
```

### Phase 5：最终测试集

人工二次筛选后，输出格式：

```json
{
  "question": "更换制动液的步骤是什么？",
  "answer": "1. 用注射器抽出储液罐中的旧制动液...",
  "contexts": ["原文 chunk 内容..."],
  "ground_truth": "1. 用注射器抽出储液罐中的旧制动液...",
  "metadata": {
    "source": "parent_id_xxx",
    "system_category": "制动系统",
    "doc_type": "procedural"
  }
}
```

---

## LLM 分工

| 任务 | 模型 | 原因 |
|------|------|------|
| QA 生成（批量） | DeepSeek | 成本低，兼容 OpenAI 格式 |
| 评测打分 | 豆包 Pro | 精度高，适合质量评估 |

---

## 成功标准

- [ ] 覆盖 ≥ 5 个 system_category
- [ ] 最终保留 ≥ 200 条 QA 对
- [ ] 每条 QA 有对应的 ground truth context（原文 chunk）
- [ ] 问题难度分布：事实题 40%、步骤题 40%、判断/推理题 20%
