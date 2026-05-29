#!/usr/bin/env python3
"""
run_agent4.py — Agent-4-Retriever 入口

FastAPI 服务模式：
  python run_agent4.py --serve
  python run_agent4.py --serve --project accord_2016_fhev  # 限定单项目

单次检索（调试）：
  python run_agent4.py --query "前驱动轴拆卸" --project accord_2016_fhev
  python run_agent4.py --query "B1125故障码" --top-k 3
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).parent
_AGENT_DIR = _ROOT / "Agent-4-Retriever"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _AGENT_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    if str(_AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(_AGENT_DIR))
    spec.loader.exec_module(mod)
    return mod


def _run_query(args):
    common = _load("common")
    retriever = _load("retriever")

    db = common.connect_mongo()
    zilliz_client, collection_name = common.connect_zilliz()
    logger = common.make_logger("retriever.cli")

    filters = {}
    if args.project:
        filters["project"] = args.project
    if getattr(args, "doc_type", None):
        filters["doc_type"] = args.doc_type
    if getattr(args, "system_category", None):
        filters["system_category"] = args.system_category

    result = retriever.retrieve(
        query=args.query,
        filters=filters,
        top_k=args.top_k,
        db=db,
        zilliz_client=zilliz_client,
        collection_name=collection_name,
        logger=logger,
    )

    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


def _run_serve(args):
    try:
        from fastapi import FastAPI, Query
        from fastapi.responses import JSONResponse
        import uvicorn
    except ImportError:
        print("请先安装: pip install fastapi uvicorn")
        sys.exit(1)

    common = _load("common")
    retriever = _load("retriever")

    db = common.connect_mongo()
    zilliz_client, collection_name = common.connect_zilliz()
    logger = common.make_logger("retriever.api")

    forced_project = args.project if args.project else None

    app = FastAPI(title="Agent-4-Retriever")

    @app.get("/health")
    def health():
        return {"status": "ok", "bm25_version": retriever._bm25_version}

    @app.get("/retrieve")
    def retrieve_endpoint(
        query: str = Query(..., description="检索 query"),
        project: str = Query(None),
        doc_type: str = Query(None),
        system_category: str = Query(None),
        top_k: int = Query(5, ge=1, le=20),
    ):
        filters = {}
        if forced_project:
            filters["project"] = forced_project
        elif project:
            filters["project"] = project
        if doc_type:
            filters["doc_type"] = doc_type
        if system_category:
            filters["system_category"] = system_category

        result = retriever.retrieve(
            query=query,
            filters=filters,
            top_k=top_k,
            db=db,
            zilliz_client=zilliz_client,
            collection_name=collection_name,
            logger=logger,
        )
        return JSONResponse(content=json.loads(json.dumps(result, default=str)))

    workers = 4
    logger.info(f"启动 Agent-4-Retriever，workers={workers}，限定项目={forced_project or '全部'}")
    uvicorn.run(app, host="0.0.0.0", port=8004, workers=workers)


def main():
    ap = argparse.ArgumentParser(description="Agent-4-Retriever 入口")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--serve", action="store_true", help="启动 FastAPI 服务")
    group.add_argument("--query", help="单次检索（调试用）")

    ap.add_argument("--project", help="限定项目 ID")
    ap.add_argument("--doc-type", dest="doc_type", help="文档类型过滤")
    ap.add_argument("--system-category", dest="system_category", help="系统分类过滤")
    ap.add_argument("--top-k", dest="top_k", type=int, default=5)
    args = ap.parse_args()

    if args.serve:
        _run_serve(args)
    else:
        _run_query(args)


if __name__ == "__main__":
    main()
