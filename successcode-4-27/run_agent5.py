#!/usr/bin/env python3
"""
run_agent5.py — Agent-5-Assembler 入口

单次组装（调试）：
  python run_agent5.py --query "空调压缩机怎么拆卸" --project accord_2016_fhev

FastAPI 服务（含 Agent-4 端到端）：
  python run_agent5.py --serve
  python run_agent5.py --serve --project accord_2016_fhev
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).parent
_A4_DIR = _ROOT / "Agent-4-Retriever"
_A5_DIR = _ROOT / "Agent-5-Assembler"


def _load(agent_dir: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, agent_dir / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    if str(agent_dir) not in sys.path:
        sys.path.insert(0, str(agent_dir))
    spec.loader.exec_module(mod)
    return mod


def _run_query(args):
    a4_common = _load(_A4_DIR, "common")
    retriever = _load(_A4_DIR, "retriever")
    a5_common = _load(_A5_DIR, "common")
    assembler = _load(_A5_DIR, "assembler")

    db = a4_common.connect_mongo()
    zilliz_client, collection_name = a4_common.connect_zilliz()
    logger = a4_common.make_logger("pipeline.cli")

    filters = {}
    if args.project:
        filters["project"] = args.project

    retrieval = retriever.retrieve(
        query=args.query,
        filters=filters,
        top_k=getattr(args, "top_k", 5),
        db=db,
        zilliz_client=zilliz_client,
        collection_name=collection_name,
        logger=logger,
    )

    result = assembler.assemble(
        query=args.query,
        retrieval_result=retrieval,
        db=db,
        logger=logger,
    )

    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


def _run_serve(args):
    try:
        from fastapi import FastAPI, Query
        from fastapi.responses import JSONResponse, StreamingResponse
        import uvicorn
    except ImportError:
        print("请先安装: pip install fastapi uvicorn")
        sys.exit(1)

    a4_common = _load(_A4_DIR, "common")
    retriever = _load(_A4_DIR, "retriever")
    assembler = _load(_A5_DIR, "assembler")

    db = a4_common.connect_mongo()
    zilliz_client, collection_name = a4_common.connect_zilliz()
    logger = a4_common.make_logger("pipeline.api")

    forced_project = args.project if args.project else None

    app = FastAPI(title="RAG Pipeline（Agent-4 + Agent-5）")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/query")
    def query_endpoint(
        query: str = Query(...),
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

        retrieval = retriever.retrieve(
            query=query,
            filters=filters,
            top_k=top_k,
            db=db,
            zilliz_client=zilliz_client,
            collection_name=collection_name,
            logger=logger,
        )
        result = assembler.assemble(
            query=query,
            retrieval_result=retrieval,
            db=db,
            logger=logger,
        )
        return JSONResponse(content=json.loads(json.dumps(result, default=str)))

    @app.get("/query/stream")
    def query_stream_endpoint(
        query: str = Query(...),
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

        def _generate():
            retrieval = retriever.retrieve(
                query=query,
                filters=filters,
                top_k=top_k,
                db=db,
                zilliz_client=zilliz_client,
                collection_name=collection_name,
                logger=logger,
            )
            for chunk in assembler.assemble_stream(
                query=query,
                retrieval_result=retrieval,
                db=db,
                logger=logger,
            ):
                yield f"data: {chunk}\n\n"

        return StreamingResponse(_generate(), media_type="text/event-stream")

    logger.info(f"启动 pipeline 服务，限定项目={forced_project or '全部'}")
    uvicorn.run(app, host="0.0.0.0", port=8005, workers=4)


def main():
    ap = argparse.ArgumentParser(description="Agent-5-Assembler 入口")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--serve", action="store_true", help="启动端到端 FastAPI 服务")
    group.add_argument("--query", help="单次端到端查询（调试用）")

    ap.add_argument("--project", help="限定项目 ID")
    ap.add_argument("--top-k", dest="top_k", type=int, default=5)
    args = ap.parse_args()

    if args.serve:
        _run_serve(args)
    else:
        _run_query(args)


if __name__ == "__main__":
    main()
