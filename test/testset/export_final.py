import csv
import json
from collections import Counter
from testset.config import TESTSET_OUTPUT_PATH

OUTPUT_JSON = "data/testset_final.json"


def main():
    with open(TESTSET_OUTPUT_PATH, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    valid = [
        r for r in rows
        if r.get("question", "").strip() and r.get("answer", "").strip()
    ]

    final = [
        {
            "question": r["question"].strip(),
            "answer": r["answer"].strip(),
            # contexts stored as str in CSV (RAGAS serializes list to str); wrap as single-element list
            "contexts": [r["contexts"]] if r.get("contexts", "").strip() else [],
            "ground_truth": r.get("ground_truth", "").strip() or r["answer"].strip(),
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

    cats = Counter(r["metadata"]["system_category"] for r in final)
    for cat, n in cats.most_common():
        print(f"  {cat}: {n} 条")


if __name__ == "__main__":
    main()
