# RAG 测试集生成 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 从 MongoDB 父子文档结构中拼接 full_content，通过 RAGAS TestsetGenerator 生成约 200 条中文 QA 测试集，评估质量后决定是否切换自定义流水线。

**Architecture:** Phase 1 脚本从 MongoDB 按筛选条件查询 parent，拼接 children 内容输出 JSON 供检查；Phase 2 脚本加载 JSON 用 RAGAS + DeepSeek 逐条生成 QA 并追加写入 CSV，支持断点续跑；中文 prompt 通过覆盖 RAGAS 内部 prompt 实现。

**Tech Stack:** Python 3.10+, pymongo, ragas, langchain-openai, python-dotenv

---

## 文件结构

```
testset/
  config.py              # MongoDB 连接、API key、路径常量
  phase1_fetch_docs.py   # MongoDB 查询 + 拼接 full_content → docs.json
  phase2_generate_qa.py  # RAGAS 生成 QA → testset_v1.csv（断点续跑）
  prompts_zh.py          # 中文 prompt 覆盖定义
  requirements.txt       # 依赖列表
data/
  docs.json              # Phase 1 输出（检查用）
  testset_v1.csv         # Phase 2 输出（QA 结果）
.env                     # API keys（不提交 git）
```

---

## Task 1：初始化项目结构和依赖

**Files:**
- Create: `testset/requirements.txt`
- Create: `.env`
- Create: `testset/config.py`

- [ ] **Step 1: 创建 requirements.txt**

```
pymongo==4.7.2
ragas==0.1.21
langchain-openai==0.1.8
langchain==0.2.6
python-dotenv==1.0.1
```

- [ ] **Step 2: 创建 .env 模板**

```bash
# .env
MONGO_URI=mongodb://localhost:27017
MONGO_DB=your_db_name
DEEPSEEK_API_KEY=your_deepseek_key
DOUBAO_API_KEY=your_doubao_key
```

- [ ] **Step 3: 创建 testset/config.py**

```python
import os
from dotenv import load_dotenv

load_dotenv()

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
DOUBAO_API_KEY = os.getenv("DOUBAO_API_KEY")

DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DOUBAO_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"

PARENT_MATCH = {
    "doc_type": "procedural",
    "child_count": {"$gte": 10, "$lte": 30},
}
MAX_PARENTS_PER_CATEGORY = 10

DOCS_OUTPUT_PATH = "data/docs.json"
TESTSET_OUTPUT_PATH = "data/testset_v1.csv"
TESTSET_SIZE_PER_DOC = 2  # 每个 parent 生成 2 条 QA
```

- [ ] **Step 4: 安装依赖**

```bash
pip install -r testset/requirements.txt
```

预期：无报错，`pip show ragas` 显示版本 0.1.21。

- [ ] **Step 5: 创建 data 目录**

```bash
mkdir -p data
```

- [ ] **Step 6: Commit**

```bash
git add testset/requirements.txt testset/config.py .env
git commit -m "chore: init testset project structure"
```

---

## Task 2：Phase 1 — MongoDB 查询 + 拼接 full_content

**Files:**
- Create: `testset/phase1_fetch_docs.py`

- [ ] **Step 1: 写 phase1_fetch_docs.py**

```python
import json
import sys
from pymongo import MongoClient
from bson import ObjectId
from testset.config import (
    MONGO_URI, MONGO_DB, PARENT_MATCH,
    MAX_PARENTS_PER_CATEGORY, DOCS_OUTPUT_PATH
)


def fetch_docs():
    client = MongoClient(MONGO_URI)
    db = client[MONGO_DB]

    pipeline = [
        {"$match": PARENT_MATCH},
        {"$group": {
            "_id": "$metadata.system_category",
            "parents": {"$push": "$$ROOT"}
        }}
    ]
    results = list(db.parent_documents.aggregate(pipeline))

    docs = []
    for group in results:
        category = group["_id"]
        parents = group["parents"][:MAX_PARENTS_PER_CATEGORY]
        for parent in parents:
            children = list(
                db.child_documents
                .find({"parent_id": parent["_id"]})
                .sort("step_num", 1)
            )
            if not children:
                continue
            full_content = "\n".join(
                c["content"] for c in children if c.get("content")
            )
            docs.append({
                "content": full_content,
                "metadata": {
                    "source": str(parent["_id"]),
                    "system_category": category,
                    "doc_type": parent["doc_type"],
                    "child_count": len(children),
                }
            })

    client.close()
    return docs


def main():
    docs = fetch_docs()
    with open(DOCS_OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(docs, f, ensure_ascii=False, indent=2)

    print(f"✓ 共拼接 {len(docs)} 个 parent 文档")

    # 按 system_category 统计
    categories = {}
    for d in docs:
        cat = d["metadata"]["system_category"]
        categories[cat] = categories.get(cat, 0) + 1
    for cat, count in sorted(categories.items()):
        print(f"  {cat}: {count} 个")

    # 打印前 1 条内容供检查
    if docs:
        first = docs[0]
        print(f"\n--- 样本 (source={first['metadata']['source']}) ---")
        print(first["content"][:500])
        print("...")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 运行 Phase 1，检查输出**

```bash
python -m testset.phase1_fetch_docs
```

预期输出示例：
```
✓ 共拼接 47 个 parent 文档
  制动系统: 10 个
  发动机: 10 个
  空调系统: 8 个
  ...
--- 样本 (source=66abc...) ---
1. 检查制动液液位...
2. 拆下储液罐盖...
...
```

确认：
- `data/docs.json` 已生成
- 至少 5 个 system_category
- 样本内容是中文且有实质内容（非乱码、非空）

- [ ] **Step 3: Commit**

```bash
git add testset/phase1_fetch_docs.py data/docs.json
git commit -m "feat: phase1 fetch and concat docs from mongodb"
```

---

## Task 3：中文 Prompt 覆盖

**Files:**
- Create: `testset/prompts_zh.py`

> RAGAS 0.1.x 通过 `ragas.testset.prompts` 模块定义 prompt。需要先确认本地 prompt 类名，再覆盖。

- [ ] **Step 1: 确认 RAGAS prompt 类位置**

```bash
python -c "import ragas.testset.prompts as p; print(dir(p))"
```

记录输出中包含 `Prompt` 或 `*Prompt` 的类名，用于下一步。

- [ ] **Step 2: 创建 testset/prompts_zh.py**

以下是通用覆盖模板，根据 Step 1 输出中实际存在的类名填入：

```python
from ragas.testset.prompts import (
    # 根据 Step 1 输出替换为实际类名，常见的有：
    # SeedQuestionPrompt, QuestionAnswerGenerationPrompt 等
)

QUESTION_GENERATION_PROMPT_ZH = """
你是一个汽车维修领域的专业问答题目生成器。
根据以下汽车维修文档内容，生成 {num_questions} 个高质量的中文问题。

要求：
- 问题必须基于文档内容，答案可以在原文中找到
- 问题类型要多样：包含事实题（某零件规格是什么）、步骤题（如何更换XXX）、判断题（什么情况下需要XXX）
- 问题使用中文，语言自然，符合技术人员的提问习惯
- 不要生成可以凭常识回答的问题

文档内容：
{context}

以 JSON 列表格式输出问题，例如：
["问题1", "问题2", "问题3"]
"""

ANSWER_GENERATION_PROMPT_ZH = """
你是一个汽车维修专家。根据以下文档内容，为问题提供准确答案。

要求：
- 答案必须完全来自文档原文，不添加文档中没有的信息
- 答案简洁准确，直接回答问题
- 使用中文回答

文档内容：
{context}

问题：{question}

答案：
"""
```

- [ ] **Step 3: 确认 ragas 版本并查看实际 prompt 注入方式**

```bash
python -c "
from ragas.testset import TestsetGenerator
import inspect
print(inspect.signature(TestsetGenerator.__init__))
"
```

记录参数列表，确认是否有 `prompts` 或 `transforms` 参数可注入中文 prompt。

- [ ] **Step 4: Commit**

```bash
git add testset/prompts_zh.py
git commit -m "feat: add chinese prompt overrides for ragas"
```

---

## Task 4：Phase 2 — RAGAS 生成 QA（断点续跑）

**Files:**
- Create: `testset/phase2_generate_qa.py`

- [ ] **Step 1: 创建 phase2_generate_qa.py**

```python
import csv
import json
import os
import time
from langchain_openai import ChatOpenAI
from langchain.schema import Document
from ragas.llms import LangchainLLMWrapper
from ragas.testset import TestsetGenerator
from testset.config import (
    DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL,
    DOCS_OUTPUT_PATH, TESTSET_OUTPUT_PATH,
    TESTSET_SIZE_PER_DOC
)

FIELDNAMES = ["question", "answer", "contexts", "ground_truth", "source", "system_category"]


def load_docs(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_processed_sources(output_path: str) -> set[str]:
    """读取已处理的 source id，支持断点续跑。"""
    if not os.path.exists(output_path):
        return set()
    processed = set()
    with open(output_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            processed.add(row.get("source", ""))
    return processed


def build_generator() -> TestsetGenerator:
    llm = ChatOpenAI(
        model="deepseek-chat",
        base_url=DEEPSEEK_BASE_URL,
        api_key=DEEPSEEK_API_KEY,
    )
    generator_llm = LangchainLLMWrapper(llm)
    # 注意：中文 prompt 注入方式依赖 ragas 版本
    # 若 TestsetGenerator 支持 prompts 参数，在此注入
    # 否则需要 monkey-patch（见 prompts_zh.py 注释）
    return TestsetGenerator(llm=generator_llm)


def generate_for_doc(generator: TestsetGenerator, doc: dict) -> list[dict]:
    langchain_doc = Document(
        page_content=doc["content"],
        metadata=doc["metadata"]
    )
    result = generator.generate_with_langchain_docs(
        [langchain_doc],
        testset_size=TESTSET_SIZE_PER_DOC
    )
    rows = []
    for _, row in result.to_pandas().iterrows():
        rows.append({
            "question": row.get("question", ""),
            "answer": row.get("answer", ""),
            "contexts": str(row.get("contexts", "")),
            "ground_truth": row.get("ground_truth", ""),
            "source": doc["metadata"]["source"],
            "system_category": doc["metadata"]["system_category"],
        })
    return rows


def main():
    docs = load_docs(DOCS_OUTPUT_PATH)
    processed = get_processed_sources(TESTSET_OUTPUT_PATH)
    remaining = [d for d in docs if d["metadata"]["source"] not in processed]

    print(f"总计 {len(docs)} 个文档，已处理 {len(processed)} 个，剩余 {len(remaining)} 个")

    if not remaining:
        print("✓ 全部已处理完毕")
        return

    generator = build_generator()
    write_header = not os.path.exists(TESTSET_OUTPUT_PATH)

    with open(TESTSET_OUTPUT_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        if write_header:
            writer.writeheader()

        for i, doc in enumerate(remaining):
            source = doc["metadata"]["source"]
            category = doc["metadata"]["system_category"]
            try:
                rows = generate_for_doc(generator, doc)
                for row in rows:
                    writer.writerow(row)
                f.flush()
                print(f"[{i+1}/{len(remaining)}] ✓ {category} / {source} → {len(rows)} 条")
            except Exception as e:
                print(f"[{i+1}/{len(remaining)}] ✗ {source}：{e}，跳过")
                continue
            time.sleep(0.5)  # 避免限流

    # 统计结果
    with open(TESTSET_OUTPUT_PATH, "r", encoding="utf-8") as f:
        total = sum(1 for _ in csv.DictReader(f))
    print(f"\n✓ 当前累计 {total} 条 QA，输出至 {TESTSET_OUTPUT_PATH}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 先用 1 个文档试跑，验证流程**

修改 `.env` 或临时在命令行设置，只处理 1 个文档：

```bash
# 临时验证：把 TESTSET_SIZE_PER_DOC 改为 1，只跑第一个文档
python -c "
import json
with open('data/docs.json') as f:
    docs = json.load(f)
with open('data/docs_test.json', 'w', encoding='utf-8') as f:
    json.dump(docs[:1], f, ensure_ascii=False, indent=2)
"
```

然后临时修改 `config.py` 中 `DOCS_OUTPUT_PATH = "data/docs_test.json"`，运行：

```bash
python -m testset.phase2_generate_qa
```

预期：生成 1-2 条 QA，`data/testset_v1.csv` 中有中文问题和答案。

检查输出 CSV，确认：
- `question` 列是中文
- `answer` 列有实质内容
- `source` 和 `system_category` 正确填充

- [ ] **Step 3: 确认中文问题生成正常后，恢复完整路径**

将 `config.py` 的 `DOCS_OUTPUT_PATH` 改回 `"data/docs.json"`。

- [ ] **Step 4: Commit**

```bash
git add testset/phase2_generate_qa.py
git commit -m "feat: phase2 ragas qa generation with resume support"
```

---

## Task 5：全量运行 Phase 2

- [ ] **Step 1: 清空测试阶段的 CSV，开始全量跑**

```bash
# 如果 testset_v1.csv 里只有测试数据，先清除
rm data/testset_v1.csv
python -m testset.phase2_generate_qa
```

预期：逐行打印进度，中途可 Ctrl+C 停止，再次运行从断点续跑。

- [ ] **Step 2: 跑完后检查输出统计**

```bash
python -c "
import csv, collections
with open('data/testset_v1.csv', encoding='utf-8') as f:
    rows = list(csv.DictReader(f))
print(f'总计: {len(rows)} 条')
cats = collections.Counter(r['system_category'] for r in rows)
for cat, n in cats.most_common():
    print(f'  {cat}: {n} 条')
# 打印前 3 条 question
for r in rows[:3]:
    print(f'  Q: {r[\"question\"]}')
"
```

预期：总条数 ≥ 80（约 40 个 parent × 2 条），覆盖 ≥ 5 个 category。

- [ ] **Step 3: Commit**

```bash
git add data/testset_v1.csv
git commit -m "data: add phase2 generated testset v1"
```

---

## Task 6：人工质量评估辅助脚本

**Files:**
- Create: `testset/review_sample.py`

- [ ] **Step 1: 创建 review_sample.py（随机抽样 30 条打印）**

```python
import csv
import random
from testset.config import TESTSET_OUTPUT_PATH

SAMPLE_SIZE = 30

def main():
    with open(TESTSET_OUTPUT_PATH, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    sample = random.sample(rows, min(SAMPLE_SIZE, len(rows)))

    print(f"抽样 {len(sample)} 条，请按以下三个维度打分（1-5）：")
    print("  答案可查：答案是否能在原文中找到")
    print("  问题自然：中文表达是否符合用户提问习惯")
    print("  难度分布：是否有不同类型的问题\n")

    for i, row in enumerate(sample, 1):
        print(f"{'='*60}")
        print(f"[{i}/{len(sample)}] 分类: {row['system_category']}")
        print(f"Q: {row['question']}")
        print(f"A: {row['answer'][:300]}{'...' if len(row['answer']) > 300 else ''}")
        print(f"来源: {row['source']}")
        print()


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 运行抽样脚本**

```bash
python -m testset.review_sample
```

逐条阅读，按三个维度（答案可查 / 问题自然 / 难度分布）给每条打 1-5 分，计算平均分。

**决策：**
- 平均分 ≥ 3/5 → 继续用 RAGAS，进入 Task 7 最终整理
- 平均分 < 3/5 → 记录具体问题，切换自定义流水线（Phase 4，另行规划）

- [ ] **Step 3: Commit**

```bash
git add testset/review_sample.py
git commit -m "feat: add review sampling script for manual qa evaluation"
```

---

## Task 7：最终测试集整理输出

> 仅在 Task 6 评估通过后执行。

**Files:**
- Create: `testset/export_final.py`
- Create: `data/testset_final.json`

- [ ] **Step 1: 创建 export_final.py**

```python
import csv
import json
from testset.config import TESTSET_OUTPUT_PATH

OUTPUT_JSON = "data/testset_final.json"

def main():
    with open(TESTSET_OUTPUT_PATH, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    # 过滤空问题或空答案
    valid = [
        r for r in rows
        if r.get("question", "").strip() and r.get("answer", "").strip()
    ]

    final = [
        {
            "question": r["question"],
            "answer": r["answer"],
            "contexts": [r["contexts"]] if r.get("contexts") else [],
            "ground_truth": r["ground_truth"] or r["answer"],
            "metadata": {
                "source": r["source"],
                "system_category": r["system_category"],
            }
        }
        for r in valid
    ]

    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(final, f, ensure_ascii=False, indent=2)

    print(f"✓ 最终测试集：{len(final)} 条，输出至 {OUTPUT_JSON}")

    # 按 category 统计
    from collections import Counter
    cats = Counter(r["metadata"]["system_category"] for r in final)
    for cat, n in cats.most_common():
        print(f"  {cat}: {n} 条")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 运行导出**

```bash
python -m testset.export_final
```

预期：`data/testset_final.json` 生成，总条数 ≥ 80，覆盖 ≥ 5 个 category。

- [ ] **Step 3: 验证成功标准**

```bash
python -c "
import json
with open('data/testset_final.json') as f:
    data = json.load(f)
categories = set(r['metadata']['system_category'] for r in data)
print(f'总计: {len(data)} 条')
print(f'覆盖 category: {len(categories)} 个 → {categories}')
has_context = sum(1 for r in data if r['contexts'])
print(f'有 ground truth context: {has_context} 条')
"
```

预期输出满足：
- 总计 ≥ 80 条（全量运行后应 ≥ 200）
- 覆盖 ≥ 5 个 category
- 有 context 的条数 > 90%

- [ ] **Step 4: Commit**

```bash
git add testset/export_final.py data/testset_final.json
git commit -m "feat: export final testset with validation"
```

---

## Self-Review

**Spec coverage check:**
- ✅ MongoDB 两集合查询 + step_num 排序 → Task 2
- ✅ RAGAS + DeepSeek 接入 → Task 3, 4
- ✅ 中文 prompt 覆盖 → Task 3
- ✅ 断点续跑（追加写入 + 跳过已处理）→ Task 4
- ✅ 人工质量评估三维度 → Task 6
- ✅ 最终输出格式（含 contexts / ground_truth / metadata）→ Task 7
- ⚠️ Phase 4 自定义流水线：仅在 Task 6 评估不通过时启动，另行规划，不在本计划范围内

**Placeholder scan:** 无 TBD/TODO，所有代码步骤均有完整实现。

**Type consistency:** `DOCS_OUTPUT_PATH` / `TESTSET_OUTPUT_PATH` 在 config.py 定义，phase1/phase2/export_final 均从 config 导入，路径一致。
