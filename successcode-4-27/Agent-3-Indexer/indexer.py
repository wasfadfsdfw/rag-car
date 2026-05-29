"""
Agent-3-Indexer/indexer.py

从 MongoDB child_documents 读取，文字增强后向量化，批量写入 Zilliz。
支持断点续跑（只处理 index_status != "done" 的记录）。
新项目入库后需全量重算 BM25 并覆盖写入所有项目的稀疏向量。

用法：
  python indexer.py --project accord_2016_fhev
  python indexer.py --project accord_2016_fhev --resume
  python indexer.py --refit-bm25          # 全量重算 BM25，重置所有 index_status
"""

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Optional

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from common import (  # noqa: E402
    make_logger, connect_mongo, connect_zilliz,
    load_project_config, all_project_ids,
)
from shared.api_config import (  # noqa: E402
    SILICONFLOW_API_URL, SILICONFLOW_API_KEY,
    EMBEDDING_MODEL, EMBEDDING_DIM, EMBEDDING_BATCH_SIZE,
    ZILLIZ_COLLECTION,
)
from shared.term_map import expand_terms  # noqa: E402


# --------------------------------------------------------------------------- #
# BM25 版本管理
# --------------------------------------------------------------------------- #

_BM25_DIR = _ROOT / "Agent-3-Indexer"
_BM25_LATEST_FILE = _BM25_DIR / "bm25_model_latest.txt"


def _next_bm25_version() -> int:
    if _BM25_LATEST_FILE.exists():
        try:
            return int(_BM25_LATEST_FILE.read_text().strip()) + 1
        except ValueError:
            pass
    return 1


def _bm25_model_path(version: int) -> Path:
    return _BM25_DIR / f"bm25_model_v{version}.json"


def _save_bm25_version(version: int):
    _BM25_LATEST_FILE.write_text(str(version))


def _load_latest_bm25():
    """加载最新版本的 BM25 模型，返回 (bm25_model, version)。"""
    from bm25s import BM25
    if not _BM25_LATEST_FILE.exists():
        return None, 0
    version = int(_BM25_LATEST_FILE.read_text().strip())
    path = _bm25_model_path(version)
    if not path.exists():
        return None, 0
    bm25 = BM25.load(str(path))
    return bm25, version


def _jieba_tokenize(texts: list[str]) -> list[list[str]]:
    import jieba
    return [list(jieba.cut(t, cut_all=False)) for t in texts]


def fit_bm25(db, logger) -> tuple:
    """
    用全量 child_documents 的 enhanced_context + content fit BM25。
    jieba 分词后传入 bm25s，保证维修手册专业词组不被切成单字。
    返回 (bm25_model, version)。
    """
    from bm25s import BM25

    logger.info("开始全量 fit BM25，读取所有 child_documents...")
    cursor = db["child_documents"].find({}, {"enhanced_context": 1, "content": 1, "_id": 0})
    corpus = []
    for doc in cursor:
        text = doc.get("enhanced_context") or doc.get("content") or ""
        corpus.append(text)

    logger.info(f"语料总量: {len(corpus)} 条，开始 jieba 分词...")
    tokenized = _jieba_tokenize(corpus)
    bm25 = BM25()
    bm25.index(tokenized)

    version = _next_bm25_version()
    path = _bm25_model_path(version)
    bm25.save(str(path))
    _save_bm25_version(version)
    logger.info(f"BM25 fit 完成，版本 v{version}，保存至 {path}")
    return bm25, version


def _bm25_sparse_vector(bm25, text: str) -> dict:
    """
    生成单条文本的 BM25 稀疏向量，返回 {term_id: score} 字典。
    Zilliz sparse_vector 接受此格式。
    """
    import numpy as np

    tokenized = _jieba_tokenize([text])
    scores = bm25.get_scores(tokenized[0])
    indices = np.nonzero(scores)[0]
    return {int(i): float(scores[i]) for i in indices}


# --------------------------------------------------------------------------- #
# Zilliz collection 初始化
# --------------------------------------------------------------------------- #

def _ensure_collection(zilliz_client, collection_name: str, logger):
    from pymilvus import DataType, MilvusClient

    if zilliz_client.has_collection(collection_name):
        return

    logger.info(f"创建 Zilliz collection: {collection_name}")
    schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("child_id", DataType.VARCHAR, max_length=128, is_primary=True)
    schema.add_field("parent_id", DataType.VARCHAR, max_length=128)
    schema.add_field("project", DataType.VARCHAR, max_length=64)
    schema.add_field("doc_type", DataType.VARCHAR, max_length=32)
    schema.add_field("pdf_type", DataType.VARCHAR, max_length=32)
    schema.add_field("system_category", DataType.VARCHAR, max_length=128)
    schema.add_field("component", DataType.VARCHAR, max_length=128)
    schema.add_field("doc_type_folder", DataType.VARCHAR, max_length=128)
    schema.add_field("step_num", DataType.INT64)
    schema.add_field("is_unused", DataType.BOOL)
    schema.add_field("dense_vector", DataType.FLOAT_VECTOR, dim=EMBEDDING_DIM)

    index_params = MilvusClient.prepare_index_params()
    index_params.add_index("dense_vector", metric_type="COSINE",
                            index_type="AUTOINDEX", params={})

    zilliz_client.create_collection(
        collection_name=collection_name,
        schema=schema,
        index_params=index_params,
    )
    logger.info("collection 创建完成")


# --------------------------------------------------------------------------- #
# 文字增强
# --------------------------------------------------------------------------- #

_MAX_CHARS = 8000


def _build_embed_text(child: dict) -> str:
    parts = [child.get("enhanced_context") or child.get("content") or ""]

    warnings = child.get("warnings", [])
    if warnings:
        parts.append("注意：" + " ".join(warnings))

    ocr_texts = child.get("image_ocr_texts", [])
    if ocr_texts:
        seen = set()
        deduped = []
        for t in ocr_texts:
            if t and t not in seen:
                seen.add(t)
                deduped.append(t)
        if deduped:
            parts.append("图示：" + " ".join(deduped))

    text = " ".join(p for p in parts if p)
    text = expand_terms(text)

    if len(text) > _MAX_CHARS:
        text = text[:_MAX_CHARS]

    return text


# --------------------------------------------------------------------------- #
# Embedding API
# --------------------------------------------------------------------------- #

def _call_embedding_api(texts: list[str], logger) -> Optional[list[list[float]]]:
    import requests

    url = f"{SILICONFLOW_API_URL}/embeddings"
    headers = {
        "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {"model": EMBEDDING_MODEL, "input": texts, "encoding_format": "float"}

    for attempt in range(1, 6):
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=60)
            if resp.status_code == 429:
                logger.warning(f"Embedding API 429，等待 60s (attempt {attempt})")
                time.sleep(60)
                continue
            resp.raise_for_status()
            data = resp.json()
            vectors = [item["embedding"] for item in data["data"]]
            return vectors
        except Exception as e:
            logger.warning(f"Embedding API 失败 (attempt {attempt}): {e}")
            if attempt < 5:
                time.sleep(3)
    return None


# --------------------------------------------------------------------------- #
# Zilliz 写入
# --------------------------------------------------------------------------- #

def _zilliz_upsert(zilliz_client, collection_name: str,
                   records: list[dict], logger):
    child_ids = [r["child_id"] for r in records]
    for attempt in range(1, 4):
        try:
            # 幂等：先删旧数据
            zilliz_client.delete(
                collection_name=collection_name,
                filter=f"child_id in {json.dumps(child_ids)}",
            )
            zilliz_client.insert(collection_name=collection_name, data=records)
            return True
        except Exception as e:
            logger.warning(f"Zilliz 写入失败 (attempt {attempt}): {e}")
            if attempt < 3:
                time.sleep(5)
    return False


# --------------------------------------------------------------------------- #
# 单批处理
# --------------------------------------------------------------------------- #

def _process_batch(batch: list[dict], bm25, zilliz_client, collection_name: str,
                   db, logger) -> tuple[int, int]:
    """返回 (done_count, failed_count)"""
    texts = [_build_embed_text(c) for c in batch]
    dense_vectors = _call_embedding_api(texts, logger)
    if dense_vectors is None:
        logger.error(f"Embedding 失败，跳过本批 {len(batch)} 条")
        return 0, len(batch)

    records = []
    for child, text, dense_vec in zip(batch, texts, dense_vectors):
        meta = child.get("metadata", {})
        step_num = child.get("row_num") if child.get("doc_type") == "reference" \
            else child.get("step_num", 0)

        sparse_vec = _bm25_sparse_vector(bm25, text) if bm25 else {}

        records.append({
            "child_id": child["_id"],
            "parent_id": child.get("parent_id", ""),
            "project": child.get("project", ""),
            "doc_type": child.get("doc_type", ""),
            "pdf_type": meta.get("pdf_type", ""),
            "system_category": meta.get("system_category", ""),
            "component": meta.get("component", ""),
            "doc_type_folder": meta.get("doc_type_folder", ""),
            "step_num": int(step_num or 0),
            "is_unused": bool(child.get("is_unused", False)),
            "dense_vector": dense_vec,
        })

    ok = _zilliz_upsert(zilliz_client, collection_name, records, logger)
    if not ok:
        logger.error(f"Zilliz 写入最终失败，跳过本批 {len(batch)} 条")
        return 0, len(batch)

    child_ids = [c["_id"] for c in batch]
    db["child_documents"].update_many(
        {"_id": {"$in": child_ids}},
        {"$set": {"index_status": "done"}},
    )
    time.sleep(0.5)
    return len(batch), 0


# --------------------------------------------------------------------------- #
# 项目级入口
# --------------------------------------------------------------------------- #

def run_index(project_id: str, resume: bool = False) -> dict:
    logger = make_logger(project_id)
    db = connect_mongo()
    zilliz_client, collection_name = connect_zilliz()
    _ensure_collection(zilliz_client, collection_name, logger)

    query = {"project": project_id, "index_status": {"$ne": "done"}}

    total_pending = db["child_documents"].count_documents(query)
    logger.info(f"待向量化: {total_pending} 条")

    bm25, bm25_version = _load_latest_bm25()
    if bm25 is None:
        logger.error("未找到 BM25 模型，无法生成稀疏向量，请先运行 --refit-bm25")
        return {"status": "failed", "done": 0, "failed": 0, "bm25_version": 0}

    # 用 _id 游标分页，避免 skip 在动态结果集上漂移跳记录
    PAGE_SIZE = 500
    last_id = None
    batch: list[dict] = []
    done = failed = 0

    while True:
        q = {**query}
        if last_id is not None:
            q["_id"] = {"$gt": last_id}
        page = list(db["child_documents"].find(q).sort("_id", 1).limit(PAGE_SIZE))
        if not page:
            break
        last_id = page[-1]["_id"]

        for child in page:
            batch.append(child)
            if len(batch) >= EMBEDDING_BATCH_SIZE:
                d, f = _process_batch(batch, bm25, zilliz_client,
                                      collection_name, db, logger)
                done += d
                failed += f
                batch = []
                logger.info(f"进度: done={done} failed={failed} / {total_pending}")

    if batch:
        d, f = _process_batch(batch, bm25, zilliz_client,
                              collection_name, db, logger)
        done += d
        failed += f

    # 验证
    zilliz_count = zilliz_client.query(
        collection_name=collection_name,
        filter=f'project == "{project_id}"',
        output_fields=["count(*)"],
    )
    mongo_done = db["child_documents"].count_documents(
        {"project": project_id, "index_status": "done"}
    )
    z_count = zilliz_count[0].get("count(*)", 0) if zilliz_count else 0
    if mongo_done > 0 and z_count < mongo_done * 0.95:
        logger.warning(
            f"验证不通过: Zilliz={z_count} < MongoDB done={mongo_done} × 95%"
        )
    else:
        logger.info(f"验证通过: Zilliz={z_count} MongoDB done={mongo_done}")

    logger.info(f"向量化完成: done={done} failed={failed}")
    result = {"status": "done", "done": done, "failed": failed,
              "bm25_version": bm25_version}
    print(result)
    return result


def run_refit_bm25(logger=None) -> int:
    """
    全量重算 BM25：
    1. 用所有项目全量文档 fit BM25，写新版本
    2. 将所有项目 index_status 重置为 pending
    3. 返回新版本号（调用方负责触发全量重新向量化）
    """
    if logger is None:
        import logging
        logger = logging.getLogger("refit_bm25")
        logger.setLevel(logging.INFO)
        logger.addHandler(logging.StreamHandler())

    db = connect_mongo()
    _, version = fit_bm25(db, logger)

    logger.info("重置所有项目 index_status → pending")
    db["child_documents"].update_many({}, {"$set": {"index_status": "pending"}})
    logger.info(f"全量重算完成，BM25 版本 v{version}，请重新运行 run_agent3 --all")
    return version


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description="Agent-3-Indexer")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--project", help="指定单个项目 ID")
    group.add_argument("--refit-bm25", action="store_true",
                       help="全量重算 BM25 并重置所有 index_status")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    if args.refit_bm25:
        run_refit_bm25()
        return

    load_project_config(args.project)
    run_index(args.project, resume=args.resume)


if __name__ == "__main__":
    main()
