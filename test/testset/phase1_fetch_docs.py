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

    categories = {}
    for d in docs:
        cat = d["metadata"]["system_category"]
        categories[cat] = categories.get(cat, 0) + 1
    for cat, count in sorted(categories.items()):
        print(f"  {cat}: {count} 个")

    if docs:
        first = docs[0]
        print(f"\n--- 样本 (source={first['metadata']['source']}) ---")
        print(first["content"][:500])
        print("...")


if __name__ == "__main__":
    main()
