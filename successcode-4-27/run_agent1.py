#!/usr/bin/env python3
"""
run_agent1.py — Agent-1-Parser 入口

单项目：
  python run_agent1.py --project accord_2016_fhev --phase scan
  python run_agent1.py --project accord_2016_fhev --phase parse
  python run_agent1.py --project accord_2016_fhev --phase parse --resume
  python run_agent1.py --project accord_2016_fhev --phase scan_and_parse

全部项目（按 projects.yaml 顺序依次跑完）：
  python run_agent1.py --all --phase scan_and_parse
  python run_agent1.py --all --phase parse --resume

查看所有项目进度：
  python run_agent1.py --report
  python run_agent1.py --report --project accord_2016_fhev
"""

import argparse
import json
import sys
from pathlib import Path

import yaml

_ROOT = Path(__file__).parent
_AGENT_DIR = _ROOT / "Agent-1-Parser"

# 直接 import，不用 importlib 动态加载
if str(_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENT_DIR))
import common
import scanner
import parser


def _all_project_ids() -> list[str]:
    cfg_path = _ROOT / "config" / "projects.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return list(cfg.get("projects", {}).keys())


def _report_project(project_id: str):
    tq_path = _ROOT / f"task_queue_{project_id}.json"
    if not tq_path.exists():
        print(f"  {project_id}: 尚未扫描（task_queue 不存在）")
        return

    with open(tq_path, encoding="utf-8") as f:
        tq = json.load(f)

    tasks = tq.get("tasks", [])
    total = len(tasks)
    if total == 0:
        print(f"  {project_id}: task_queue 为空")
        return

    counts = {"done": 0, "skipped": 0, "failed": 0, "pending": 0}
    parsed_pages = 0
    image_count = 0
    for t in tasks:
        s = t.get("parse_status", "pending")
        counts[s] = counts.get(s, 0) + 1
        parsed_pages += t.get("parsed_pages", 0)
        image_count += t.get("image_count", 0)

    finished = counts["done"] + counts["skipped"] + counts["failed"]
    pct = finished / total * 100
    paused = "  ⚠ 已暂停" if tq.get("paused") else ""

    print(f"\n  [{project_id}]{paused}")
    print(f"    进度:  {finished}/{total} ({pct:.1f}%)")
    print(f"    done={counts['done']}  skipped={counts['skipped']}  "
          f"failed={counts['failed']}  pending={counts['pending']}")
    print(f"    已解析页数: {parsed_pages}  已提取图片: {image_count}")


def _run_project(project_id: str, phase: str, resume: bool) -> bool:
    print(f"\n{'='*60}")
    print(f"  项目: {project_id}  阶段: {phase}")
    print(f"{'='*60}")
    try:
        cfg = common.load_project_config(project_id)
        tq_path = _ROOT / f"task_queue_{project_id}.json"

        # parse 或 scan_and_parse 时，若 task_queue 不存在则先扫描
        need_scan = phase in ("scan", "scan_and_parse") or not tq_path.exists()
        if need_scan:
            scanner.run_scan(project_id, cfg["root_dir"])

        if phase in ("parse", "scan_and_parse"):
            result = parser.run_parse(project_id, resume=resume)
            if result.get("status") == "paused":
                print(f"[{project_id}] 解析因高失败率暂停，跳过，继续下一项目")
                return False
        return True
    except SystemExit as e:
        print(f"[{project_id}] 异常退出: {e}")
        return False
    except Exception as e:
        print(f"[{project_id}] 未预期错误: {e}")
        return False


def main():
    ap = argparse.ArgumentParser(description="Agent-1-Parser 总入口")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--project", help="指定单个项目 ID")
    group.add_argument("--all", action="store_true", help="依次处理 projects.yaml 中所有项目")
    group.add_argument("--report", action="store_true", help="查看所有项目解析进度")
    ap.add_argument("--phase", choices=["scan", "parse", "scan_and_parse"],
                    default="scan_and_parse")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    if args.report:
        project_ids = ([args.project] if args.project
                       else _all_project_ids())
        print("=" * 60)
        print("  解析进度报告")
        print("=" * 60)
        for pid in project_ids:
            _report_project(pid)
        print()
        return

    if args.all:
        project_ids = _all_project_ids()
        print(f"共 {len(project_ids)} 个项目: {project_ids}")
        results = {}
        for pid in project_ids:
            ok = _run_project(pid, args.phase, args.resume)
            results[pid] = "done" if ok else "failed/paused"

        print(f"\n{'='*60}")
        print("全部项目汇总:")
        for pid, status in results.items():
            print(f"  {pid}: {status}")
    else:
        cfg = common.load_project_config(args.project)
        if args.phase in ("scan", "scan_and_parse"):
            scanner.run_scan(args.project, cfg["root_dir"])
        if args.phase in ("parse", "scan_and_parse"):
            parser.run_parse(args.project, resume=args.resume)


if __name__ == "__main__":
    main()
