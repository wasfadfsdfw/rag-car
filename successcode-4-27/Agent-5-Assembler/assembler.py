"""
Agent-5-Assembler/assembler.py

接收 Agent-4 返回的检索结果，按 doc_type 和查询场景选择组装策略，生成最终输出。
只读 MongoDB，不写入任何数据，不调用 Embedding/Zilliz。
"""

import re
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Optional

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

# --------------------------------------------------------------------------- #
# DTC 码提取
# --------------------------------------------------------------------------- #

_DTC_RE = re.compile(r'\b[A-Z]\d{3,4}\b|\b\d{2}-\d{2}\b')

_CONCLUSION_KEYWORDS = ("更换", "维修", "正常", "无法复现", "偶发性故障", "修复", "检查完毕")


def _extract_dtc_codes(query: str) -> list[str]:
    return _DTC_RE.findall(query)


# --------------------------------------------------------------------------- #
# LRU 缓存（按 parent_id 缓存全部 child 列表）
# --------------------------------------------------------------------------- #

class _LRUCache:
    def __init__(self, maxsize: int = 32):
        self._cache: OrderedDict = OrderedDict()
        self._maxsize = maxsize

    def get(self, key):
        if key not in self._cache:
            return None
        self._cache.move_to_end(key)
        return self._cache[key]

    def set(self, key, value):
        self._cache[key] = value
        self._cache.move_to_end(key)
        if len(self._cache) > self._maxsize:
            self._cache.popitem(last=False)


# --------------------------------------------------------------------------- #
# MongoDB 查询：获取 parent 下全部 child，按 step_num 升序
# --------------------------------------------------------------------------- #

def _fetch_all_children(parent_id: str, db, cache: _LRUCache,
                        logger) -> list[dict]:
    cached = cache.get(parent_id)
    if cached is not None:
        return cached
    try:
        children = list(
            db["child_documents"]
            .find({"parent_id": parent_id}, {"bbox": 0, "metadata.page_width": 0})
            .sort("step_num", 1)
        )
        cache.set(parent_id, children)
        return children
    except Exception as e:
        logger.warning(f"MongoDB 查询 parent {parent_id} 全部步骤失败: {e}")
        return []


# --------------------------------------------------------------------------- #
# 组装策略：procedural
# --------------------------------------------------------------------------- #

def _build_step(child: dict, is_hit: bool) -> dict:
    step = {
        "step_num": child.get("step_num", 0),
        "content": child.get("content", ""),
        "is_hit": is_hit,
        "warnings": child.get("warnings", []),
        "images": child.get("images", []),
        "tables": child.get("tables", []),
        "has_branch": bool(child.get("branch_yes") or child.get("branch_no")),
    }
    if step["has_branch"]:
        step["branch"] = {
            "question": child.get("content", ""),
            "yes": child.get("branch_yes", ""),
            "no": child.get("branch_no", ""),
        }
    return step


def _assemble_procedural(procedural_results: list[dict], parent_info: dict,
                          db, cache: _LRUCache, logger) -> list[dict]:
    hit_ids = {str(r.get("_id", r.get("child_id", ""))) for r in procedural_results}

    # 按 parent_id 分组（保持命中顺序）
    parent_order = list(dict.fromkeys(
        str(r.get("parent_id", "")) for r in procedural_results
    ))

    sections = []
    for parent_id in parent_order:
        if not parent_id:
            continue
        all_children = _fetch_all_children(parent_id, db, cache, logger)
        if not all_children:
            # 降级：只用命中的
            all_children = [r for r in procedural_results
                            if str(r.get("parent_id", "")) == parent_id]

        pinfo = parent_info.get(parent_id, {})
        steps = [_build_step(c, str(c.get("_id", "")) in hit_ids)
                 for c in all_children]

        sections.append({
            "section_type": "procedural",
            "parent_id": parent_id,
            "title": pinfo.get("title", ""),
            "overview_images": pinfo.get("overview_images", []),
            "steps": steps,
        })
    return sections


# --------------------------------------------------------------------------- #
# 组装策略：DTC 多码摘要
# --------------------------------------------------------------------------- #

def _find_conclusion(children: list[dict]) -> str:
    for child in reversed(children):
        content = child.get("content", "")
        if any(kw in content for kw in _CONCLUSION_KEYWORDS):
            return content
    return children[-1].get("content", "") if children else ""


def _assemble_dtc_summary(procedural_results: list[dict], parent_info: dict,
                           dtc_codes: list[str], db, cache: _LRUCache,
                           logger) -> list[dict]:
    parent_order = list(dict.fromkeys(
        str(r.get("parent_id", "")) for r in procedural_results
    ))

    dtc_entries = []
    for parent_id in parent_order:
        if not parent_id:
            continue
        all_children = _fetch_all_children(parent_id, db, cache, logger)
        if not all_children:
            all_children = [r for r in procedural_results
                            if str(r.get("parent_id", "")) == parent_id]

        pinfo = parent_info.get(parent_id, {})
        title = pinfo.get("title", "")

        # 从 title 中匹配对应 DTC 码
        matched_code = ""
        for code in dtc_codes:
            if code in title:
                matched_code = code
                break
        if not matched_code and dtc_codes:
            matched_code = dtc_codes[0]

        first_step = all_children[0].get("content", "") if all_children else ""
        conclusion = _find_conclusion(all_children)
        child_ids = [str(c.get("_id", "")) for c in all_children]

        dtc_entries.append({
            "code": matched_code,
            "title": title or f"DTC {matched_code}",
            "first_step": first_step,
            "conclusion": conclusion,
            "total_steps": len(all_children),
            "child_ids": child_ids,
        })

    return [{"section_type": "dtc_summary", "dtc_codes": dtc_entries}]


# --------------------------------------------------------------------------- #
# 组装策略：reference
# --------------------------------------------------------------------------- #

def _assemble_reference(reference_results: list[dict],
                         parent_info: dict) -> list[dict]:
    parent_order = list(dict.fromkeys(
        str(r.get("parent_id", "")) for r in reference_results
    ))

    sections = []
    for parent_id in parent_order:
        rows_for_parent = [r for r in reference_results
                           if str(r.get("parent_id", "")) == parent_id]
        pinfo = parent_info.get(parent_id, {})
        rows = []
        for r in rows_for_parent:
            rows.append({
                "content": r.get("content", ""),
                "raw_row": r.get("raw_row", {}),
                "images": r.get("images", []),
                "is_unused": bool(r.get("is_unused", False)),
            })
        sections.append({
            "section_type": "reference",
            "parent_id": parent_id,
            "title": pinfo.get("title", ""),
            "rows": rows,
        })
    return sections


# --------------------------------------------------------------------------- #
# source 构建
# --------------------------------------------------------------------------- #

def _build_source(sections: list[dict], parent_info: dict):
    sources = []
    for sec in sections:
        pid = sec.get("parent_id", "")
        pinfo = parent_info.get(pid, {})
        meta = pinfo.get("metadata", {}) if isinstance(pinfo.get("metadata"), dict) else {}
        sources.append({
            "title": pinfo.get("title", ""),
            "system_category": meta.get("system_category", ""),
            "component": meta.get("component", ""),
            "doc_type_folder": meta.get("doc_type_folder", ""),
        })
    if len(sources) == 1:
        return sources[0]
    return sources


# --------------------------------------------------------------------------- #
# 核心组装函数
# --------------------------------------------------------------------------- #

def assemble(
    query: str,
    retrieval_result: dict,
    db=None,
    logger=None,
    _cache: Optional[_LRUCache] = None,
) -> dict:
    """
    组装入口。
    retrieval_result 为 Agent-4 retrieve() 的返回值。
    返回 {query, answer_type, sections, search_note, source}
    """
    if logger is None:
        import logging
        logger = logging.getLogger("assembler")

    cache = _cache or _LRUCache(maxsize=32)

    results = retrieval_result.get("results", [])
    parent_info = retrieval_result.get("parent_info", {})
    search_note = retrieval_result.get("search_note", "")

    if not results:
        return {
            "query": query,
            "answer_type": "empty",
            "sections": [],
            "search_note": search_note or "未找到相关内容，建议检查关键词或确认车型",
            "source": [],
        }

    # 按 doc_type 分流
    procedural_results = [r for r in results if r.get("doc_type") == "procedural"]
    reference_results = [r for r in results if r.get("doc_type") == "reference"]

    if procedural_results and reference_results:
        answer_type = "mixed"
    elif procedural_results:
        answer_type = "procedural"
    else:
        answer_type = "reference"

    sections = []

    # procedural 部分：判断 DTC 多码
    if procedural_results:
        dtc_codes = _extract_dtc_codes(query)
        if len(dtc_codes) >= 2:
            sections += _assemble_dtc_summary(
                procedural_results, parent_info, dtc_codes, db, cache, logger)
        else:
            sections += _assemble_procedural(
                procedural_results, parent_info, db, cache, logger)

    # reference 部分
    if reference_results:
        sections += _assemble_reference(reference_results, parent_info)

    source = _build_source(
        [s for s in sections if s.get("section_type") != "dtc_summary"],
        parent_info,
    ) if sections else []

    return {
        "query": query,
        "answer_type": answer_type,
        "sections": sections,
        "search_note": search_note,
        "source": source,
    }


# --------------------------------------------------------------------------- #
# 流式组装生成器（SSE）
# --------------------------------------------------------------------------- #

def assemble_stream(
    query: str,
    retrieval_result: dict,
    db=None,
    logger=None,
):
    """
    流式版本，yield JSON 字符串（SSE data 行）。
    事件顺序：
      1. {"event": "meta",    ...}   — answer_type / search_note / source
      2. {"event": "section", ...}   — 每个 section（逐个推送）
      3. {"event": "done"}           — 结束标志
    """
    import json as _json
    if logger is None:
        import logging
        logger = logging.getLogger("assembler")

    cache = _LRUCache(maxsize=32)

    results = retrieval_result.get("results", [])
    parent_info = retrieval_result.get("parent_info", {})
    search_note = retrieval_result.get("search_note", "")

    if not results:
        yield _json.dumps({
            "event": "meta",
            "query": query,
            "answer_type": "empty",
            "search_note": search_note or "未找到相关内容，建议检查关键词或确认车型",
            "source": [],
        }, ensure_ascii=False)
        yield _json.dumps({"event": "done"}, ensure_ascii=False)
        return

    procedural_results = [r for r in results if r.get("doc_type") == "procedural"]
    reference_results = [r for r in results if r.get("doc_type") == "reference"]

    if procedural_results and reference_results:
        answer_type = "mixed"
    elif procedural_results:
        answer_type = "procedural"
    else:
        answer_type = "reference"

    # 先推送 meta（不含 sections，source 在 done 前补全）
    yield _json.dumps({
        "event": "meta",
        "query": query,
        "answer_type": answer_type,
        "search_note": search_note,
    }, ensure_ascii=False)

    all_sections = []

    # procedural
    if procedural_results:
        dtc_codes = _extract_dtc_codes(query)
        if len(dtc_codes) >= 2:
            for sec in _assemble_dtc_summary(
                    procedural_results, parent_info, dtc_codes, db, cache, logger):
                all_sections.append(sec)
                yield _json.dumps({"event": "section", "section": sec},
                                  ensure_ascii=False)
        else:
            for sec in _assemble_procedural(
                    procedural_results, parent_info, db, cache, logger):
                all_sections.append(sec)
                yield _json.dumps({"event": "section", "section": sec},
                                  ensure_ascii=False)

    # reference
    for sec in _assemble_reference(reference_results, parent_info):
        all_sections.append(sec)
        yield _json.dumps({"event": "section", "section": sec},
                          ensure_ascii=False)

    source = _build_source(
        [s for s in all_sections if s.get("section_type") != "dtc_summary"],
        parent_info,
    ) if all_sections else []

    yield _json.dumps({"event": "done", "source": source}, ensure_ascii=False)
