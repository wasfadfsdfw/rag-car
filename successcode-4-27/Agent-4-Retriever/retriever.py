"""
Agent-4-Retriever/retriever.py

混合检索：向量检索 + BM25 稀疏向量检索 → RRF 融合 → 回查 MongoDB → Reranker 精排。
BM25 模型在进程启动时加载一次，不在查询时重复读磁盘。

用法（直接调用）：
  result = retrieve(query="前驱动轴拆卸", filters={"project": "accord_2016_fhev"})
"""

import sys
import time
from pathlib import Path
from typing import Optional

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from shared.api_config import (  # noqa: E402
    SILICONFLOW_API_URL, SILICONFLOW_API_KEY,
    EMBEDDING_MODEL, ZILLIZ_COLLECTION,
    RERANKER_MODEL, RERANKER_TIMEOUT,
)
from shared.term_map import expand_terms  # noqa: E402

# --------------------------------------------------------------------------- #
# BM25 启动加载
# --------------------------------------------------------------------------- #

_BM25_DIR = _ROOT / "Agent-3-Indexer"
_BM25_LATEST_FILE = _BM25_DIR / "bm25_model_latest.txt"

_bm25_model = None
_bm25_version: int = 0


def _load_bm25_on_startup():
    global _bm25_model, _bm25_version
    if not _BM25_LATEST_FILE.exists():
        raise RuntimeError(
            f"BM25 版本文件不存在: {_BM25_LATEST_FILE}，请先运行 Agent-3-Indexer --refit-bm25"
        )
    version = int(_BM25_LATEST_FILE.read_text().strip())
    model_path = _BM25_DIR / f"bm25_model_v{version}.json"
    if not model_path.exists():
        raise RuntimeError(f"BM25 模型文件不存在: {model_path}")
    from bm25s import BM25
    _bm25_model = BM25.load(str(model_path))
    _bm25_version = version


_load_bm25_on_startup()


# --------------------------------------------------------------------------- #
# Jieba 分词（与 Agent-3 共用同一逻辑）
# --------------------------------------------------------------------------- #

def _jieba_tokenize(texts: list[str]) -> list[list[str]]:
    import jieba
    return [list(jieba.cut(t, cut_all=False)) for t in texts]


def _bm25_sparse_vector(text: str) -> dict:
    import numpy as np
    tokenized = _jieba_tokenize([text])
    scores = _bm25_model.get_scores(tokenized[0])
    indices = np.nonzero(scores)[0]
    return {int(i): float(scores[i]) for i in indices}


# --------------------------------------------------------------------------- #
# query 预处理
# --------------------------------------------------------------------------- #

import re

_DTC_PATTERN = re.compile(r'\b[A-Z]\d{4}\b|\b\d{2}-\d{2}\b')
_PROCEDURAL_WORDS = {"拆卸", "安装", "更换", "拆下", "装上", "拆装"}
_REFERENCE_WORDS = {"端子", "插接器", "针脚", "线束", "接头"}


def _detect_doc_type(query: str) -> Optional[str]:
    if _DTC_PATTERN.search(query) or any(w in query for w in _PROCEDURAL_WORDS):
        return "procedural"
    if any(w in query for w in _REFERENCE_WORDS):
        return "reference"
    return None


def _detect_system_category(query: str) -> Optional[str]:
    try:
        from shared.category_map import CATEGORY_KEYWORDS
    except ImportError:
        return None
    for kw, category in CATEGORY_KEYWORDS.items():
        if kw in query:
            return category
    return None


def _preprocess_query(query: str, filters: dict) -> tuple[str, str, dict]:
    """返回 (expanded_query, original_query, merged_filters)"""
    expanded = expand_terms(query)
    merged = dict(filters)

    if "doc_type" not in merged:
        detected_doc_type = _detect_doc_type(query)
        if detected_doc_type:
            merged["doc_type"] = detected_doc_type

    if "system_category" not in merged:
        detected_cat = _detect_system_category(query)
        if detected_cat:
            merged["system_category"] = detected_cat

    return expanded, query, merged


# --------------------------------------------------------------------------- #
# Embedding API
# --------------------------------------------------------------------------- #

def _call_embedding(text: str, logger) -> Optional[list[float]]:
    import requests
    url = f"{SILICONFLOW_API_URL}/embeddings"
    headers = {
        "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {"model": EMBEDDING_MODEL, "input": [text], "encoding_format": "float"}
    for attempt in range(1, 4):
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=30)
            resp.raise_for_status()
            return resp.json()["data"][0]["embedding"]
        except Exception as e:
            logger.warning(f"Embedding API 失败 (attempt {attempt}): {e}")
            if attempt < 3:
                time.sleep(2)
    return None


# --------------------------------------------------------------------------- #
# 双路检索
# --------------------------------------------------------------------------- #

def _build_zilliz_filter(filters: dict) -> str:
    parts = []
    for key in ("project", "doc_type", "system_category"):
        if filters.get(key):
            parts.append(f'{key} == "{filters[key]}"')
    return " && ".join(parts) if parts else ""


def _vector_search(zilliz_client, collection_name: str,
                   dense_vec: list[float], zilliz_filter: str,
                   top_k: int, logger) -> list[dict]:
    params = {
        "collection_name": collection_name,
        "data": [dense_vec],
        "anns_field": "dense_vector",
        "limit": top_k,
        "output_fields": ["child_id"],
        "search_params": {"metric_type": "COSINE", "params": {"ef": 64}},
    }
    if zilliz_filter:
        params["filter"] = zilliz_filter
    try:
        results = zilliz_client.search(**params)
        return [{"child_id": hit["entity"]["child_id"], "score": hit["distance"]}
                for hit in results[0]]
    except Exception as e:
        logger.warning(f"向量检索失败: {e}")
        return []


def _bm25_search(zilliz_client, collection_name: str,
                 sparse_vec: dict, zilliz_filter: str,
                 top_k: int, logger) -> list[dict]:
    # sparse_vector 字段暂未建立，跳过稀疏检索
    return []


# --------------------------------------------------------------------------- #
# RRF 融合
# --------------------------------------------------------------------------- #

def _rrf_merge(dense_hits: list[dict], sparse_hits: list[dict],
               k: int = 60) -> list[dict]:
    scores: dict[str, float] = {}
    for rank, hit in enumerate(dense_hits, start=1):
        cid = hit["child_id"]
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
    for rank, hit in enumerate(sparse_hits, start=1):
        cid = hit["child_id"]
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
    return [{"child_id": cid, "rrf_score": s}
            for cid, s in sorted(scores.items(), key=lambda x: -x[1])]


# --------------------------------------------------------------------------- #
# 回查 MongoDB
# --------------------------------------------------------------------------- #

_MONGO_EXCLUDE = {"bbox": 0, "metadata.page_width": 0}


def _fetch_children(db, child_ids: list[str]) -> dict[str, dict]:
    docs = db["child_documents"].find(
        {"_id": {"$in": child_ids}},
        {**_MONGO_EXCLUDE},
    )
    return {str(d["_id"]): d for d in docs}


# --------------------------------------------------------------------------- #
# Reranker
# --------------------------------------------------------------------------- #

_MAX_RERANK_TOKENS = 512


def _truncate(text: str, max_chars: int = _MAX_RERANK_TOKENS * 3) -> tuple[str, bool]:
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, False


def _rerank(query: str, candidates: list[dict], logger) -> tuple[list[dict], list[str]]:
    """返回 (reranked_list, warnings)"""
    import requests
    warnings = []
    passages = []
    for c in candidates:
        text = c.get("enhanced_context") or c.get("content") or ""
        truncated, was_truncated = _truncate(text)
        if was_truncated:
            warnings.append(f"child {c.get('_id')} enhanced_context 超过 512 token，已截断")
        passages.append(truncated)

    url = f"{SILICONFLOW_API_URL}/rerank"
    headers = {
        "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": RERANKER_MODEL,
        "query": query,
        "documents": passages,
        "top_n": len(passages),
        "return_documents": False,
    }
    try:
        resp = requests.post(url, json=payload, headers=headers,
                             timeout=RERANKER_TIMEOUT)
        resp.raise_for_status()
        results = resp.json()["results"]
        indexed = sorted(results, key=lambda x: -x["relevance_score"])
        reranked = []
        for item in indexed:
            doc = dict(candidates[item["index"]])
            doc["score"] = item["relevance_score"]
            reranked.append(doc)
        return reranked, warnings
    except Exception as e:
        logger.warning(f"Reranker 失败，降级 RRF 排序: {e}")
        for doc in candidates:
            doc["score"] = doc.get("rrf_score", 0.0)
        return candidates, warnings + ["精排不可用，使用 RRF 排序"]


# --------------------------------------------------------------------------- #
# 获取 parent 信息
# --------------------------------------------------------------------------- #

def _fetch_parents(db, parent_ids: list[str]) -> dict[str, dict]:
    docs = db["parent_documents"].find(
        {"_id": {"$in": parent_ids}},
        {"title": 1, "overview_images": 1, "child_count": 1, "metadata": 1},
    )
    return {str(d["_id"]): {
        "title": d.get("title", ""),
        "overview_images": d.get("overview_images", []),
        "child_count": d.get("child_count", 0),
        "metadata": d.get("metadata", {}),
    } for d in docs}


# --------------------------------------------------------------------------- #
# 核心检索函数
# --------------------------------------------------------------------------- #

def retrieve(
    query: str,
    filters: Optional[dict] = None,
    top_k: int = 5,
    db=None,
    zilliz_client=None,
    collection_name: str = ZILLIZ_COLLECTION,
    logger=None,
    _relaxed: int = 0,
) -> dict:
    """
    混合检索入口。
    返回 {"results": [...], "parent_info": {...}, "total_found": int, "search_note": str}
    """
    if filters is None:
        filters = {}
    if logger is None:
        import logging
        logger = logging.getLogger("retriever")

    expanded_query, original_query, merged_filters = _preprocess_query(query, filters)

    # Step 2: Embedding
    dense_vec = _call_embedding(expanded_query, logger)
    if dense_vec is None:
        return {
            "results": [], "parent_info": {}, "total_found": 0,
            "search_note": "检索服务暂时不可用（Embedding API 超时）",
        }

    sparse_vec = _bm25_sparse_vector(original_query)
    zilliz_filter = _build_zilliz_filter(merged_filters)

    # Step 2: 双路检索
    try:
        dense_hits = _vector_search(zilliz_client, collection_name,
                                    dense_vec, zilliz_filter, 20, logger)
        sparse_hits = _bm25_search(zilliz_client, collection_name,
                                   sparse_vec, zilliz_filter, 10, logger)
    except Exception as e:
        logger.error(f"Zilliz 不可用: {e}")
        return {
            "results": [], "parent_info": {}, "total_found": 0,
            "search_note": "检索服务暂时不可用（Zilliz 连接失败）",
        }

    # Step 3: RRF 融合
    merged = _rrf_merge(dense_hits, sparse_hits)

    # 空结果放宽策略（最多两级，用 _relaxed 防递归）
    if not merged:
        if _relaxed == 0 and merged_filters.get("doc_type"):
            relaxed_filters = {k: v for k, v in merged_filters.items() if k != "doc_type"}
            result = retrieve(query, relaxed_filters, top_k, db, zilliz_client,
                              collection_name, logger, _relaxed=1)
            result["search_note"] = "已扩展搜索范围至所有文档类型"
            return result
        if _relaxed <= 1 and merged_filters.get("system_category"):
            relaxed_filters = {k: v for k, v in merged_filters.items()
                               if k not in ("doc_type", "system_category")}
            result = retrieve(query, relaxed_filters, top_k, db, zilliz_client,
                              collection_name, logger, _relaxed=2)
            result["search_note"] = "已扩展搜索范围至所有系统"
            return result
        return {
            "results": [], "parent_info": {}, "total_found": 0,
            "search_note": "未找到相关内容，建议检查关键词或确认车型",
        }

    # Step 4: 回查 MongoDB，取 top_k * 2 候选
    candidates_meta = merged[: top_k * 2]
    child_ids = [c["child_id"] for c in candidates_meta]
    children_map = _fetch_children(db, child_ids)

    candidates = []
    for meta in candidates_meta:
        cid = meta["child_id"]
        doc = children_map.get(cid)
        if doc:
            doc = dict(doc)
            doc["rrf_score"] = meta["rrf_score"]
            candidates.append(doc)

    if not candidates:
        return {
            "results": [], "parent_info": {}, "total_found": 0,
            "search_note": "未找到相关内容，建议检查关键词或确认车型",
        }

    # Step 5: Reranker 精排
    reranked, rerank_warnings = _rerank(expanded_query, candidates, logger)
    final_results = reranked[:top_k]

    # Step 6: 获取 parent 信息
    parent_ids = list({str(r.get("parent_id", "")) for r in final_results if r.get("parent_id")})
    parent_info = _fetch_parents(db, parent_ids)

    search_note = "; ".join(rerank_warnings) if rerank_warnings else ""

    return {
        "results": final_results,
        "parent_info": parent_info,
        "total_found": len(merged),
        "search_note": search_note,
    }
