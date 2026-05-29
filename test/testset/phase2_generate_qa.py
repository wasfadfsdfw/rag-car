import csv
import json
import os
import time
from langchain_openai import ChatOpenAI
from langchain.schema import Document
from ragas.llms import LangchainLLMWrapper
from ragas.testset import TestsetGenerator
from testset.config import (
    SILICONFLOW_API_KEY, SILICONFLOW_BASE_URL, GENERATOR_MODEL,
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
        model=GENERATOR_MODEL,
        base_url=SILICONFLOW_BASE_URL,
        api_key=SILICONFLOW_API_KEY,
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

    with open(TESTSET_OUTPUT_PATH, "r", encoding="utf-8") as f:
        total = sum(1 for _ in csv.DictReader(f))
    print(f"\n✓ 当前累计 {total} 条 QA，输出至 {TESTSET_OUTPUT_PATH}")


if __name__ == "__main__":
    main()
