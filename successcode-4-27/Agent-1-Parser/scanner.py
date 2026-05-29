"""
Agent-1-Parser/scanner.py — 阶段一：扫描

递归遍历车型根目录，收集所有 PDF 路径，提取路径元数据，生成 task_queue.json。
不打开任何 PDF 文件。

用法：
  python scanner.py --project accord_2016_fhev
  python scanner.py --project honda_2008_accord
"""

import argparse
import json
import re
from pathlib import Path
from typing import Optional

from common import make_logger, load_project_config, task_queue_path


# --------------------------------------------------------------------------- #
# 路径元数据提取
# --------------------------------------------------------------------------- #

def _extract_path_metadata(pdf_path: Path, root_dir: Path) -> Optional[dict]:
    """
    从路径提取元数据。路径层级 < 2 时返回 None。

    parts[0]    → system_category
    parts[-1]   → file_name
    parts[-2]   → doc_type_folder
    parts[1:-2] → middle_parts → sub_system / component / extra_path
    """
    rel = pdf_path.relative_to(root_dir)
    parts = list(rel.parts)
    if len(parts) < 2:
        return None

    system_category = parts[0]
    file_name = parts[-1]
    doc_type_folder = parts[-2]
    middle_parts = parts[1:-2]

    sub_system = ""
    component = ""
    extra_path = ""
    if len(middle_parts) == 1:
        component = middle_parts[0]
    elif len(middle_parts) == 2:
        sub_system = middle_parts[0]
        component = middle_parts[1]
    elif len(middle_parts) > 2:
        sub_system = middle_parts[0]
        component = middle_parts[-1]
        extra_path = "/".join(middle_parts[1:-1])

    chapter_num = ""
    chapter_name = ""
    m = re.match(r'^(\d+)[\s\-_]?(.+)\.pdf$', file_name, re.IGNORECASE)
    if m:
        chapter_num = m.group(1).zfill(2)
        chapter_name = m.group(2).strip()

    return {
        "system_category": system_category,
        "file_name": file_name,
        "doc_type_folder": doc_type_folder,
        "sub_system": sub_system,
        "component": component,
        "extra_path": extra_path,
        "chapter_num": chapter_num,
        "chapter_name": chapter_name,
        "pdf_type": "pending_detection",
    }


# --------------------------------------------------------------------------- #
# 扫描入口
# --------------------------------------------------------------------------- #

def run_scan(project_id: str, root_dir_str: str) -> dict:
    logger = make_logger(project_id, "scan")
    root_dir = Path(root_dir_str)

    if not root_dir.exists():
        logger.error(f"root_dir 不存在: {root_dir}")
        raise SystemExit(1)

    pdf_files = sorted(
        set(root_dir.rglob("*.pdf")) | set(root_dir.rglob("*.PDF"))
    )
    if not pdf_files:
        logger.error(f"root_dir 下无 PDF 文件: {root_dir}")
        raise SystemExit(1)

    out_path = task_queue_path(project_id)
    if out_path.exists():
        logger.error(f"task_queue 已存在: {out_path}，请手动删除后重新扫描，或用 --resume 直接进入解析阶段")
        raise SystemExit(1)

    tasks = []
    skipped_warnings = 0
    cat_dist: dict[str, int] = {}
    seq = 1

    for pdf_path in pdf_files:
        meta = _extract_path_metadata(pdf_path, root_dir)
        if meta is None:
            logger.warning(f"路径层级 < 2，跳过: {pdf_path}")
            skipped_warnings += 1
            continue

        meta["vehicle_model"] = project_id
        task_id = f"{project_id}_{seq:04d}"
        seq += 1
        cat = meta["system_category"]
        cat_dist[cat] = cat_dist.get(cat, 0) + 1

        tasks.append({
            "task_id": task_id,
            "pdf_path": str(pdf_path),
            "metadata": meta,
            "skip_reason": "",
            "parse_status": "pending",
            "structure_status": "pending",
            "index_status": "pending",
            "error_log": [],
        })

    task_queue = {"project_id": project_id, "tasks": tasks}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(task_queue, f, ensure_ascii=False, indent=2)

    import time
    logger.info(f"扫描时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info(f"根目录: {root_dir}")
    logger.info(f"PDF 总数: {len(tasks)}，跳过（层级不足）: {skipped_warnings}")
    logger.info(f"system_category 分布: {cat_dist}")

    result = {"status": "done", "total": len(tasks), "output_path": str(out_path)}
    print(result)
    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description="Agent-1-Parser 阶段一：扫描")
    ap.add_argument("--project", required=True, help="projects.yaml 中的项目 ID")
    args = ap.parse_args()

    cfg = load_project_config(args.project)
    run_scan(args.project, cfg["root_dir"])


if __name__ == "__main__":
    main()
