#!/usr/bin/env python3
"""
run_orchestrator.py — Orchestrator 总指挥入口

启动检索服务：
  python run_orchestrator.py --mode serve
  python run_orchestrator.py --mode serve --project accord_2016_fhev  # 限定单项目

入库流程（离线）：
  python run_orchestrator.py --mode ingest --project accord_2016_fhev
  python run_orchestrator.py --mode ingest --project accord_2016_fhev --resume

进度报告：
  python run_orchestrator.py --mode report --project accord_2016_fhev
"""

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

import requests

_ROOT = Path(__file__).parent
_A4_DIR = _ROOT / "Agent-4-Retriever"
_A5_DIR = _ROOT / "Agent-5-Assembler"


def _load_mod(name: str, path: Path):
    """用 importlib 明确加载模块，避免 sys.path 冲突。"""
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# 加载 shared 模块
_SHARED_DIR = _ROOT / "shared"
api_config = _load_mod("api_config", _SHARED_DIR / "api_config.py")

# 从 api_config 导入配置
SILICONFLOW_API_URL = api_config.SILICONFLOW_API_URL
SILICONFLOW_API_KEY = api_config.SILICONFLOW_API_KEY
INTENT_MODEL = api_config.INTENT_MODEL
INTENT_TIMEOUT = api_config.INTENT_TIMEOUT

# 加载 Agent-4/5 模块
a4_common = _load_mod("a4_common", _A4_DIR / "common.py")
a5_common = _load_mod("a5_common", _A5_DIR / "common.py")
retriever = _load_mod("retriever", _A4_DIR / "retriever.py")
assembler = _load_mod("assembler", _A5_DIR / "assembler.py")

# --------------------------------------------------------------------------- #
# 图片路径转换：把本地绝对路径转成前端可直接访问的 HTTP URL
# --------------------------------------------------------------------------- #

_BASE_URL = os.environ.get("BASE_URL", "http://localhost:6006")
_WORK_DIR = "/root/autodl-tmp/work"


def _convert_image_paths(sections: list[dict]) -> list[dict]:
    for sec in sections:
        for img in sec.get("overview_images", []):
            if "path" in img:
                img["url"] = img["path"].strip().replace(_WORK_DIR, _BASE_URL)
                del img["path"]
            elif "url" in img:
                img["url"] = img["url"].strip()
        for step in sec.get("steps", []):
            for img in step.get("images", []):
                if "path" in img:
                    img["url"] = img["path"].strip().replace(_WORK_DIR, _BASE_URL)
                    del img["path"]
                elif "url" in img:
                    img["url"] = img["url"].strip()
    return sections


# --------------------------------------------------------------------------- #
# 意图识别 + Query 改写（调用 Qwen2.5-7B）
# --------------------------------------------------------------------------- #

def _call_llm(messages: list[dict], model: str = INTENT_MODEL,
              timeout: int = INTENT_TIMEOUT) -> Optional[str]:
    """
    调用本地 LLM 服务（硅基流动格式兼容）。
    返回：模型输出的文本，失败时返回 None。
    """
    url = f"{SILICONFLOW_API_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": 256,
        "temperature": 0.1,
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()
    except Exception:
        return None


def _intent_check(query: str) -> bool:
    """
    意图识别：判断 query 是否与汽车维修相关。
    使用 Qwen2.5-7B 判断，比 BERT zero-shot 更准确。
    返回：True=相关，False=不相关。
    API 失败时默认放行。
    """
    headers = {
        "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": INTENT_MODEL,
        "messages": [
            {"role": "system", "content": "判断用户输入是否与汽车维修、故障诊断、零部件更换相关。只回答'相关'或'不相关'。"},
            {"role": "user", "content": query}
        ],
        "max_tokens": 10,
        "temperature": 0,
    }
    try:
        resp = requests.post(
            f"{SILICONFLOW_API_URL}/chat/completions",
            headers=headers, json=payload, timeout=3)
        content = resp.json()["choices"][0]["message"]["content"]
        return "相关" in content
    except Exception:
        return True  # 失败时放行


def _rewrite_query(query: str, history: list[dict]) -> str:
    """
    多轮对话 query 改写。
    history: 最近 3 轮对话 [{"role": "user/assistant", "content": "..."}]
    返回：改写后的独立 query，失败时返回原始 query。
    """
    if not history:
        return query

    system_prompt = (
        "你是一个对话改写助手。根据对话历史，将用户当前问题改写为完整、独立的查询语句。"
        "只输出改写后的查询，不要解释。如果当前问题已经完整，直接输出原问题。"
    )
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(history)
    messages.append({"role": "user", "content": query})

    result = _call_llm(messages, timeout=INTENT_TIMEOUT)
    if result is None:
        return query
    return result


def _rerank_titles(query: str, titles: list[str]) -> list[float]:
    """用 Reranker 对所有 title 打分，返回与 titles 同序的分数列表。"""
    if not titles or not any(t for t in titles):
        return [0.0] * len(titles)

    url = f"{SILICONFLOW_API_URL}/rerank"
    headers = {
        "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": api_config.RERANKER_MODEL,
        "query": query,
        "documents": titles,
        "return_documents": False,
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=5)
        resp.raise_for_status()
        data = resp.json()
        scores = [0.0] * len(titles)
        for item in data.get("results", []):
            scores[item["index"]] = float(item.get("relevance_score", 0))
        return scores
    except Exception:
        return [0.0] * len(titles)


def _select_best_section(sections: list[dict], query: str) -> dict:
    """
    第一优先级：title 语义匹配（Reranker 打分）
    title_rerank_score > 0.5 → 直接返回该 section 的完整步骤
    否则 → 用 is_hit 数量 + score 综合选，只返回命中的步骤
    """
    if not sections:
        return {}

    # 第一优先级：title 语义匹配
    titles = [s.get("title", "") for s in sections]
    title_scores = _rerank_titles(query, titles)
    best_title_idx = max(range(len(sections)), key=lambda i: title_scores[i])
    best_title_score = title_scores[best_title_idx]

    if best_title_score > 0.5:
        # title 命中：返回完整步骤
        best_section = dict(sections[best_title_idx])
        best_section["_hit_mode"] = "title"
        return best_section

    # title 没命中，用 is_hit 数量 + score 综合选
    best_section = max(
        sections,
        key=lambda s: (
            sum(1 for st in s.get("steps", []) if st.get("is_hit")) * 2
            + max((st.get("score", 0) for st in s.get("steps", []) if st.get("is_hit")), default=0)
        ),
        default=sections[0] if sections else {}
    )
    # title 没命中时，只返回命中的主步骤 + 子步骤
    hit_steps = [st for st in best_section.get("steps", []) if st.get("is_hit")]
    best_section = dict(best_section)
    best_section["steps"] = hit_steps
    best_section["_hit_mode"] = "content"
    return best_section


def _build_context(best_section: dict) -> str:
    """
    根据 _hit_mode 构建 context：
    title 命中 → 完整步骤
    content 命中 → 只返回命中的步骤（_select_best_section 已过滤）
    """
    title = best_section.get("title", "")
    steps = best_section.get("steps", [])
    hit_mode = best_section.get("_hit_mode", "title")

    context_parts = []
    if title:
        context_parts.append(f"文档标题：{title}")

    if hit_mode == "title":
        context_parts.append("完整步骤内容：")
    else:
        context_parts.append("相关步骤：")

    for i, step in enumerate(steps, 1):
        content = step.get("content", "")
        sub_steps = step.get("sub_steps", [])
        warnings = step.get("warnings", [])

        step_text = f"{i}. {content}"
        if sub_steps:
            for sub in sub_steps:
                step_text += f"\n   - {sub.get('text', '')}"
        if warnings:
            for w in warnings:
                step_text += f"\n   ⚠️ {w}"
        context_parts.append(step_text)

    return "\n".join(context_parts)


def _generate_answer(query: str, assembled_result: dict,
                     history: list[dict]) -> str:
    """
    调用 LLM 生成自然语言回答。
    assembled_result: Agent-5 组装的结构化结果。
    返回：自然语言回答。
    """
    sections = assembled_result.get("sections", [])
    best_section = _select_best_section(sections, query)
    answer_type = assembled_result.get("answer_type", "")

    # 构建 context
    context = _build_context(best_section)
    if answer_type and f"文档类型" not in context:
        context = f"文档类型：{answer_type}\n{context}"

    system_prompt = (
        "你是一个汽车维修助手。根据提供的维修手册内容，用自然语言回答用户问题。"
        "回答要准确、简洁，必要时引用具体步骤编号。如果内容不相关或无法回答，"
        "请说明'根据现有资料无法直接回答该问题'。"
    )

    messages = [{"role": "system", "content": system_prompt}]
    if history:
        messages.extend(history)
    messages.append({
        "role": "user",
        "content": f"用户问题：{query}\n\n参考资料：\n{context}"
    })

    # 生成回答（允许更长输出）
    url = f"{SILICONFLOW_API_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": INTENT_MODEL,
        "messages": messages,
        "max_tokens": 1024,
        "temperature": 0.3,
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()
    except Exception:
        # LLM 失败时返回原始组装结果
        return assembled_result.get("answer", "抱歉，生成回答时出现错误。")


# --------------------------------------------------------------------------- #
# FastAPI 服务模式
# --------------------------------------------------------------------------- #

def _run_serve(args):
    try:
        from fastapi import FastAPI, Query, Body
        from fastapi.responses import JSONResponse, StreamingResponse
        from fastapi.staticfiles import StaticFiles
        from pydantic import BaseModel
        import uvicorn
    except ImportError:
        print("请先安装: pip install fastapi uvicorn pydantic")
        sys.exit(1)

    # ----------------------------------------------------------------------- #
    # DTC 请求数据模型
    # ----------------------------------------------------------------------- #

    class FaultCode(BaseModel):
        code: str
        status: str  # "Active" / "History"
        description: str = ""

    class SystemFaults(BaseModel):
        name: str
        faultCodes: list[FaultCode]

    class DTCQueryRequest(BaseModel):
        vehicle: dict = {}
        systems: list[SystemFaults] = []
        session_id: str = None
        top_k: int = 5
        language: str = "ZH"  # EN/DE/ES/FR/NL/CS/DA/FI/HU/IT/NO/PL/PT/RU/SV/ZH

    db = a4_common.connect_mongo()
    zilliz_client, collection_name = a4_common.connect_zilliz()
    logger = a4_common.make_logger("orchestrator.api")
    # 自动load collection
    try:
        zilliz_client.load_collection(collection_name)
        logger.info(f"collection {collection_name} 已加载")
    except Exception as e:
        logger.warning(f"load collection失败: {e}")

    forced_project = args.project if args.project else None

    app = FastAPI(title="Orchestrator RAG 服务")

    # 静态文件服务：图片（挂载到具体路径，不影响 API 路由）
    images_dir = _ROOT / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/images", StaticFiles(directory=str(images_dir)), name="images")

    static_dir = _ROOT / "static"
    static_dir.mkdir(parents=True, exist_ok=True)

    # 对话历史存储（简单实现，生产环境应使用 Redis）
    session_history: dict[str, list[dict]] = {}

    @app.get("/")
    def root():
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/static/index.html")

    @app.get("/health")
    def health():
        return {"status": "ok", "bm25_version": retriever._bm25_version}

    @app.get("/query")
    def query_endpoint(
        query: str = Query(..., description="用户问题"),
        project: str = Query(None, description="项目 ID"),
        session_id: str = Query(None, description="会话 ID（多轮对话）"),
        top_k: int = Query(5, ge=1, le=20, description="检索数量"),
    ):
        """端到端查询：意图识别 → Query改写 → 检索 → 组装 → LLM生成"""
        start_time = time.time()

        # 1. 意图识别
        if not _intent_check(query):
            return JSONResponse({
                "status": "rejected",
                "message": "抱歉，我只能回答汽车维修相关的问题。",
                "elapsed_ms": int((time.time() - start_time) * 1000),
            })

        # 2. 多轮对话 query 改写
        history = session_history.get(session_id, []) if session_id else []
        rewritten_query = _rewrite_query(query, history)
        logger.info(f"query改写: '{query}' → '{rewritten_query}'")

        # 3. Agent-4 检索
        filters = {}
        if forced_project:
            filters["project"] = forced_project
        elif project:
            filters["project"] = project

        retrieval = retriever.retrieve(
            query=rewritten_query,
            filters=filters,
            top_k=top_k,
            db=db,
            zilliz_client=zilliz_client,
            collection_name=collection_name,
            logger=logger,
        )

        # 4. Agent-5 组装
        assembled = assembler.assemble(
            query=rewritten_query,
            retrieval_result=retrieval,
            db=db,
            logger=logger,
        )
        logger.info(f"assembled sections数: {len(assembled.get('sections', []))}, answer_type: {assembled.get('answer_type', '')}")

        # 5. LLM 生成自然语言回答
        answer = _generate_answer(rewritten_query, assembled, history)

        # 6. 更新对话历史
        if session_id:
            if session_id not in session_history:
                session_history[session_id] = []
            session_history[session_id].append({"role": "user", "content": query})
            session_history[session_id].append({"role": "assistant", "content": answer})
            # 只保留最近 3 轮
            if len(session_history[session_id]) > 6:
                session_history[session_id] = session_history[session_id][-6:]

        elapsed_ms = int((time.time() - start_time) * 1000)

        sections = assembled.get("sections", [])
        best_section = _select_best_section(sections, rewritten_query)
        logger.info(f"best_section title: {best_section.get('title', '')}, hit_mode: {best_section.get('_hit_mode', '')}, is_hit steps: {sum(1 for s in best_section.get('steps', []) if s.get('is_hit'))}")

        # 构建 sections 响应（只返回 best_section）
        response_sections = _convert_image_paths([{
            "title": best_section.get("title", ""),
            "overview_images": best_section.get("overview_images", []),
            "steps": [
                {
                    "step_num": st.get("step_num"),
                    "content": st.get("content", ""),
                    "is_hit": st.get("is_hit", False),
                    "images": st.get("images", []),
                    "tables": st.get("tables", []),
                    "warnings": st.get("warnings", []),
                    "sub_steps": st.get("sub_steps", []),
                }
                for st in best_section.get("steps", [])
            ]
        }])

        return JSONResponse({
            "status": "success",
            "query": query,
            "rewritten_query": rewritten_query,
            "answer": answer,
            "title": best_section.get("title", ""),
            "doc_type": assembled.get("answer_type", ""),
            "steps_count": len(best_section.get("steps", [])),
            "sections": response_sections,
            "elapsed_ms": elapsed_ms,
        })

    @app.post("/query")
    def query_post_endpoint(
        query: str = Body(..., embed=True),
        project: str = Body(None, embed=True),
        session_id: str = Body(None, embed=True),
        top_k: int = Body(5, embed=True),
    ):
        """POST 方式查询（适合前端调用）"""
        return query_endpoint(query, project, session_id, top_k)

    @app.get("/query/stream")
    def query_stream_endpoint(
        query: str = Query(..., description="用户问题"),
        project: str = Query(None, description="项目 ID"),
        session_id: str = Query(None, description="会话 ID"),
        top_k: int = Query(5, ge=1, le=20, description="检索数量"),
    ):
        """流式端到端查询：SSE 格式，meta → tokens → done(含sections)"""
        import json as _json

        start_time = time.time()

        # 1. 意图识别
        if not _intent_check(query):
            def _reject():
                yield f"data: {_json.dumps({'event': 'meta', 'status': 'rejected', 'message': '抱歉，我只能回答汽车维修相关的问题。'}, ensure_ascii=False)}\n\n"
                yield f"data: {_json.dumps({'event': 'done', 'elapsed_ms': int((time.time() - start_time) * 1000)}, ensure_ascii=False)}\n\n"
            return StreamingResponse(_reject(), media_type="text/event-stream")

        # 2. 多轮对话 query 改写
        history = session_history.get(session_id, []) if session_id else []
        rewritten_query = _rewrite_query(query, history)
        logger.info(f"stream query改写: '{query}' → '{rewritten_query}'")

        # 3. Agent-4 检索
        filters = {}
        if forced_project:
            filters["project"] = forced_project
        elif project:
            filters["project"] = project

        # 故障码精确匹配（优先于向量检索）
        import re as _re2
        from bson import ObjectId as _ObjId
        _dtc_re = _re2.compile(r'[A-Z]\d{4}(?:-\d+)?', _re2.IGNORECASE)
        _dtc_codes = list(dict.fromkeys(_dtc_re.findall(rewritten_query)))
        retrieval = None
        if _dtc_codes:
            _dtc_mongo_filter = {"content": {"$regex": "|".join(_re2.escape(c) for c in _dtc_codes), "$options": "i"}}
            if filters.get("project"):
                _dtc_mongo_filter["project"] = filters["project"]
            _dtc_children = list(db.child_documents.find(_dtc_mongo_filter))
            if _dtc_children:
                logger.info(f"stream DTC精确匹配命中 {len(_dtc_children)} 条: {_dtc_codes}")
                _hit_pids = list({c.get("parent_id") for c in _dtc_children if c.get("parent_id")})
                _siblings = list(db.child_documents.find({"parent_id": {"$in": _hit_pids}}))
                _parent_docs = list(db.parent_documents.find({"_id": {"$in": _hit_pids}}))
                _parent_info = {
                    str(p["_id"]): {"title": p.get("title", ""), "doc_type": p.get("doc_type", "procedural")}
                    for p in _parent_docs
                }
                for _c in _siblings:
                    if not _c.get("doc_type"):
                        _pid = str(_c.get("parent_id", ""))
                        _c["doc_type"] = _parent_info.get(_pid, {}).get("doc_type", "procedural")
                retrieval = {"results": _siblings, "parent_info": _parent_info}

        if retrieval is None:
            retrieval = retriever.retrieve(
                query=rewritten_query,
                filters=filters,
                top_k=top_k,
                db=db,
                zilliz_client=zilliz_client,
                collection_name=collection_name,
                logger=logger,
            )

        # 4. Agent-5 组装
        assembled = assembler.assemble(
            query=rewritten_query,
            retrieval_result=retrieval,
            db=db,
            logger=logger,
        )

        # 5. 选 best section
        sections = assembled.get("sections", [])
        best_section = _select_best_section(sections, rewritten_query)

        # 构建 sections 响应
        response_sections = _convert_image_paths([{
            "title": best_section.get("title", ""),
            "overview_images": best_section.get("overview_images", []),
            "steps": [
                {
                    "step_num": st.get("step_num"),
                    "content": st.get("content", ""),
                    "is_hit": st.get("is_hit", False),
                    "images": st.get("images", []),
                    "tables": st.get("tables", []),
                    "warnings": st.get("warnings", []),
                    "sub_steps": st.get("sub_steps", []),
                }
                for st in best_section.get("steps", [])
            ]
        }])

        # 6. 构建 LLM context
        context = _build_context(best_section)
        answer_type = assembled.get("answer_type", "")
        if answer_type and "文档类型" not in context:
            context = f"文档类型：{answer_type}\n{context}"

        # 故障码识别：匹配 P/B/C/U + 4位数字，或任意字母 + 4位数字
        import re as _re
        _dtc_pattern = _re.compile(r'\b[A-Z]\d{4}\b')
        _dtc_matches = _dtc_pattern.findall(rewritten_query.upper())
        if _dtc_matches:
            _code_list = ", ".join(dict.fromkeys(_dtc_matches))
            system_prompt = (
                f"你是一个汽车维修助手。请根据维修手册内容，按以下格式输出 {_code_list} 的诊断报告。\n"
                f"要求：\n"
                f"1. 每个章节必须单独展开，每节字数不少于150字，不得省略任何章节。\n"
                f"2. 在手册内容基础上进行润色和扩写，补充操作细节、判断依据和注意事项，使内容更完整易懂。\n"
                f"3. 扩写内容必须与手册主题一致，不得编造手册中完全没有依据的内容。\n"
                f"4. 如果某章节手册中确实无对应内容，用通用汽车维修知识补充，并在末尾注明'（以上为通用参考，请以实车手册为准）'。\n\n"
                f"输出格式：\n"
                f"## 故障定义\n## 故障现象\n## 电路系统检查\n## 电路系统测试\n## 部件测试\n## 维修指南\n## 参考视频"
            )
        else:
            system_prompt = (
                "你是一个汽车维修助手。根据提供的维修手册内容，用自然语言回答用户问题。"
                "回答要准确、简洁，必要时引用具体步骤编号。如果内容不相关或无法回答，"
                "请说明'根据现有资料无法直接回答该问题'。"
            )

        llm_messages = [{"role": "system", "content": system_prompt}]
        if history:
            llm_messages.extend(history)
        llm_messages.append({
            "role": "user",
            "content": f"用户问题：{rewritten_query}\n\n参考资料：\n{context}"
        })

        # 7. 流式生成
        def _stream_generate():
            # event 1: meta（立刻显示标题）
            meta_data = {
                "event": "meta",
                "title": best_section.get("title", ""),
                "doc_type": assembled.get("answer_type", ""),
                "steps_count": len(best_section.get("steps", [])),
                "query": query,
                "rewritten_query": rewritten_query,
            }
            yield f"data: {_json.dumps(meta_data, ensure_ascii=False)}\n\n"

            # event 2: sections（完整步骤+图片+表格，前端渲染左侧步骤列表）
            sections_data = {
                "event": "sections",
                "sections": response_sections,
            }
            yield f"data: {_json.dumps(sections_data, ensure_ascii=False)}\n\n"

            # event 3+: tokens（调用 LLM 流式接口，逐 token 输出）
            url = f"{SILICONFLOW_API_URL}/chat/completions"
            headers = {
                "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": INTENT_MODEL,
                "messages": llm_messages,
                "max_tokens": 1024,
                "temperature": 0.3,
                "stream": True,
            }

            full_answer = ""
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=60, stream=True)
                resp.raise_for_status()
                for line in resp.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data:"):
                        continue
                    if line.strip() == "data: [DONE]":
                        break
                    chunk = _json.loads(line[5:])
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta", {})
                        token_text = delta.get("content", "")
                        if token_text:
                            full_answer += token_text
                            yield f"data: {_json.dumps({'event': 'token', 'text': token_text}, ensure_ascii=False)}\n\n"
                        if choice.get("finish_reason") == "stop":
                            break
            except Exception as e:
                logger.warning(f"stream LLM 调用失败: {e}")
                full_answer = "抱歉，生成回答时出现错误。"
                yield f"data: {_json.dumps({'event': 'token', 'text': full_answer}, ensure_ascii=False)}\n\n"

            # 更新对话历史
            if session_id:
                if session_id not in session_history:
                    session_history[session_id] = []
                session_history[session_id].append({"role": "user", "content": query})
                session_history[session_id].append({"role": "assistant", "content": full_answer})
                if len(session_history[session_id]) > 6:
                    session_history[session_id] = session_history[session_id][-6:]

            # event N: done
            elapsed_ms = int((time.time() - start_time) * 1000)
            done_data = {
                "event": "done",
                "elapsed_ms": elapsed_ms,
            }
            yield f"data: {_json.dumps(done_data, ensure_ascii=False)}\n\n"

        return StreamingResponse(_stream_generate(), media_type="text/event-stream")

    @app.post("/query/dtc/stream")
    def query_dtc_stream(req: DTCQueryRequest):
        """DTC 故障码流式查询：SSE 格式，meta → sections → tokens → done"""
        import json as _json
        import re as _re
        from bson import ObjectId as _ObjectId

        start_time = time.time()

        # 1. 提取 Active / History 故障码（含描述和系统名）
        active_codes = []
        active_descs = {}   # code -> description
        history_codes = []
        history_descs = {}
        system_names = {}   # code -> system name
        for system in req.systems:
            for fault in system.faultCodes:
                system_names[fault.code] = system.name
                if fault.status == "Active":
                    active_codes.append(fault.code)
                    if fault.description:
                        active_descs[fault.code] = fault.description
                else:
                    history_codes.append(fault.code)
                    if fault.description:
                        history_descs[fault.code] = fault.description

        if not active_codes:
            active_codes = [f.code for s in req.systems for f in s.faultCodes]

        if not active_codes:
            def _no_codes():
                yield f"data: {_json.dumps({'event': 'meta', 'status': 'rejected', 'message': '未提供故障码'}, ensure_ascii=False)}\n\n"
                yield f"data: {_json.dumps({'event': 'done', 'elapsed_ms': 0}, ensure_ascii=False)}\n\n"
            return StreamingResponse(_no_codes(), media_type="text/event-stream")

        # 2. project / filters
        filters = {}
        if forced_project:
            filters["project"] = forced_project
        else:
            filters["project"] = "accord_2016_fhev"
        top_k = req.top_k

        _engine = req.vehicle.get('engine', '')
        vehicle_info = f"{req.vehicle.get('year', '')} {req.vehicle.get('make', '')} {req.vehicle.get('model', '')} {_engine}".strip()

        _lang_map = {
            "EN": "English", "DE": "German", "ES": "Spanish", "FR": "French",
            "NL": "Dutch", "CS": "Czech", "DA": "Danish", "FI": "Finnish",
            "HU": "Hungarian", "IT": "Italian", "NO": "Norwegian", "PL": "Polish",
            "PT": "Portuguese", "RU": "Russian", "SV": "Swedish", "ZH": "Chinese",
        }
        _lang_code = (req.language or "ZH").upper()
        _lang_name = _lang_map.get(_lang_code, "Chinese")
        _lang_instruction = f"IMPORTANT: You must write the entire report in {_lang_name} only. Do not use any other language."

        # 构建带描述的故障码信息
        def _fmt_codes(codes, descs, snames):
            parts = []
            for c in codes:
                desc = descs.get(c, '')
                sname = snames.get(c, '')
                line = c
                if desc:
                    line += f"（{desc}）"
                if sname:
                    line += f" [{sname}]"
                parts.append(line)
            return "、".join(parts)

        active_info = _fmt_codes(active_codes, active_descs, system_names)
        is_multi = len(active_codes) > 1

        logger.info(f"DTC stream: active=[{active_info}], history={history_codes}, multi={is_multi}, vehicle={vehicle_info}")

        # 3. 每个 Active 故障码单独检索，收集 (code, context, hit) 列表
        def _retrieve_one(code: str):
            mongo_filter = {"content": {"$regex": _re.escape(code), "$options": "i"}}
            if filters.get("project"):
                mongo_filter["project"] = filters["project"]
            children = list(db.child_documents.find(mongo_filter))
            if children:
                hit_pids = list({c.get("parent_id") for c in children if c.get("parent_id")})
                siblings = list(db.child_documents.find({"parent_id": {"$in": hit_pids}}))
                parent_docs = list(db.parent_documents.find({"_id": {"$in": hit_pids}}))
                pinfo = {
                    str(p["_id"]): {"title": p.get("title", ""), "doc_type": p.get("doc_type", "procedural")}
                    for p in parent_docs
                }
                for c in siblings:
                    if not c.get("doc_type"):
                        c["doc_type"] = pinfo.get(str(c.get("parent_id", "")), {}).get("doc_type", "procedural")
                return {"results": siblings, "parent_info": pinfo}, True
            else:
                result = retriever.retrieve(
                    query=f"{code} 故障码诊断",
                    filters=filters,
                    top_k=top_k,
                    db=db,
                    zilliz_client=zilliz_client,
                    collection_name=collection_name,
                    logger=logger,
                )
                return result, False

        # 4. 构建每个故障码的 context
        code_contexts = []
        all_response_sections = []
        for code in active_codes:
            retrieval, hit = _retrieve_one(code)
            assembled = assembler.assemble(
                query=f"{code} 故障码诊断",
                retrieval_result=retrieval,
                db=db,
                logger=logger,
            )
            sections = assembled.get("sections", [])
            best = _select_best_section(sections, code)
            ctx = _build_context(best)
            code_contexts.append({"code": code, "context": ctx, "hit": hit, "section": best})
            all_response_sections.extend(_convert_image_paths([{
                "title": best.get("title", f"{code} 诊断"),
                "overview_images": best.get("overview_images", []),
                "steps": [
                    {
                        "step_num": st.get("step_num"),
                        "content": st.get("content", ""),
                        "is_hit": st.get("is_hit", False),
                        "images": st.get("images", []),
                        "tables": st.get("tables", []),
                        "warnings": st.get("warnings", []),
                        "sub_steps": st.get("sub_steps", []),
                    }
                    for st in best.get("steps", [])
                ]
            }]))

        # 5. 构建 LLM messages
        # 章节标题按语言动态切换
        _sections_titles = {
            "EN": "## Fault Definition\n## Fault Symptoms\n## Circuit System Inspection\n## Circuit System Testing\n## Component Testing\n## Repair Guide\n## Reference Videos",
            "DE": "## Fehlerdefinition\n## Fehlersymptome\n## Schaltkreisprüfung\n## Schaltkreistest\n## Bauteiltest\n## Reparaturanleitung\n## Referenzvideos",
            "ES": "## Definición de falla\n## Síntomas de falla\n## Inspección del circuito\n## Prueba del circuito\n## Prueba de componentes\n## Guía de reparación\n## Videos de referencia",
            "FR": "## Définition du défaut\n## Symptômes du défaut\n## Inspection du circuit\n## Test du circuit\n## Test des composants\n## Guide de réparation\n## Vidéos de référence",
            "NL": "## Foutdefinitie\n## Foutsymptomen\n## Circuitinspectie\n## Circuittest\n## Componenttest\n## Reparatiegids\n## Referentievideo's",
            "CS": "## Definice závady\n## Příznaky závady\n## Kontrola obvodu\n## Test obvodu\n## Test součástí\n## Průvodce opravou\n## Referenční videa",
            "DA": "## Fejldefinition\n## Fejlsymptomer\n## Kredsløbsinspektion\n## Kredsløbstest\n## Komponenttest\n## Reparationsvejledning\n## Referencevideoer",
            "FI": "## Vian määritelmä\n## Vian oireet\n## Piirin tarkastus\n## Piirin testaus\n## Komponenttitesti\n## Korjausopas\n## Viitevideoita",
            "HU": "## Hibadefiníció\n## Hibatünetek\n## Áramkörvizsgálat\n## Áramkörtest\n## Alkatrészvizsgálat\n## Javítási útmutató\n## Referencia videók",
            "IT": "## Definizione del guasto\n## Sintomi del guasto\n## Ispezione del circuito\n## Test del circuito\n## Test dei componenti\n## Guida alla riparazione\n## Video di riferimento",
            "NO": "## Feildefinisjonen\n## Feilsymptomer\n## Kretsinspeksjon\n## Kredsløpstest\n## Komponenttest\n## Reparasjonsveiledning\n## Referansevideoer",
            "PL": "## Definicja usterki\n## Objawy usterki\n## Kontrola obwodu\n## Test obwodu\n## Test komponentów\n## Przewodnik naprawy\n## Filmy referencyjne",
            "PT": "## Definição de falha\n## Sintomas de falha\n## Inspeção do circuito\n## Teste do circuito\n## Teste de componentes\n## Guia de reparo\n## Vídeos de referência",
            "RU": "## Определение неисправности\n## Симптомы неисправности\n## Проверка цепи\n## Тестирование цепи\n## Тестирование компонентов\n## Руководство по ремонту\n## Справочные видео",
            "SV": "## Feldefinition\n## Felsymptom\n## Kretsinspektion\n## Kretstestning\n## Komponenttest\n## Reparationsguide\n## Referensvideor",
            "ZH": "## 故障定义\n## 故障现象\n## 电路系统检查\n## 电路系统测试\n## 部件测试\n## 维修指南\n## 参考视频",
        }
        _sections_fmt = _sections_titles.get(_lang_code, _sections_titles["ZH"])

        # 多语言注释文本
        _i18n = {
            "ZH": {
                "general_ref": "（以上为通用参考，请以实车手册为准）",
                "disclaimer": "⚠️ 以下内容基于通用汽车维修知识，非原厂维修手册，仅供参考。",
                "general_note": "（通用参考）",
                "header_title": "## 车辆信息",
                "vehicle_label": "车辆",
                "active_label": "Active故障码",
                "history_label": "历史故障码",
                "system_label": "系统",
            },
            "EN": {
                "general_ref": "(General reference — please refer to the official repair manual for your vehicle.)",
                "disclaimer": "⚠️ The following content is based on general automotive repair knowledge, not the OEM repair manual. For reference only.",
                "general_note": "(General reference)",
                "header_title": "## Vehicle Information",
                "vehicle_label": "Vehicle",
                "active_label": "Active DTCs",
                "history_label": "History DTCs",
                "system_label": "System",
            },
            "DE": {
                "general_ref": "(Allgemeine Referenz – bitte das offizielle Reparaturhandbuch Ihres Fahrzeugs konsultieren.)",
                "disclaimer": "⚠️ Der folgende Inhalt basiert auf allgemeinem Kfz-Reparaturwissen, nicht auf dem OEM-Reparaturhandbuch. Nur zur Orientierung.",
                "general_note": "(Allgemeine Referenz)",
                "header_title": "## Fahrzeuginformationen",
                "vehicle_label": "Fahrzeug",
                "active_label": "Aktive DTCs",
                "history_label": "Historische DTCs",
                "system_label": "System",
            },
            "ES": {
                "general_ref": "(Referencia general — consulte el manual de reparación oficial de su vehículo.)",
                "disclaimer": "⚠️ El siguiente contenido se basa en conocimientos generales de reparación automotriz, no en el manual OEM. Solo como referencia.",
                "general_note": "(Referencia general)",
                "header_title": "## Información del vehículo",
                "vehicle_label": "Vehículo",
                "active_label": "DTCs activos",
                "history_label": "DTCs históricos",
                "system_label": "Sistema",
            },
            "FR": {
                "general_ref": "(Référence générale — veuillez consulter le manuel de réparation officiel de votre véhicule.)",
                "disclaimer": "⚠️ Le contenu suivant est basé sur des connaissances générales en réparation automobile, pas sur le manuel OEM. À titre indicatif uniquement.",
                "general_note": "(Référence générale)",
                "header_title": "## Informations sur le véhicule",
                "vehicle_label": "Véhicule",
                "active_label": "DTCs actifs",
                "history_label": "DTCs historiques",
                "system_label": "Système",
            },
        }
        # 其余语言回退到英文
        _t = _i18n.get(_lang_code, _i18n["EN"])

        # history_info 用本地化标签
        history_info = f"{_t['history_label']}: {_fmt_codes(history_codes, history_descs, system_names)}" if history_codes else ""

        # 多码融合分析章节标题（按语言）
        _multi_sections = {
            "ZH": ("## 故障码解释", "## 故障原因分析", "## 可能导致的问题", "## 解决方案"),
            "EN": ("## DTC Explanation", "## Root Cause Analysis", "## Potential Consequences", "## Solution"),
            "DE": ("## DTC-Erklärung", "## Ursachenanalyse", "## Mögliche Folgen", "## Lösung"),
            "ES": ("## Explicación de DTCs", "## Análisis de causa raíz", "## Consecuencias potenciales", "## Solución"),
            "FR": ("## Explication des DTCs", "## Analyse des causes", "## Conséquences potentielles", "## Solution"),
            "NL": ("## DTC-uitleg", "## Oorzaakanalyse", "## Mogelijke gevolgen", "## Oplossing"),
            "CS": ("## Vysvětlení DTC", "## Analýza příčin", "## Možné důsledky", "## Řešení"),
            "DA": ("## DTC-forklaring", "## Årsagsanalyse", "## Mulige konsekvenser", "## Løsning"),
            "FI": ("## DTC-selitys", "## Juurisyyanalyysi", "## Mahdolliset seuraukset", "## Ratkaisu"),
            "HU": ("## DTC magyarázat", "## Gyökérok-elemzés", "## Lehetséges következmények", "## Megoldás"),
            "IT": ("## Spiegazione DTC", "## Analisi delle cause", "## Conseguenze potenziali", "## Soluzione"),
            "NO": ("## DTC-forklaring", "## Årsaksanalyse", "## Mulige konsekvenser", "## Løsning"),
            "PL": ("## Wyjaśnienie DTC", "## Analiza przyczyn", "## Możliwe konsekwencje", "## Rozwiązanie"),
            "PT": ("## Explicação de DTCs", "## Análise de causa raiz", "## Consequências potenciais", "## Solução"),
            "RU": ("## Объяснение DTC", "## Анализ первопричин", "## Возможные последствия", "## Решение"),
            "SV": ("## DTC-förklaring", "## Rotorsaksanalys", "## Möjliga konsekvenser", "## Lösning"),
        }
        _ms = _multi_sections.get(_lang_code, _multi_sections["EN"])

        # 构建完整车辆信息头部（含 systems 信息）
        _systems_lines = []
        for system in req.systems:
            active_in_sys = [f.code for f in system.faultCodes if f.status == "Active"]
            history_in_sys = [f.code for f in system.faultCodes if f.status != "Active"]
            line = f"  - {_t['system_label']}: {system.name}"
            if active_in_sys:
                line += f" | {_t['active_label']}: {', '.join(active_in_sys)}"
            if history_in_sys:
                line += f" | {_t['history_label']}: {', '.join(history_in_sys)}"
            _systems_lines.append(line)

        _vehicle_header = (
            f"{_t['header_title']}\n"
            f"{_t['vehicle_label']}: {vehicle_info}\n"
            + "\n".join(_systems_lines)
            + (f"\n{_t['history_label']}: {_fmt_codes(history_codes, history_descs, system_names)}" if history_codes else "")
        )

        if not is_multi:
            # 单故障码：完整报告
            code, ctx, hit = code_contexts[0]["code"], code_contexts[0]["context"], code_contexts[0]["hit"]
            if hit:
                system_prompt = (
                    f"{_lang_instruction}\n\n"
                    f"You are a professional automotive repair engineer.\n"
                    f"Vehicle: {vehicle_info}\n"
                    f"Active DTCs: {active_info}\n"
                    f"{history_info}\n\n"
                    f"Based on the repair manual content below, output a detailed diagnostic report in the fixed format.\n"
                    f"Requirements:\n"
                    f"1. Each section must be expanded independently with at least 150 words per section. No section may be omitted.\n"
                    f"2. Do not use short bullet lists — each section must be written in full paragraphs.\n"
                    f"3. Elaborate on the manual content by adding operational details, diagnostic criteria, and precautions.\n"
                    f"4. All elaborations must be consistent with the manual topic. Do not fabricate content not supported by the manual.\n"
                    f"5. If a section has no corresponding manual content, supplement with general automotive knowledge and append: '{_t['general_ref']}'\n\n"
                    f"Output format:\n{_sections_fmt}"
                )
            else:
                system_prompt = (
                    f"{_lang_instruction}\n\n"
                    f"You are a professional automotive repair engineer.\n"
                    f"Vehicle: {vehicle_info}\n"
                    f"Active DTCs: {active_info}\n"
                    f"{history_info}\n\n"
                    f"No record found in the repair manual for this DTC. Please generate a detailed diagnostic report based on professional knowledge.\n"
                    f"Requirements:\n"
                    f"1. Each section must be expanded independently with at least 150 words per section. No section may be omitted.\n"
                    f"2. Do not use short bullet lists — each section must be written in full paragraphs.\n"
                    f"3. Elaborate with operational details, diagnostic criteria, and precautions.\n"
                    f"4. If a section has no corresponding content, supplement with general automotive knowledge and append: '{_t['general_ref']}'\n"
                    f"5. At the very beginning of the report, output: {_t['disclaimer']}\n\n"
                    f"Output format:\n{_sections_fmt}"
                )
            user_content = f"{_vehicle_header}\n\nReference material:\n{ctx}"
        else:
            # 多故障码：融合分析
            combined_ctx = ""
            for item in code_contexts:
                src = _t["general_note"] if not item["hit"] else "(manual)"
                combined_ctx += f"\n\n--- {item['code']} {src} ---\n{item['context']}"

            system_prompt = (
                f"{_lang_instruction}\n\n"
                f"You are a professional automotive repair engineer.\n"
                f"Vehicle: {vehicle_info}\n"
                f"Active DTCs: {active_info}\n"
                f"{history_info}\n\n"
                f"The vehicle has multiple active DTCs. Please perform a comprehensive integrated analysis and output a single diagnostic report.\n"
                f"The report must cover the following four sections, each with at least 150 words, written in full paragraphs:\n\n"
                f"{_ms[0]}\n"
                f"Explain each DTC's meaning, the systems and components involved, and whether the DTCs are related to each other.\n\n"
                f"{_ms[1]}\n"
                f"Analyze the possible causes for these DTCs appearing simultaneously, including common root causes, interdependencies, and individual triggers.\n\n"
                f"{_ms[2]}\n"
                f"Describe the impact on vehicle performance, safety, and other systems if these DTCs are not addressed, ordered by severity.\n\n"
                f"{_ms[3]}\n"
                f"Provide comprehensive repair recommendations including priority order, specific inspection and repair steps, and verification methods.\n\n"
                f"If a DTC has no manual record, analyze based on general knowledge and append {_t['general_note']} to that content."
            )
            user_content = f"{_vehicle_header}\n\nReference material for each DTC:{combined_ctx}"

        llm_messages = [{"role": "system", "content": system_prompt}]
        history = session_history.get(req.session_id, []) if req.session_id else []
        if history:
            llm_messages.extend(history)
        llm_messages.append({"role": "user", "content": user_content})

        # 6. 流式生成
        def _dtc_stream_generate():
            meta_data = {
                "event": "meta",
                "mode": "multi" if is_multi else "single",
                "vehicle": vehicle_info,
                "dtc_codes": [
                    {
                        "code": c,
                        "description": active_descs.get(c, ""),
                        "system": system_names.get(c, ""),
                    }
                    for c in active_codes
                ],
                "history_codes": [
                    {
                        "code": c,
                        "description": history_descs.get(c, ""),
                        "system": system_names.get(c, ""),
                    }
                    for c in history_codes
                ],
                "language": _lang_code,
            }
            yield f"data: {_json.dumps(meta_data, ensure_ascii=False)}\n\n"

            sections_data = {"event": "sections", "sections": all_response_sections}
            yield f"data: {_json.dumps(sections_data, ensure_ascii=False)}\n\n"

            # 硬输出车辆信息前置（不依赖 LLM）
            yield f"data: {_json.dumps({'event': 'token', 'text': _vehicle_header + chr(10) + chr(10)}, ensure_ascii=False)}\n\n"

            url = f"{SILICONFLOW_API_URL}/chat/completions"
            headers = {
                "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": INTENT_MODEL,
                "messages": llm_messages,
                "max_tokens": 1500 if is_multi else 3000,
                "temperature": 0.3,
                "stream": True,
            }

            full_answer = ""
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=60, stream=True)
                resp.raise_for_status()
                for line in resp.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data:"):
                        continue
                    if line.strip() == "data: [DONE]":
                        break
                    chunk = _json.loads(line[5:])
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta", {})
                        token_text = delta.get("content", "")
                        if token_text:
                            full_answer += token_text
                            yield f"data: {_json.dumps({'event': 'token', 'text': token_text}, ensure_ascii=False)}\n\n"
                        if choice.get("finish_reason") == "stop":
                            break
            except Exception as e:
                logger.warning(f"DTC stream LLM 调用失败: {e}")
                full_answer = "抱歉，生成回答时出现错误。"
                yield f"data: {_json.dumps({'event': 'token', 'text': full_answer}, ensure_ascii=False)}\n\n"

            if req.session_id:
                if req.session_id not in session_history:
                    session_history[req.session_id] = []
                session_history[req.session_id].append({"role": "user", "content": user_content})
                session_history[req.session_id].append({"role": "assistant", "content": full_answer})
                if len(session_history[req.session_id]) > 6:
                    session_history[req.session_id] = session_history[req.session_id][-6:]

            elapsed_ms = int((time.time() - start_time) * 1000)
            yield f"data: {_json.dumps({'event': 'done', 'elapsed_ms': elapsed_ms}, ensure_ascii=False)}\n\n"

        return StreamingResponse(_dtc_stream_generate(), media_type="text/event-stream")

    @app.post("/query/dtc/json/stream")
    def query_dtc_json_stream(req: DTCQueryRequest):
        """DTC 故障码结构化流式接口：按 section 逐个推送 JSON 事件"""
        import json as _json
        import re as _re
        from bson import ObjectId as _ObjectId

        start_time = time.time()

        # ── 前处理（与 /query/dtc/stream 相同逻辑）──────────────────────────
        active_codes = []
        active_descs = {}
        history_codes = []
        history_descs = {}
        system_names = {}
        for system in req.systems:
            for fault in system.faultCodes:
                system_names[fault.code] = system.name
                if fault.status == "Active":
                    active_codes.append(fault.code)
                    if fault.description:
                        active_descs[fault.code] = fault.description
                else:
                    history_codes.append(fault.code)
                    if fault.description:
                        history_descs[fault.code] = fault.description

        if not active_codes:
            active_codes = [f.code for s in req.systems for f in s.faultCodes]

        if not active_codes:
            def _no_codes():
                yield f"data: {_json.dumps({'event': 'error', 'message': '未提供故障码'}, ensure_ascii=False)}\n\n"
            return StreamingResponse(_no_codes(), media_type="text/event-stream")

        filters = {}
        if forced_project:
            filters["project"] = forced_project
        else:
            filters["project"] = "accord_2016_fhev"
        top_k = req.top_k

        _engine = req.vehicle.get('engine', '')
        vehicle_info = f"{req.vehicle.get('year', '')} {req.vehicle.get('make', '')} {req.vehicle.get('model', '')} {_engine}".strip()
        brand = req.vehicle.get('make', '')

        _lang_map = {
            "EN": "English", "DE": "German", "ES": "Spanish", "FR": "French",
            "NL": "Dutch", "CS": "Czech", "DA": "Danish", "FI": "Finnish",
            "HU": "Hungarian", "IT": "Italian", "NO": "Norwegian", "PL": "Polish",
            "PT": "Portuguese", "RU": "Russian", "SV": "Swedish", "ZH": "Chinese",
        }
        _lang_code = (req.language or "ZH").upper()
        _lang_name = _lang_map.get(_lang_code, "Chinese")
        _lang_instruction = f"IMPORTANT: You must write the entire report in {_lang_name} only. Do not use any other language."

        # 导航和章节标签按语言
        _nav_labels = {
            "ZH": {"definition": "故障定义", "symptoms": "故障现象", "test_steps": "诊断步骤",
                   "diagrams": "参考示意图", "videos": "参考视频"},
            "EN": {"definition": "Fault Definition", "symptoms": "Fault Symptoms", "test_steps": "Diagnostic Steps",
                   "diagrams": "Reference Diagrams", "videos": "Reference Videos"},
            "DE": {"definition": "Fehlerdefinition", "symptoms": "Fehlersymptome", "test_steps": "Diagnoseschritte",
                   "diagrams": "Referenzdiagramme", "videos": "Referenzvideos"},
            "ES": {"definition": "Definición de falla", "symptoms": "Síntomas de falla", "test_steps": "Pasos de diagnóstico",
                   "diagrams": "Diagramas de referencia", "videos": "Videos de referencia"},
            "FR": {"definition": "Définition du défaut", "symptoms": "Symptômes du défaut", "test_steps": "Étapes de diagnostic",
                   "diagrams": "Diagrammes de référence", "videos": "Vidéos de référence"},
            "NL": {"definition": "Foutdefinitie", "symptoms": "Foutsymptomen", "test_steps": "Diagnosestappen",
                   "diagrams": "Referentiediagrammen", "videos": "Referentievideo's"},
            "IT": {"definition": "Definizione del guasto", "symptoms": "Sintomi del guasto", "test_steps": "Passi diagnostici",
                   "diagrams": "Diagrammi di riferimento", "videos": "Video di riferimento"},
            "PT": {"definition": "Definição de falha", "symptoms": "Sintomas de falha", "test_steps": "Passos de diagnóstico",
                   "diagrams": "Diagramas de referência", "videos": "Vídeos de referência"},
            "RU": {"definition": "Определение неисправности", "symptoms": "Симптомы", "test_steps": "Шаги диагностики",
                   "diagrams": "Справочные схемы", "videos": "Справочные видео"},
            "CS": {"definition": "Definice závady", "symptoms": "Příznaky závady", "test_steps": "Kroky diagnostiky",
                   "diagrams": "Referenční diagramy", "videos": "Referenční videa"},
            "DA": {"definition": "Fejldefinition", "symptoms": "Fejlsymptomer", "test_steps": "Diagnosetrin",
                   "diagrams": "Referencediagrammer", "videos": "Referencevideoer"},
            "FI": {"definition": "Vian määritelmä", "symptoms": "Vian oireet", "test_steps": "Diagnostiikkavaiheet",
                   "diagrams": "Viitekaaviot", "videos": "Viitevideoita"},
            "HU": {"definition": "Hibadefiníció", "symptoms": "Hibatünetek", "test_steps": "Diagnosztikai lépések",
                   "diagrams": "Referencia diagramok", "videos": "Referencia videók"},
            "NO": {"definition": "Feildefinisjonen", "symptoms": "Feilsymptomer", "test_steps": "Diagnosesteg",
                   "diagrams": "Referansediagrammer", "videos": "Referansevideoer"},
            "PL": {"definition": "Definicja usterki", "symptoms": "Objawy usterki", "test_steps": "Kroki diagnostyki",
                   "diagrams": "Diagramy referencyjne", "videos": "Filmy referencyjne"},
            "SV": {"definition": "Feldefinition", "symptoms": "Felsymptom", "test_steps": "Diagnostiksteg",
                   "diagrams": "Referensdiagram", "videos": "Referensvideor"},
        }
        _lbl = _nav_labels.get(_lang_code, _nav_labels["EN"])

        # 多码融合分析章节标题
        _multi_sections_json = {
            "ZH": ("故障码解释", "故障原因分析", "可能导致的问题", "解决方案"),
            "EN": ("DTC Explanation", "Root Cause Analysis", "Potential Consequences", "Solution"),
            "DE": ("DTC-Erklärung", "Ursachenanalyse", "Mögliche Folgen", "Lösung"),
            "ES": ("Explicación de DTCs", "Análisis de causa raíz", "Consecuencias potenciales", "Solución"),
            "FR": ("Explication des DTCs", "Analyse des causes", "Conséquences potentielles", "Solution"),
            "NL": ("DTC-uitleg", "Oorzaakanalyse", "Mogelijke gevolgen", "Oplossing"),
            "IT": ("Spiegazione DTC", "Analisi delle cause", "Conseguenze potenziali", "Soluzione"),
            "PT": ("Explicação de DTCs", "Análise de causa raiz", "Consequências potenciais", "Solução"),
            "RU": ("Объяснение DTC", "Анализ первопричин", "Возможные последствия", "Решение"),
            "CS": ("Vysvětlení DTC", "Analýza příčin", "Možné důsledky", "Řešení"),
            "DA": ("DTC-forklaring", "Årsagsanalyse", "Mulige konsekvenser", "Løsning"),
            "FI": ("DTC-selitys", "Juurisyyanalyysi", "Mahdolliset seuraukset", "Ratkaisu"),
            "HU": ("DTC magyarázat", "Gyökérok-elemzés", "Lehetséges következmények", "Megoldás"),
            "NO": ("DTC-forklaring", "Årsaksanalyse", "Mulige konsekvenser", "Løsning"),
            "PL": ("Wyjaśnienie DTC", "Analiza przyczyn", "Możliwe konsekwencje", "Rozwiązanie"),
            "SV": ("DTC-förklaring", "Rotorsaksanalys", "Möjliga konsekvenser", "Lösning"),
        }
        _ms = _multi_sections_json.get(_lang_code, _multi_sections_json["EN"])

        # 免责声明按语言
        _disclaimer_map = {
            "ZH": "⚠️ 以下内容基于通用汽车维修知识，非原厂维修手册，仅供参考。",
            "EN": "⚠️ Based on general automotive knowledge, not OEM manual. For reference only.",
            "DE": "⚠️ Basiert auf allgemeinem Kfz-Wissen, nicht auf dem OEM-Handbuch. Nur zur Orientierung.",
            "ES": "⚠️ Basado en conocimiento general, no en el manual OEM. Solo como referencia.",
            "FR": "⚠️ Basé sur des connaissances générales, pas sur le manuel OEM. À titre indicatif.",
            "NL": "⚠️ Gebaseerd op algemene kennis, niet op het OEM-handboek. Alleen ter referentie.",
            "IT": "⚠️ Basato su conoscenze generali, non sul manuale OEM. Solo a scopo informativo.",
            "PT": "⚠️ Baseado em conhecimento geral, não no manual OEM. Apenas para referência.",
            "RU": "⚠️ Основано на общих знаниях, не на руководстве OEM. Только для справки.",
            "CS": "⚠️ Založeno na obecných znalostech, nikoli na příručce OEM. Pouze pro referenci.",
            "DA": "⚠️ Baseret på generel viden, ikke OEM-håndbogen. Kun til reference.",
            "FI": "⚠️ Perustuu yleiseen tietoon, ei OEM-käsikirjaan. Vain viitteeksi.",
            "HU": "⚠️ Általános tudáson alapul, nem OEM kézikönyvön. Csak tájékoztató jellegű.",
            "NO": "⚠️ Basert på generell kunnskap, ikke OEM-håndboken. Kun til referanse.",
            "PL": "⚠️ Oparte na ogólnej wiedzy, nie na podręczniku OEM. Tylko do celów informacyjnych.",
            "SV": "⚠️ Baserat på allmän kunskap, inte OEM-handboken. Endast för referens.",
        }
        _disclaimer = _disclaimer_map.get(_lang_code, _disclaimer_map["EN"])

        def _fmt_codes(codes, descs, snames):
            parts = []
            for c in codes:
                line = c
                if descs.get(c): line += f"({descs[c]})"
                if snames.get(c): line += f" [{snames[c]}]"
                parts.append(line)
            return ", ".join(parts)

        active_info = _fmt_codes(active_codes, active_descs, system_names)
        history_info = _fmt_codes(history_codes, history_descs, system_names) if history_codes else ""
        is_multi = len(active_codes) > 1

        def _retrieve_one(code: str):
            mongo_filter = {"content": {"$regex": _re.escape(code), "$options": "i"}}
            if filters.get("project"):
                mongo_filter["project"] = filters["project"]
            children = list(db.child_documents.find(mongo_filter))
            if children:
                hit_pids = list({c.get("parent_id") for c in children if c.get("parent_id")})
                siblings = list(db.child_documents.find({"parent_id": {"$in": hit_pids}}))
                parent_docs = list(db.parent_documents.find({"_id": {"$in": hit_pids}}))
                pinfo = {str(p["_id"]): {"title": p.get("title", ""), "doc_type": p.get("doc_type", "procedural")} for p in parent_docs}
                for c in siblings:
                    if not c.get("doc_type"):
                        c["doc_type"] = pinfo.get(str(c.get("parent_id", "")), {}).get("doc_type", "procedural")
                return {"results": siblings, "parent_info": pinfo}, True, pinfo
            else:
                result = retriever.retrieve(query=f"{code} 故障码诊断", filters=filters, top_k=top_k,
                                            db=db, zilliz_client=zilliz_client,
                                            collection_name=collection_name, logger=logger)
                return result, False, {}

        # ── 检索每个故障码 ──────────────────────────────────────────────────
        code_data = []
        for code in active_codes:
            retrieval, hit, pinfo = _retrieve_one(code)
            assembled = assembler.assemble(query=f"{code} 故障码诊断", retrieval_result=retrieval, db=db, logger=logger)
            sections = assembled.get("sections", [])
            best = _select_best_section(sections, code)
            ctx = _build_context(best)

            def _image_description(step_content: str = "", caption: str = "") -> str:
                return (step_content or caption or "").strip()

            # 提取图片（数据库存 path 字段，需转换为 url，去重）
            images = []
            _seen_urls = set()
            for step in best.get("steps", []):
                step_content = step.get("content", "")
                for img in step.get("images", []):
                    raw = img.get("path") or img.get("url", "")
                    if raw:
                        url = raw.strip().replace(_WORK_DIR, _BASE_URL)
                        if url not in _seen_urls:
                            _seen_urls.add(url)
                            caption = img.get("caption", "")
                            images.append({
                                "media_type": "image",
                                "title": caption,
                                "description": _image_description(step_content, caption),
                                "url": url,
                            })
            for img in best.get("overview_images", []):
                raw = img.get("path") or img.get("url", "")
                if raw:
                    url = raw.strip().replace(_WORK_DIR, _BASE_URL)
                    if url not in _seen_urls:
                        _seen_urls.add(url)
                        caption = img.get("caption", "")
                        images.insert(0, {
                            "media_type": "image",
                            "title": caption,
                            "description": _image_description("", caption),
                            "url": url,
                        })

            # 手册原始步骤文本
            steps_text = "\n".join(
                f"{i}. {st.get('content', '')}"
                for i, st in enumerate(best.get("steps", []), 1)
                if st.get("content")
            )

            code_data.append({
                "code": code,
                "description": active_descs.get(code, ""),
                "title": best.get("title", f"{code} 诊断"),
                "hit": hit,
                "ctx": ctx,
                "images": images,
                "steps_text": steps_text,
            })

        # ── 流式生成 ────────────────────────────────────────────────────────
        def _json_stream_generate():
            llm_url = f"{SILICONFLOW_API_URL}/chat/completions"
            llm_headers = {"Authorization": f"Bearer {SILICONFLOW_API_KEY}", "Content-Type": "application/json"}

            def _call_llm(messages, max_tokens=800, temperature=0.3):
                payload = {"model": INTENT_MODEL, "messages": messages,
                           "max_tokens": max_tokens, "temperature": temperature, "stream": False}
                try:
                    resp = requests.post(llm_url, headers=llm_headers, json=payload, timeout=90)
                    resp.raise_for_status()
                    return resp.json()["choices"][0]["message"]["content"].strip()
                except Exception as e:
                    logger.warning(f"JSON stream LLM 失败: {e}")
                    return ""

            # 视频搜索词中"维修"的多语言翻译
            _repair_word = {
                "ZH": "维修", "EN": "repair", "DE": "Reparatur", "ES": "reparación",
                "FR": "réparation", "NL": "reparatie", "IT": "riparazione",
                "PT": "reparo", "RU": "ремонт", "CS": "oprava", "DA": "reparation",
                "FI": "korjaus", "HU": "javítás", "NO": "reparasjon",
                "PL": "naprawa", "SV": "reparation",
            }.get(_lang_code, "repair")

            def _build_video_items(search_query: str) -> list:
                """构建 YouTube 搜索跳转链接"""
                import urllib.parse
                q = urllib.parse.quote_plus(search_query)
                return [{
                    "media_type": "video",
                    "title": search_query,
                    "description": "",
                    "url": f"https://www.youtube.com/results?search_query={q}",
                    "thumbnail": "",
                }]

            def _translate_text(text: str, max_tokens=300) -> str:
                text = (text or "").strip()
                if not text or _lang_code == "ZH":
                    return text
                return _call_llm([
                    {"role": "system", "content": (
                        f"You are a strict professional translator. Translate the entire input into {_lang_name}. "
                        f"Every Chinese character must be translated. Preserve automotive codes like DTC codes, model names, URLs, and units. "
                        f"Output only the translated text, with no explanations and no original text."
                    )},
                    {"role": "user", "content": text},
                ], max_tokens=max_tokens, temperature=0) or text

            def _ensure_target_language(text: str, max_tokens=1200) -> str:
                text = (text or "").strip()
                if not text or _lang_code == "ZH":
                    return text
                return _call_llm([
                    {"role": "system", "content": (
                        f"Rewrite the entire input in {_lang_name} only. Translate every Chinese character and any other non-{_lang_name} prose. "
                        f"Keep DTC codes, vehicle model names, URLs, and technical identifiers unchanged. "
                        f"Do not add new information. Output only the rewritten text."
                    )},
                    {"role": "user", "content": text},
                ], max_tokens=max_tokens, temperature=0) or text

            if not is_multi:
                # ── 单码：完整 5 个章节 ──────────────────────────────────────
                item = code_data[0]
                code = item["code"]
                desc_raw = item["description"] or item["title"]
                # 非中文时翻译 desc
                if _lang_code != "ZH" and desc_raw:
                    desc = _translate_text(desc_raw, max_tokens=80) or desc_raw
                else:
                    desc = desc_raw
                hit = item["hit"]
                ctx = item["ctx"]
                images = item["images"]
                steps_text_raw = item["steps_text"]

                # 如果目标语言不是中文，翻译手册原文步骤和图片 title
                if _lang_code != "ZH":
                    if steps_text_raw:
                        steps_text = _translate_text(steps_text_raw, max_tokens=1000)
                    else:
                        steps_text = steps_text_raw
                    # 翻译图片 title 和 description
                    for img in images:
                        t = img.get("title", "")
                        if t:
                            img["title"] = _translate_text(t, max_tokens=80) or t
                        d = img.get("description", "")
                        if d:
                            img["description"] = _translate_text(d, max_tokens=400) or d
                else:
                    steps_text = steps_text_raw

                def_text = _call_llm([
                    {"role": "system", "content": (
                        f"{_lang_instruction}\n\nYou are a professional automotive repair engineer.\n"
                        f"Vehicle: {vehicle_info} | DTC: {code}({desc})"
                        + (f" | History: {history_info}" if history_info else "") + "\n\n"
                        f"Write the '{_lbl['definition']}' section based on the repair manual content.\n"
                        f"Use the manual as the core reference, and supplement with professional knowledge.\n"
                        f"STRICT FORMAT RULES: Output continuous prose paragraphs only. "
                        f"Do NOT use any markdown. Do NOT use **, ##, -, *, or any special characters for formatting. "
                        f"Do NOT add section titles or headers. Just write plain sentences and paragraphs.\n"
                        + ("" if hit else f"Start with: {_disclaimer}\n")
                    )},
                    {"role": "user", "content": f"Reference:\n{ctx}"},
                ], max_tokens=1000)

                sym_text = _call_llm([
                    {"role": "system", "content": (
                        f"{_lang_instruction}\n\nYou are a professional automotive repair engineer.\n"
                        f"Vehicle: {vehicle_info} | DTC: {code}({desc})"
                        + (f" | History: {history_info}" if history_info else "") + "\n\n"
                        f"Write the '{_lbl['symptoms']}' section based on the repair manual content.\n"
                        f"Use the manual as the core reference, and supplement with professional knowledge.\n"
                        f"STRICT FORMAT RULES: Output continuous prose paragraphs only. "
                        f"Do NOT use any markdown. Do NOT use **, ##, -, *, or any special characters for formatting. "
                        f"Do NOT add section titles or headers. Just write plain sentences and paragraphs."
                    )},
                    {"role": "user", "content": f"Reference:\n{ctx}"},
                ], max_tokens=1000)

                # 后处理：去掉 markdown 格式符号
                def _strip_md_single(text: str) -> str:
                    import re as _re3
                    text = _re3.sub(r'\*\*(.+?)\*\*', r'\1', text)
                    text = _re3.sub(r'\*(.+?)\*', r'\1', text)
                    text = _re3.sub(r'#{1,6}\s+', '', text)
                    text = _re3.sub(r'^\s*[-*]\s+', '', text, flags=_re3.MULTILINE)
                    text = _re3.sub(r'^\s*\d+\.\s+', '', text, flags=_re3.MULTILINE)
                    return text.strip()

                def_text = _ensure_target_language(_strip_md_single(def_text), max_tokens=1200)
                sym_text = _ensure_target_language(_strip_md_single(sym_text), max_tokens=1200)

                doc = {
                    "dtc_header": {"brand": brand, "code": code, "description": desc},
                    "navigation": [
                        {"id": "definition", "label": _lbl["definition"]},
                        {"id": "symptoms",   "label": _lbl["symptoms"]},
                        {"id": "test_steps", "label": _lbl["test_steps"]},
                        {"id": "diagrams",   "label": _lbl["diagrams"]},
                        {"id": "videos",     "label": _lbl["videos"]},
                    ],
                    "sections": [
                        {"id": "definition", "title": _lbl["definition"], "type": "text", "content": def_text},
                        {"id": "symptoms",   "title": _lbl["symptoms"],   "type": "text", "content": sym_text},
                        {"id": "test_steps", "title": _lbl["test_steps"], "type": "text", "content": steps_text},
                        {"id": "diagrams",   "title": _lbl["diagrams"],   "type": "media", "items": images},
                        {"id": "videos",     "title": _lbl["videos"],     "type": "media", "items": _build_video_items(f"{vehicle_info} {code} {_repair_word}")},
                    ]
                }
                yield f"data: {_json.dumps(doc, ensure_ascii=False)}\n\n"

            else:
                # ── 多码：融合分析，输出一个 JSON 对象 ──────────────────────
                combined_ctx = ""
                all_images = []
                for item in code_data:
                    src = "(general)" if not item["hit"] else "(manual)"
                    combined_ctx += f"\n\n--- {item['code']} {src} ---\n{item['ctx']}"
                    for img in item["images"]:
                        if img["url"] not in {i["url"] for i in all_images}:
                            all_images.append(img)

                # 翻译图片 title 和 description
                if _lang_code != "ZH":
                    for img in all_images:
                        t = img.get("title", "")
                        if t:
                            img["title"] = _translate_text(t, max_tokens=80) or t
                        d = img.get("description", "")
                        if d:
                            img["description"] = _translate_text(d, max_tokens=400) or d

                codes_desc = ", ".join(
                    f"{item['code']}({_translate_text(item['description'], max_tokens=80) if _lang_code != 'ZH' and item['description'] else item['description']})"
                    if item["description"] else item["code"]
                    for item in code_data
                )

                # 融合分析 4 个章节
                fusion_prompt = (
                    f"{_lang_instruction}\n\n"
                    f"You are a professional automotive repair engineer.\n"
                    f"Vehicle: {vehicle_info}\n"
                    f"Active DTCs: {active_info}\n"
                    f"{history_info}\n\n"
                    f"The vehicle has multiple active DTCs. Perform a comprehensive integrated analysis.\n"
                    f"Use the repair manual content as the core reference, and supplement with professional knowledge.\n"
                    f"STRICT FORMAT RULES: Output continuous prose paragraphs only. "
                    f"Do NOT use any markdown. Do NOT use **, ##, -, *, numbers with dots, or any special characters for formatting. "
                    f"Do NOT add sub-titles or headers inside sections. Just write plain sentences and paragraphs.\n\n"
                    f"Output EXACTLY four sections using these markers:\n\n"
                    f"[{_ms[0]}]\n"
                    f"Explain each DTC's meaning, systems involved, and whether they are related.\n\n"
                    f"[{_ms[1]}]\n"
                    f"Analyze possible causes for these DTCs appearing simultaneously.\n\n"
                    f"[{_ms[2]}]\n"
                    f"Describe impact on vehicle performance and safety if not addressed.\n\n"
                    f"[{_ms[3]}]\n"
                    f"Provide repair recommendations with priority order and verification methods."
                )
                fusion_text = _call_llm([
                    {"role": "system", "content": fusion_prompt},
                    {"role": "user", "content": f"Reference material:\n{combined_ctx}"},
                ], max_tokens=3000)

                # 按章节标题拆分 LLM 输出
                def _split_section(text, title):
                    import re as _re2
                    pattern = _re2.escape(f"[{title}]")
                    parts = _re2.split(pattern, text, maxsplit=1)
                    if len(parts) > 1:
                        content = parts[1].strip()
                        # 截到下一个章节开始
                        next_sec = _re2.search(r'\[.+?\]', content)
                        if next_sec:
                            content = content[:next_sec.start()].strip()
                        return content
                    return ""

                sec0 = _split_section(fusion_text, _ms[0]) or fusion_text
                sec1 = _split_section(fusion_text, _ms[1])
                sec2 = _split_section(fusion_text, _ms[2])
                sec3 = _split_section(fusion_text, _ms[3])

                # 后处理：去掉 markdown 格式符号
                def _strip_md(text: str) -> str:
                    import re as _re3
                    text = _re3.sub(r'\*\*(.+?)\*\*', r'\1', text)   # **bold**
                    text = _re3.sub(r'\*(.+?)\*', r'\1', text)        # *italic*
                    text = _re3.sub(r'#{1,6}\s+', '', text)            # ## headers
                    text = _re3.sub(r'^\s*[-*]\s+', '', text, flags=_re3.MULTILINE)  # - bullets
                    text = _re3.sub(r'^\s*\d+\.\s+', '', text, flags=_re3.MULTILINE) # 1. lists
                    return text.strip()

                sec0 = _ensure_target_language(_strip_md(sec0), max_tokens=1200)
                sec1 = _ensure_target_language(_strip_md(sec1), max_tokens=1200)
                sec2 = _ensure_target_language(_strip_md(sec2), max_tokens=1200)
                sec3 = _ensure_target_language(_strip_md(sec3), max_tokens=1200)

                content_sections = [
                    {"id": "dtc_explain",  "title": _ms[0], "type": "text", "content": sec0},
                    {"id": "root_cause",   "title": _ms[1], "type": "text", "content": sec1},
                    {"id": "consequences", "title": _ms[2], "type": "text", "content": sec2},
                    {"id": "solution",     "title": _ms[3], "type": "text", "content": sec3},
                ]
                media_sections = [
                    {"id": "diagrams", "title": _lbl["diagrams"], "type": "media", "items": all_images},
                    {"id": "videos",   "title": _lbl["videos"],   "type": "media", "items": _build_video_items(f"{vehicle_info} {' '.join(active_codes)} {_repair_word}")},
                ]

                doc = {
                    "dtc_header": {
                        "brand": brand,
                        "code": ", ".join(active_codes),
                        "description": codes_desc,
                    },
                    "navigation": [
                        {"id": sec["id"], "label": sec["title"]}
                        for sec in content_sections + media_sections
                    ],
                    "sections": content_sections + media_sections,
                }
                yield f"data: {_json.dumps(doc, ensure_ascii=False)}\n\n"

            elapsed_ms = int((time.time() - start_time) * 1000)
            yield f"data: {_json.dumps({'event': 'done', 'elapsed_ms': elapsed_ms}, ensure_ascii=False)}\n\n"

        return StreamingResponse(_json_stream_generate(), media_type="text/event-stream")

    @app.delete("/history/{session_id}")
    def clear_history(session_id: str):
        """清除会话历史"""
        if session_id in session_history:
            del session_history[session_id]
        return JSONResponse({"status": "cleared", "session_id": session_id})

    # 挂载到 /static
    app.mount("/static", StaticFiles(directory=str(static_dir), html=True), name="static")

    workers = 4
    logger.info(f"启动 Orchestrator 服务，限定项目={forced_project or '全部'}")
    uvicorn.run(app, host="0.0.0.0", port=6006)


# --------------------------------------------------------------------------- #
# 入库流程（调用 Agent-1/2/3）
# --------------------------------------------------------------------------- #

def _run_ingest(args):
    """入库流程：依次调用 Agent-1 → Agent-2 → Agent-3"""
    import subprocess

    project = args.project
    resume_flag = "--resume" if args.resume else ""

    print(f"\n{'='*60}")
    print(f"  开始入库流程: {project}")
    print(f"{'='*60}\n")

    # Agent-1: 解析
    print("[Step 1] Agent-1-Parser...")
    cmd = f"python run_agent1.py --project {project} --phase scan_and_parse {resume_flag}"
    result = subprocess.run(cmd, shell=True)
    if result.returncode != 0:
        print(f"[{project}] Agent-1 失败，停止入库")
        return

    # Agent-2: 结构化
    print("\n[Step 2] Agent-2-Structurer...")
    cmd = f"python run_agent2.py --project {project} {resume_flag}"
    result = subprocess.run(cmd, shell=True)
    if result.returncode != 0:
        print(f"[{project}] Agent-2 失败，停止入库")
        return

    # Agent-3: 索引（新项目需要 --refit-bm25）
    print("\n[Step 3] Agent-3-Indexer...")
    cmd = f"python run_agent3.py --project {project} {resume_flag}"
    result = subprocess.run(cmd, shell=True)
    if result.returncode != 0:
        print(f"[{project}] Agent-3 失败，停止入库")
        return

    print(f"\n{'='*60}")
    print(f"  入库完成: {project}")
    print(f"{'='*60}\n")


# --------------------------------------------------------------------------- #
# 进度报告
# --------------------------------------------------------------------------- #

def _run_report(args):
    """显示项目进度"""
    import yaml

    cfg_path = _ROOT / "config" / "projects.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    project_ids = ([args.project] if args.project
                   else list(cfg.get("projects", {}).keys()))

    print("=" * 60)
    print("  项目进度报告")
    print("=" * 60)

    for pid in project_ids:
        display_name = cfg["projects"].get(pid, {}).get("display_name", pid)
        print(f"\n[{pid}] {display_name}")

        # raw_pages
        raw_count = db["raw_pages"].count_documents({"project": pid})
        print(f"  raw_pages: {raw_count}")

        # parent_documents
        parent_count = db["parent_documents"].count_documents({"project": pid})
        child_count = db["child_documents"].count_documents({"project": pid})
        print(f"  parent_documents: {parent_count}")
        print(f"  child_documents: {child_count}")

        # 索引状态
        indexed_count = db["child_documents"].count_documents(
            {"project": pid, "index_status": "indexed"})
        print(f"  已索引: {indexed_count}/{child_count}")

    print()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description="Orchestrator 总指挥")
    ap.add_argument("--mode", required=True, choices=["serve", "ingest", "report"])
    ap.add_argument("--project", help="项目 ID")
    ap.add_argument("--resume", action="store_true", help="断点续跑")
    args = ap.parse_args()

    if args.mode == "serve":
        _run_serve(args)
    elif args.mode == "ingest":
        if not args.project:
            print("--project 必须指定")
            sys.exit(1)
        _run_ingest(args)
    elif args.mode == "report":
        _run_report(args)


if __name__ == "__main__":
    main()