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
