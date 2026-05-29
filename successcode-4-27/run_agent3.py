#!/usr/bin/env python3
"""
run_agent3.py — Agent-3-Indexer 入口

单项目：
  python run_agent3.py --project accord_2016_fhev
  python run_agent3.py --project accord_2016_fhev --resume

全部项目：
  python run_agent3.py --all
  python run_agent3.py --all --resume

全量重算 BM25（新项目入库后必须执行）：
  python run_agent3.py --refit-bm25

查看进度：
  python run_agent3.py --report
  python run_agent3.py --report --project accord_2016_fhev
"""

import argparse
import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).parent
_AGENT_DIR = _ROOT / "Agent-3-Indexer"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        name, _AGENT_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    if str(_AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(_AGENT_DIR))
    spec.loader.exec_module(mod)
    return mod


def _report_project(project_id: str, db, zilliz_client, collection_name: str):
    total = db["child_documents"].count_documents({"project": project_id})
    done = db["child_documents"].count_documents(
        {"project": project_id, "index_status": "done"})
    pending = db["child_documents"].count_documents(
        {"project": project_id, "index_status": {"$ne": "done"}})
    pct = done / total * 100 if total else 0

    try:
        z_res = zilliz_client.query(
            collection_name=collection_name,
            filter=f'project == "{project_id}"',
            output_fields=["count(*)"],
        )
        z_count = z_res[0].get("count(*)", 0) if z_res else 0
    except Exception:
        z_count = "N/A"

    print(f"\n  [{project_id}]")
    print(f"    进度:  {done}/{total} ({pct:.1f}%)")
    print(f"    待处理: {pending}  Zilliz 已入库: {z_count}")


def main():
    ap = argparse.ArgumentParser(description="Agent-3-Indexer 入口")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--project", help="指定单个项目 ID")
    group.add_argument("--all", action="store_true", help="依次处理所有项目")
    group.add_argument("--refit-bm25", action="store_true",
                       help="全量重算 BM25 并重置所有 index_status，然后全量重新向量化")
    group.add_argument("--report", action="store_true", help="查看向量化进度")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    common = _load("common")
    indexer = _load("indexer")

    if args.refit_bm25:
        import logging
        logger = logging.getLogger("refit_bm25")
        logger.setLevel(logging.INFO)
        logger.addHandler(logging.StreamHandler())
        version = indexer.run_refit_bm25(logger)
        print(f"\nBM25 v{version} 已生成，所有 index_status 已重置。")
        print("请运行: python run_agent3.py --all 进行全量重新向量化。")
        return

    if args.report:
        db = common.connect_mongo()
        zilliz_client, collection_name = common.connect_zilliz()
        project_ids = (
            [args.project] if hasattr(args, "project") and args.project
            else common.all_project_ids()
        )
        print("=" * 60)
        print("  向量化进度报告")
        print("=" * 60)
        for pid in project_ids:
            _report_project(pid, db, zilliz_client, collection_name)
        print()
        return

    if args.all:
        project_ids = common.all_project_ids()
        print(f"共 {len(project_ids)} 个项目: {project_ids}")
        results = {}
        for pid in project_ids:
            print(f"\n{'='*60}\n  项目: {pid}\n{'='*60}")
            try:
                common.load_project_config(pid)
                result = indexer.run_index(pid, resume=args.resume)
                results[pid] = "done" if result.get("failed", 0) == 0 else "partial"
            except Exception as e:
                print(f"[{pid}] 错误: {e}")
                results[pid] = "failed"
        print(f"\n{'='*60}\n全部项目汇总:")
        for pid, status in results.items():
            print(f"  {pid}: {status}")
    else:
        common.load_project_config(args.project)
        indexer.run_index(args.project, resume=args.resume)


if __name__ == "__main__":
    main()
