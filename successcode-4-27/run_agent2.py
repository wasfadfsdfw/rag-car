#!/usr/bin/env python3
"""
run_agent2.py — Agent-2-Structurer 入口

单项目：
  python run_agent2.py --project accord_2016_fhev
  python run_agent2.py --project accord_2016_fhev --resume

全部项目：
  python run_agent2.py --all
  python run_agent2.py --all --resume

查看进度：
  python run_agent2.py --report
  python run_agent2.py --report --project accord_2016_fhev
"""

import argparse
import sys
from pathlib import Path

import yaml

_ROOT = Path(__file__).parent
_AGENT_DIR = _ROOT / "Agent-2-Structurer"

# 直接 import，不用 importlib 动态加载
if str(_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENT_DIR))
import common
import structurer


def _all_project_ids() -> list[str]:
    cfg_path = _ROOT / "config" / "projects.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return list(cfg.get("projects", {}).keys())


def _report_project(project_id: str, db):
    total = db["raw_pages"].distinct("task_id", {"project": project_id})
    done = db["parent_documents"].count_documents({"project": project_id})
    children = db["child_documents"].count_documents({"project": project_id})
    pct = done / len(total) * 100 if total else 0
    print(f"\n  [{project_id}]")
    print(f"    进度:  {done}/{len(total)} ({pct:.1f}%)")
    print(f"    child_documents: {children}")


def main():
    ap = argparse.ArgumentParser(description="Agent-2-Structurer 入口")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--project", help="指定单个项目 ID")
    group.add_argument("--all", action="store_true")
    group.add_argument("--report", action="store_true")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    if args.report:
        db = common.connect_mongo()
        ids = ([args.project] if hasattr(args, "project") and args.project
               else _all_project_ids())
        print("=" * 60)
        print("  结构化进度报告")
        print("=" * 60)
        for pid in ids:
            _report_project(pid, db)
        print()
        return

    if args.all:
        project_ids = _all_project_ids()
        print(f"共 {len(project_ids)} 个项目: {project_ids}")
        results = {}
        for pid in project_ids:
            print(f"\n{'='*60}\n  项目: {pid}\n{'='*60}")
            try:
                common.load_project_config(pid)
                result = structurer.run_structure(pid, resume=args.resume)
                results[pid] = "done" if result.get("failed", 0) == 0 else "partial"
            except Exception as e:
                print(f"[{pid}] 错误: {e}")
                results[pid] = "failed"
        print(f"\n{'='*60}\n全部项目汇总:")
        for pid, status in results.items():
            print(f"  {pid}: {status}")
    else:
        common.load_project_config(args.project)
        structurer.run_structure(args.project, resume=args.resume)


if __name__ == "__main__":
    main()
