"""
Agent-2-Structurer/structurer.py

从 MongoDB raw_pages 和 image_records 读取 Agent-1 解析结果，
生成 parent_documents 和 child_documents，执行图文关联。

用法：
  python structurer.py --project accord_2016_fhev
  python structurer.py --project accord_2016_fhev --resume
"""

import argparse
import math
import re
import sys
from pathlib import Path
from typing import Optional

from pymongo import errors as mongo_errors

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from common import (  # noqa: E402
    make_logger, connect_mongo, mongo_write_with_retry, load_project_config,
)


# --------------------------------------------------------------------------- #
# all_blocks 拼接
# --------------------------------------------------------------------------- #

def _build_all_blocks(raw_pages: list[dict]) -> list[dict]:
    """
    拼接非 skip 页的 text_blocks + table_blocks，补充 page_num 等字段。
    过滤表格辅助信息（is_table_aux=True）。
    合并孤立的步骤编号block（如 ‐2.）和后续文字block。
    顺序已由 Agent-1 写入时确定，直接使用：
      - layout_type="double_column"：左栏→右栏拼接
      - layout_type="image_left_text_right"：双指针交错（主步骤和子步骤按 y 坐标交错）
      - layout_type="standard"：按 y0 升序
    跨页按 page_num 升序。
    """
    all_blocks = []
    for page in sorted(raw_pages, key=lambda p: p["page_num"]):
        if page.get("page_doc_type") == "skip":
            continue
        page_num = page["page_num"]
        page_doc_type = page.get("page_doc_type", "procedural")
        page_width = page.get("page_width", 595.0)
        page_height = page.get("page_height", 842.0)
        layout_columns = page.get("layout_columns", "single")
        layout_type = page.get("layout_type", "standard")

        page_blocks = []
        for b in page.get("text_blocks", []):
            # 过滤表格辅助信息
            if b.get("is_table_aux"):
                continue
            page_blocks.append({**b,
                                 "page_num": page_num,
                                 "page_doc_type": page_doc_type,
                                 "page_width": page_width,
                                 "page_height": page_height,
                                 "layout_columns": layout_columns,
                                 "layout_type": layout_type,
                                 "block_type": "text"})
        for b in page.get("table_blocks", []):
            page_blocks.append({**b,
                                 "page_num": page_num,
                                 "page_doc_type": page_doc_type,
                                 "page_width": page_width,
                                 "page_height": page_height,
                                 "layout_columns": layout_columns,
                                 "layout_type": layout_type,
                                 "block_type": "table"})

        if layout_columns == "single":
            page_blocks.sort(key=lambda b: b.get("bbox", [0, 0])[1] if b.get("bbox") else 0)

        # 合并孤立的步骤编号block和后续文字block
        merged_blocks = _merge_isolated_step_blocks(page_blocks)
        all_blocks.extend(merged_blocks)
    return all_blocks


def _merge_isolated_step_blocks(blocks: list[dict]) -> list[dict]:
    """
    合理合并孤立的步骤编号block和相邻的文字block。
    规则：
    1. 当前block是孤立的步骤编号（step_pattern=sub_step/main_step，文字仅为编号）
    2. 先往前看：如果上一个block是普通文字且y坐标相近（差距<5pt），合并到上一个block
    3. 再往后看：如果下一个block是普通文字且y坐标相近（差距<20pt），合并当前block和下一个block
    """
    if not blocks:
        return blocks

    merged = []
    i = 0
    while i < len(blocks):
        current = blocks[i]

        # 检查是否是孤立的步骤编号
        text = current.get("text", "").strip()
        step_pattern = current.get("step_pattern")
        is_isolated_sub_step = (
            step_pattern == "sub_step"
            and re.match(r'^\s*\‐\d+\.\s*$', text)  # 仅破折号数字编号
        )
        is_isolated_main_step = (
            step_pattern == "main_step"
            and re.match(r'^\s*\d+[．.、]\s*$', text)  # 仅数字+点
        )
        is_isolated_step = is_isolated_sub_step or is_isolated_main_step

        # 尝试合并
        if is_isolated_step:
            curr_bbox = current.get("bbox", [0, 0, 0, 0])

            # 先往前看：检查上一个block（已合并到merged列表中）
            if merged:
                prev_block = merged[-1]
                if prev_block.get("block_type") == "text" and not prev_block.get("step_pattern"):
                    prev_bbox = prev_block.get("bbox", [0, 0, 0, 0])
                    y_diff = abs(curr_bbox[1] - prev_bbox[1])
                    if y_diff < 5:  # y坐标差距<5pt
                        # 合并到上一个block：拼接文字，保留当前block的step_pattern
                        prev_text = prev_block.get("text", "").strip()
                        merged_text = prev_text + " " + text
                        prev_block["text"] = merged_text
                        prev_block["step_pattern"] = step_pattern
                        # 更新bbox（合并两个block的范围）
                        prev_block["bbox"] = [
                            min(prev_bbox[0], curr_bbox[0]),
                            min(prev_bbox[1], curr_bbox[1]),
                            max(prev_bbox[2], curr_bbox[2]),
                            max(prev_bbox[3], curr_bbox[3]),
                        ]
                        i += 1  # 跳过当前block
                        continue

            # 再往后看：检查下一个block
            if i + 1 < len(blocks):
                next_block = blocks[i + 1]
                if next_block.get("block_type") == "text" and not next_block.get("step_pattern"):
                    next_bbox = next_block.get("bbox", [0, 0, 0, 0])
                    y_diff = abs(curr_bbox[1] - next_bbox[1])
                    if y_diff < 20:  # y坐标差距<20pt
                        # 合并：保留step_pattern，拼接文字
                        merged_text = text + " " + next_block.get("text", "").strip()
                        merged_block = dict(current)
                        merged_block["text"] = merged_text
                        # 更新bbox（合并两个block的范围）
                        merged_block["bbox"] = [
                            min(curr_bbox[0], next_bbox[0]),
                            min(curr_bbox[1], next_bbox[1]),
                            max(curr_bbox[2], next_bbox[2]),
                            max(curr_bbox[3], next_bbox[3]),
                        ]
                        merged.append(merged_block)
                        i += 2  # 跳过下一个block
                        continue

        merged.append(current)
        i += 1

    return merged


# --------------------------------------------------------------------------- #
# 章节切分
# --------------------------------------------------------------------------- #

def _detect_sections(raw_pages: list[dict]) -> list[dict]:
    """
    将 raw_pages 按章节分组，返回 sections 列表。
    每个 section 对应一个 parent_document。

    章节边界条件（同时满足）：
      1. 该页第一个有效 text block 是 is_title=True
      2. 该 block 的 y0 < page_height * 0.2（位于页面顶部，是页面级标题）
      3. 当前 section 已有非 skip 页（不是第一页）
    """
    sections: list[dict] = []
    current_pages: list[dict] = []
    current_title = ""

    for page in sorted(raw_pages, key=lambda p: p["page_num"]):
        page_height = page.get("page_height", 842.0)
        is_skip = page.get("page_doc_type") == "skip"

        # 找该页第一个有效 text block
        first_title_block = None
        if not is_skip:
            for b in page.get("text_blocks", []):
                if b.get("text", "").strip() and b.get("is_title"):
                    first_title_block = b
                    break

        # 过滤掉步骤编号格式的 block（不依赖 Agent-1 的 is_title 判断）
        if first_title_block is not None:
            _text = first_title_block["text"].strip()
            if _SECTION_TITLE_RE.match(_text) or _text.isdigit():
                first_title_block = None

        # 判断是否是新章节
        is_new_section = (
            first_title_block is not None
            and any(p.get("page_doc_type") != "skip" for p in current_pages)
            and first_title_block.get("bbox", [0, 0, 0, 0])[1] < page_height * 0.2
            and first_title_block["text"].strip() != current_title
        )

        if is_new_section:
            sections.append({"pages": current_pages, "title": current_title})
            current_pages = []
            current_title = first_title_block["text"].strip()
        elif not current_title and first_title_block:
            current_title = first_title_block["text"].strip()

        current_pages.append(page)

    if current_pages:
        sections.append({"pages": current_pages, "title": current_title})

    # 至少保留一个 section
    return sections if sections else [{"pages": raw_pages, "title": ""}]


# --------------------------------------------------------------------------- #
# parent_document
# --------------------------------------------------------------------------- #

def _build_parent(task_id: str, project_id: str, section_pages: list[dict],
                  task_meta: dict, section_idx: int, section_title: str) -> dict:
    non_skip = [p for p in section_pages if p.get("page_doc_type") != "skip"]
    skip_pages = [p for p in section_pages if p.get("page_doc_type") == "skip"]

    # title：优先用章节切分检测到的标题，其次取第一个 is_title block，最后用文件名
    title = section_title
    if not title:
        for page in sorted(non_skip, key=lambda p: p["page_num"]):
            for b in page.get("text_blocks", []):
                if b.get("is_title"):
                    title = b.get("text", "").strip()
                    break
            if title:
                break
    if not title:
        base = re.sub(r'\.pdf$', '', task_meta.get("file_name", task_id),
                      flags=re.IGNORECASE).strip()
        title = f"{base}" if section_idx == 0 else f"{base} ({section_idx + 1})"

    parent_id = (f"parent_{task_id}" if section_idx == 0
                 else f"parent_{task_id}_sec{section_idx:02d}")

    return {
        "_id": parent_id,
        "task_id": task_id,
        "project": project_id,
        "doc_type": task_meta.get("doc_type", ""),
        "pdf_type": task_meta.get("pdf_type", "digital"),
        "pdf_path": task_meta.get("pdf_path", ""),
        "title": title,
        "section_idx": section_idx,
        "metadata": task_meta,
        "total_pages": len(section_pages),
        "non_skip_pages": len(non_skip),
        "skip_pages": len(skip_pages),
        "child_count": 0,
        "overview_images": [],
        "overview_image_ocr_texts": [],
        "overview_tables": [],  # 新增：没有步骤在上方时，表格挂到这里
    }


# --------------------------------------------------------------------------- #
# 解析器一：procedural
# --------------------------------------------------------------------------- #

def _get_x0(b: dict) -> float:
    bbox = b.get("bbox", [])
    return bbox[0] if bbox else 0.0


def _detect_indent_threshold(blocks: list[dict]) -> float:
    """
    计算顶级步骤的 x0 基准值：取所有 main_step block 的 x0 中位数。
    缩进子步骤的 x0 比基准大 15pt 以上时视为下级。
    """
    step_x0s = [
        _get_x0(b) for b in blocks
        if b.get("step_pattern") == "main_step" and b.get("block_type") == "text"
    ]
    if not step_x0s:
        return 0.0
    step_x0s.sort()
    return step_x0s[len(step_x0s) // 2]


def _parse_procedural_blocks(blocks: list[dict], task_id: str, project_id: str,
                              parent_id: str, task_meta: dict,
                              start_step: int, id_prefix: str = "s") -> tuple[list[dict], list[dict]]:
    """
    将 blocks 按主步骤切分，子步骤（x0 比顶级缩进 ≥ 15pt）挂在父步骤的 sub_steps 列表里。
    过滤左栏block（column_type="left"），只处理右栏和跨栏的步骤内容。
    但如果左栏有main_step，说明步骤在左栏，不过滤左栏。
    表格按y坐标关联到上方最近的步骤。
    返回：(children, overview_tables)
    """
    base_x0 = _detect_indent_threshold(blocks)
    INDENT_THRESHOLD = 15.0

    # 先检查左栏是否有main_step
    has_left_main_step = any(
        b.get("step_pattern") == "main_step" and b.get("column_type") == "left"
        for b in blocks if b.get("block_type") == "text"
    )

    # 分离text_blocks和table_blocks，根据左栏是否有main_step决定是否过滤左栏
    text_blocks = [b for b in blocks
                   if b.get("block_type") == "text"
                   and (has_left_main_step or b.get("column_type") in ("right", "cross_column", None, "unknown"))]
    table_blocks = [b for b in blocks if b.get("block_type") == "table"]

    # 第一遍：切分主步骤组（只处理text_blocks）
    groups: list[list[dict]] = []
    current: list[dict] = []

    for b in text_blocks:
        is_title = b.get("is_title", False)
        step_pattern = b.get("step_pattern")
        is_warning = b.get("is_warning", False)

        if is_warning:
            current.append(b)
            continue

        x0 = _get_x0(b)
        is_main = (
            step_pattern == "main_step"
            and x0 <= base_x0 + INDENT_THRESHOLD
        ) or (is_title and current)

        if is_main:
            if current:
                groups.append(current)
            current = [b]
        else:
            current.append(b)

    if current:
        groups.append(current)
    if not groups:
        groups = [text_blocks]

    # 第二遍：为每个步骤组收集表格
    # 按y坐标把表格分配到对应的步骤组
    groups_with_tables = []
    for i, group in enumerate(groups):
        # 计算该组的y坐标范围
        group_y0 = min(b.get("bbox", [0, 0])[1] for b in group) if group else 0
        next_group_y0 = (groups[i + 1][0].get("bbox", [0, 0])[1]
                         if i + 1 < len(groups) and groups[i + 1] else float("inf"))

        # 收集y坐标在该组范围内的表格
        group_tables = []
        for tb in table_blocks:
            tb_y0 = tb.get("bbox", [0, 0])[1] if tb.get("bbox") else 0
            if group_y0 <= tb_y0 < next_group_y0:
                group_tables.append(tb)

        groups_with_tables.append((group, group_tables))

    # 第三遍：组装child_documents
    children = []
    overview_tables = []  # 没有步骤在上方时，表格挂到parent

    for i, (group, group_tables) in enumerate(groups_with_tables):
        step_num = start_step + i
        text_parts = []
        sub_steps: list[dict] = []   # 子步骤列表
        warnings = []
        branch_yes = ""
        branch_no = ""
        bbox = []
        page_num = None
        in_branch = None

        # 组内区分主步骤文字和子步骤
        for b in group:
            text = b.get("text", "").strip()
            if not text:
                continue
            if b.get("is_warning"):
                warnings.append(text)
                continue

            # UI 按钮标签过滤：极短文本（≤6字）且无任何分类标记
            if (len(text) <= 6
                    and not b.get("step_pattern")
                    and not b.get("is_title")
                    and not b.get("branch_type")):
                continue

            x0 = _get_x0(b)
            is_sub = (
                b.get("step_pattern") is not None
                and x0 > base_x0 + INDENT_THRESHOLD
            )

            if is_sub:
                sub_steps.append({
                    "text": text,
                    "step_pattern": b.get("step_pattern"),
                    "x0": x0,
                })
                if not bbox and b.get("bbox"):
                    bbox = b["bbox"]
                if page_num is None:
                    page_num = b.get("page_num")
                continue

            bt = b.get("branch_type")
            if bt:
                in_branch = bt
            if in_branch == "conditional":
                if not branch_yes:
                    branch_yes = text
                else:
                    branch_no = text
            else:
                text_parts.append(text)

            if not bbox and b.get("bbox"):
                bbox = b["bbox"]
            if page_num is None:
                page_num = b.get("page_num")

        content = " ".join(text_parts)
        if not content.strip() and sub_steps:
            content = " ".join(s.get("text", "") for s in sub_steps)
        if not content and not sub_steps and not group_tables:
            continue

        # 处理表格：如果没有步骤在上方，表格挂到overview_tables
        if i == 0 and not content.strip() and not sub_steps:
            overview_tables.extend(group_tables)
            continue

        child_meta = {
            "page_num": page_num,
            "page_width": group[0].get("page_width") if group else None,
            "page_doc_type": "procedural",
        }
        child_meta.update({k: v for k, v in task_meta.items()
                            if k not in ("pdf_path",)})

        enhanced_context = _build_enhanced_context(task_meta, content)

        # 组装表格数据
        tables_data = []
        for tb in group_tables:
            tables_data.append({
                "headers": tb.get("headers", []),
                "rows": tb.get("rows", []),
                "bbox": tb.get("bbox", []),
                "table_type": tb.get("table_type", "reference"),
            })

        children.append({
            "_id": f"child_{task_id}_{id_prefix}{step_num:04d}",
            "project": project_id,
            "parent_id": parent_id,
            "task_id": task_id,
            "doc_type": "procedural",
            "step_num": step_num,
            "content": content,
            "sub_steps": sub_steps,
            "tables": tables_data,  # 新增：关联的表格
            "warnings": warnings,
            "branch_yes": branch_yes,
            "branch_no": branch_no,
            "enhanced_context": enhanced_context,
            "images": [],
            "image_ocr_texts": [],
            "bbox": bbox,
            "metadata": child_meta,
        })

    return children, overview_tables


# --------------------------------------------------------------------------- #
# 解析器二：reference
# --------------------------------------------------------------------------- #

def _parse_reference_blocks(blocks: list[dict], task_id: str, project_id: str,
                             parent_id: str, task_meta: dict,
                             start_row: int, id_prefix: str = "r") -> list[dict]:
    children = []
    row_num = start_row

    for b in blocks:
        if b.get("block_type") != "table":
            continue

        headers = b.get("headers", [])
        rows = b.get("rows", [])
        bbox = b.get("bbox", [])

        # headers 非空但 rows 为空：单行表格被误提升为 headers，作为一条数据行处理
        if headers and not rows:
            rows = [headers]
            headers = []

        # headers 为空时用列序号补位
        if not headers and rows:
            col_count = len(rows[0]) if rows else 0
            headers = [f"列{i+1}" for i in range(col_count)]

        for row in rows:
            # 跳过全空行
            cells = [c for c in row if c]
            if not cells:
                continue

            # 跳过空列，拼接 content
            non_empty_headers = [h for h, c in zip(headers, row) if c]
            non_empty_cells = [c for c in row if c]

            if non_empty_headers and len(non_empty_headers) == len(non_empty_cells):
                raw_row = dict(zip(non_empty_headers, non_empty_cells))
                content = "  ".join(f"{h}：{c}" for h, c in raw_row.items())
            else:
                raw_row = {}
                content = "  ".join(non_empty_cells)

            is_unused = any("未使用" in str(c) for c in row)

            child_meta = {
                "page_num": b.get("page_num"),
                "page_width": b.get("page_width"),
                "page_doc_type": "reference",
            }
            child_meta.update({k: v for k, v in task_meta.items()
                                if k not in ("pdf_path",)})

            enhanced_context = _build_enhanced_context(task_meta, content)

            children.append({
                "_id": f"child_{task_id}_{id_prefix}{row_num:04d}",
                "project": project_id,
                "parent_id": parent_id,
                "task_id": task_id,
                "doc_type": "reference",
                "step_num": row_num,
                "row_num": row_num,
                "content": content,
                "warnings": [],
                "branch_yes": "",
                "branch_no": "",
                "enhanced_context": enhanced_context,
                "images": [],
                "image_ocr_texts": [],
                "is_unused": is_unused,
                "raw_row": raw_row,
                "bbox": bbox,
                "metadata": child_meta,
            })
            row_num += 1

    # text_blocks 降级：无有效 table child 时，每条 text_block 作为一行
    if not children:
        for b in sorted([b for b in blocks if b.get("block_type") == "text"],
                        key=lambda b: b.get("bbox", [0, 0])[1] if b.get("bbox") else 0):
            text = b.get("text", "").strip()
            if not text:
                continue
            child_meta = {
                "page_num": b.get("page_num"),
                "page_width": b.get("page_width"),
                "page_doc_type": "reference",
            }
            child_meta.update({k: v for k, v in task_meta.items()
                                if k not in ("pdf_path",)})
            children.append({
                "_id": f"child_{task_id}_{id_prefix}{row_num:04d}",
                "project": project_id,
                "parent_id": parent_id,
                "task_id": task_id,
                "doc_type": "reference",
                "step_num": row_num,
                "row_num": row_num,
                "content": text,
                "warnings": [],
                "branch_yes": "",
                "branch_no": "",
                "enhanced_context": _build_enhanced_context(task_meta, text),
                "images": [],
                "image_ocr_texts": [],
                "is_unused": False,
                "raw_row": {},
                "bbox": b.get("bbox", []),
                "metadata": child_meta,
            })
            row_num += 1

    return children


# --------------------------------------------------------------------------- #
# enhanced_context 拼接
# --------------------------------------------------------------------------- #

def _build_enhanced_context(meta: dict, content: str) -> str:
    sys_cat = meta.get("system_category", "")
    chapter_name = meta.get("chapter_name", "")
    component = meta.get("component", "")
    folder = meta.get("doc_type_folder", "")

    if chapter_name:
        parts = [p for p in [sys_cat, chapter_name, content] if p]
    else:
        parts = [p for p in [sys_cat, component, folder, content] if p]
    return " > ".join(parts)


# --------------------------------------------------------------------------- #
# 图文关联
# --------------------------------------------------------------------------- #

def _dist(bbox1: list, bbox2: list) -> float:
    if not bbox1 or not bbox2:
        return float("inf")
    cx1 = (bbox1[0] + bbox1[2]) / 2
    cy1 = (bbox1[1] + bbox1[3]) / 2
    cx2 = (bbox2[0] + bbox2[2]) / 2
    cy2 = (bbox2[1] + bbox2[3]) / 2
    return math.sqrt((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2)


def _link_images(parent: dict, children: list[dict],
                 image_records: list[dict], raw_pages: list[dict]):
    """
    按 Agent-2 CLAUDE.md 规则逐张图片关联 child 或 parent。
    直接修改 children、parent、image_records（in-place）。
    """
    page_map: dict[int, dict] = {p["page_num"]: p for p in raw_pages}
    # child 按 page_num 分组，方便查同页 child
    children_by_page: dict[int, list[dict]] = {}
    for c in children:
        pn = c["metadata"].get("page_num")
        if pn is not None:
            children_by_page.setdefault(pn, []).append(c)

    for img in image_records:
        pn = img.get("page_num")
        img_bbox = img.get("bbox", [])
        local_path = img.get("local_path", "")
        caption = img.get("caption", "")
        ocr_text = img.get("image_ocr_text", "")
        page = page_map.get(pn, {})
        page_height = page.get("page_height", 842.0)
        page_width = page.get("page_width", 595.0)
        layout_type = page.get("layout_type", "standard")
        page_doc_type = page.get("page_doc_type", "procedural")
        same_page_children = children_by_page.get(pn, [])

        linked_child = None

        # procedural 大图前置判断
        if page_doc_type == "procedural" and img_bbox:
            img_h = img_bbox[3] - img_bbox[1]
            img_cy = (img_bbox[1] + img_bbox[3]) / 2
            if img_h > page_height * 0.33 and img_cy < page_height / 2:
                _attach_to_parent(parent, local_path, caption, ocr_text)
                img["link_status"] = "parent_linked"
                continue

        # reference 连接器图逻辑
        if page_doc_type == "reference":
            valid = [c for c in same_page_children if c.get("bbox")]
            if not valid:
                _attach_to_parent(parent, local_path, caption, ocr_text)
                img["link_status"] = "parent_linked"
                continue
            first_img_on_page = not any(c.get("images") for c in valid)
            if first_img_on_page:
                # 第一张图挂该页所有端子行
                for c in same_page_children:
                    _attach_to_child(c, local_path, caption, ocr_text)
                img["link_status"] = "linked"
                continue
            # 后续图找最近端子行
            linked_child = min(valid, key=lambda c: _dist(img_bbox, c["bbox"]))

        # procedural 三级优先级
        if page_doc_type == "procedural" and linked_child is None:
            # 1. 显式引用
            text_refs = img.get("text_references", [])
            if text_refs:
                candidates = [c for c in same_page_children if c.get("bbox")]
                if candidates:
                    linked_child = min(candidates,
                                       key=lambda c: _dist(img_bbox, c["bbox"]))

            # 2. 同页最近
            if linked_child is None:
                candidates = [c for c in same_page_children if c.get("bbox")]
                if candidates:
                    if layout_type == "image_left_text_right" and img_bbox:
                        right_candidates = [c for c in candidates
                                            if c["bbox"][0] > img_bbox[2]]
                        candidates = right_candidates or candidates
                    elif layout_type == "double_column" and img_bbox:
                        img_cx = (img_bbox[0] + img_bbox[2]) / 2
                        if img_cx < page_width / 2:
                            col_candidates = [c for c in candidates
                                              if (c["bbox"][0] + c["bbox"][2]) / 2 < page_width / 2]
                        else:
                            col_candidates = [c for c in candidates
                                              if (c["bbox"][0] + c["bbox"][2]) / 2 >= page_width / 2]
                        candidates = col_candidates or candidates
                    linked_child = min(candidates,
                                       key=lambda c: _dist(img_bbox, c["bbox"]))

            # 3. 跨页关联
            if linked_child is None and pn is not None:
                prev_children = children_by_page.get(pn - 1, [])
                if prev_children:
                    last_child = prev_children[-1]
                    if re.search(r'见下图|如下图|图示如下',
                                 last_child.get("content", "")):
                        linked_child = last_child

        if linked_child is not None:
            _attach_to_child(linked_child, local_path, caption, ocr_text)
            img["link_status"] = "linked"
        else:
            _attach_to_parent(parent, local_path, caption, ocr_text)
            img["link_status"] = "parent_linked"


_PROC_VERBS = re.compile(r'拆下|安装|检查|更换|拆卸|断开|拧紧|拆除|清洁|涂抹|对准|推入|拔出|按压')
_STEP_LINE = re.compile(r'^\s*\d+[．.、]\s*\S')
_SECTION_TITLE_RE = re.compile(r'^\d+[．.、]')


def _has_procedural_content(text_blocks: list[dict]) -> bool:
    """判断 text_blocks 是否含足够的步骤内容，用于 reference 页补充解析。"""
    if len(text_blocks) <= 5:
        return False
    text = " ".join(b.get("text", "") for b in text_blocks)
    has_step = any(_STEP_LINE.match(b.get("text", "")) for b in text_blocks
                   if b.get("block_type") == "text")
    has_verb = bool(_PROC_VERBS.search(text))
    return has_step or has_verb


def _is_valid_table_block(tb: dict) -> bool:
    """过滤假表格：有效行数 > 0、列数 > 1、非全空。"""
    rows = tb.get("rows", [])
    if not rows:
        return False
    col_count = len(rows[0]) if rows else 0
    if col_count <= 1:
        return False
    return any(c for row in rows for c in row)


def _flush_page(page_num: int, page_blocks: list[dict], pages_by_num: dict,
                task_id: str, project_id: str, parent_id: str,
                task_meta: dict, children: list[dict],
                step_counter: list, overview_tables: list[dict],
                last_main_step: list[dict]):
    """将一页的 blocks 统一按 procedural 逻辑处理，表格关联到上方最近的步骤。
    step_counter 用单元素列表传递，以便在函数内修改调用方的计数。
    overview_tables 用列表传递，收集没有步骤在上方时，表格挂到parent。
    last_main_step 用列表传递，跨页保持最后一个main_step的状态，用于处理跨页子步骤。

    跨页子步骤逻辑：
        当前页第一个block的x0 > page_min_x0 + 15，且上一页最后一个main_step还没结束，
        就把这个block挂到上一页的main_step下面作为sub_step。
    """
    if not page_blocks:
        return

    INDENT_THRESHOLD = 15.0

    # 计算当前页的page_min_x0
    page_min_x0 = _detect_indent_threshold(page_blocks)

    # 处理跨页子步骤：当前页第一个block可能是上一页main_step的子步骤
    if last_main_step and last_main_step[0] and page_blocks:
        first_block = page_blocks[0]
        first_x0 = _get_x0(first_block)
        first_step_pattern = first_block.get("step_pattern")

        # 如果第一个block是普通文字或子步骤，且缩进明显大于基准线
        if (first_step_pattern in (None, "sub_step", "sub_action", "bullet")
            and first_x0 > page_min_x0 + INDENT_THRESHOLD
            and first_block.get("block_type") == "text"):

            # 将这个block作为子步骤添加到上一页的main_step
            text = first_block.get("text", "").strip()
            if text:
                last_main_step[0]["sub_steps"].append({
                    "text": text,
                    "step_pattern": first_step_pattern,
                    "x0": first_x0,
                })
                # 从page_blocks中移除这个block，避免重复处理
                page_blocks = page_blocks[1:]

    # 统一处理：所有blocks（text + table）传给 _parse_procedural_blocks
    new_children, page_overview_tables = _parse_procedural_blocks(
        page_blocks, task_id, project_id, parent_id,
        task_meta, step_counter[0])

    step_counter[0] += len(new_children)
    children.extend(new_children)
    overview_tables.extend(page_overview_tables)

    # 更新last_main_step：保存当前页最后一个main_step
    if new_children:
        # 找到最后一个有sub_steps或content的main_step
        for child in reversed(new_children):
            if child.get("sub_steps") or child.get("content"):
                last_main_step[0] = child
                break


def _attach_to_child(child: dict, path: str, caption: str, ocr_text: str):
    child["images"].append({"path": path, "caption": caption})
    if ocr_text:
        child["image_ocr_texts"].append(ocr_text)


def _attach_to_parent(parent: dict, path: str, caption: str, ocr_text: str):
    parent["overview_images"].append({"path": path, "caption": caption})
    if ocr_text:
        parent["overview_image_ocr_texts"].append(ocr_text)


# --------------------------------------------------------------------------- #
# 单个 task 结构化
# --------------------------------------------------------------------------- #

def _structure_one_task(task_id: str, project_id: str, db, logger) -> bool:
    raw_pages = list(db["raw_pages"].find(
        {"task_id": task_id}, {"_id": 0}
    ).sort("page_num", 1))
    if not raw_pages:
        logger.warning(f"{task_id}: raw_pages 为空，跳过")
        return False

    non_skip_pages = [p for p in raw_pages if p.get("page_doc_type") != "skip"]
    if not non_skip_pages:
        logger.warning(f"{task_id}: 全为 skip 页，跳过")
        return False

    image_records = list(db["image_records"].find({"task_id": task_id}, {"_id": 0}))

    first_meta = dict(raw_pages[0].get("metadata", {}))
    first_meta["pdf_path"] = raw_pages[0].get("pdf_path", "")
    first_meta["pdf_type"] = raw_pages[0].get("pdf_type", "digital")

    # 幂等：先删旧数据（所有章节 parent 都以 task_id 为前缀）
    db["parent_documents"].delete_many({"task_id": task_id})
    db["child_documents"].delete_many({"task_id": task_id})

    # 按章节切分
    sections = _detect_sections(raw_pages)

    all_parents: list[dict] = []
    all_children: list[dict] = []
    pages_by_num = {p["page_num"]: p for p in raw_pages}

    global_step = [1]  # 用列表传递，供 _flush_page 修改
    global_row = [1]

    for sec_idx, section in enumerate(sections):
        global_step[0] = 1  # 每个 section 重置
        global_row[0] = 1
        sec_pages = section["pages"]
        sec_title = section["title"]

        parent = _build_parent(task_id, project_id, sec_pages,
                                first_meta, sec_idx, sec_title)
        sec_children: list[dict] = []
        overview_tables: list[dict] = []  # 收集没有步骤在上方时，表格挂到parent
        last_main_step: list[dict] = [{}]  # 跨页保持最后一个main_step的状态

        all_blocks = _build_all_blocks(sec_pages)
        current_page_num = None
        page_blocks: list[dict] = []

        for b in all_blocks:
            pn = b.get("page_num")
            if pn != current_page_num:
                if current_page_num is not None:
                    _flush_page(current_page_num, page_blocks, pages_by_num,
                                task_id, project_id, parent["_id"],
                                first_meta, sec_children,
                                global_step, overview_tables, last_main_step)
                page_blocks = []
                current_page_num = pn
            page_blocks.append(b)
        if current_page_num is not None:
            _flush_page(current_page_num, page_blocks, pages_by_num,
                        task_id, project_id, parent["_id"],
                        first_meta, sec_children,
                        global_step, overview_tables, last_main_step)

        if not sec_children:
            logger.warning(f"{task_id} sec{sec_idx}: 生成 child 数为 0")

        # 把overview_tables写入parent
        parent["overview_tables"] = overview_tables

        # 图文关联（只在当前章节的页面范围内关联）
        sec_image_records = [img for img in image_records
                              if img.get("page_num") in
                              {p["page_num"] for p in sec_pages}]
        _link_images(parent, sec_children, sec_image_records, sec_pages)

        parent["child_count"] = len(sec_children)
        all_parents.append(parent)
        all_children.extend(sec_children)

    # 更新 image_records link_status
    for img in image_records:
        db["image_records"].update_one(
            {"image_id": img["image_id"]},
            {"$set": {"link_status": img.get("link_status", "unlinked")}}
        )

    # 写入 MongoDB
    try:
        if all_parents:
            mongo_write_with_retry(db["parent_documents"], all_parents, logger)
        if all_children:
            mongo_write_with_retry(db["child_documents"], all_children, logger)
    except mongo_errors.PyMongoError as e:
        logger.error(f"{task_id}: MongoDB 写入失败: {e}")
        return False

    logger.info(f"{task_id}: sections={len(sections)} parents={len(all_parents)} "
                f"children={len(all_children)} images={len(image_records)}")
    return True


# --------------------------------------------------------------------------- #
# 多进程 worker（必须在模块顶层，才能被 pickle）
# --------------------------------------------------------------------------- #

def _worker_process(args: tuple) -> bool:
    """
    多进程 worker，每个进程独立连接 MongoDB。
    args: (task_id, project_id)
    """
    task_id, project_id = args
    from common import connect_mongo, make_logger
    worker_db = connect_mongo()
    worker_logger = make_logger(project_id)
    try:
        result = _structure_one_task(task_id, project_id, worker_db, worker_logger)
        worker_db.client.close()
        return result
    except Exception as e:
        worker_logger.error(f"{task_id}: 未预期错误: {e}")
        worker_db.client.close()
        return False


# --------------------------------------------------------------------------- #
# 项目级入口
# --------------------------------------------------------------------------- #

def run_structure(project_id: str, resume: bool = False) -> dict:
    logger = make_logger(project_id)
    db = connect_mongo()

    # 确保索引
    db["child_documents"].create_index([("parent_id", 1), ("step_num", 1)])
    db["child_documents"].create_index([("project", 1), ("index_status", 1)])
    db["parent_documents"].create_index([("task_id", 1)])  # 非唯一，一个task可有多个parent
    db["parent_documents"].create_index([("project", 1)])

    # 读取该项目所有需要处理的 task_id
    all_task_ids = db["raw_pages"].distinct("task_id", {"project": project_id})

    if resume:
        # 只有 parent 存在且该 task 有 children 才算真正完成
        # parent 存在但 children 为 0 视为上次写入失败，需要重跑
        tasks_with_parent = set(
            d["task_id"] for d in
            db["parent_documents"].find({"project": project_id},
                                        {"task_id": 1, "_id": 0})
        )
        tasks_with_children = set(
            d["_id"] for d in
            db["child_documents"].aggregate([
                {"$match": {"project": project_id}},
                {"$group": {"_id": "$task_id"}},
            ])
        )
        done_ids = tasks_with_parent & tasks_with_children
    else:
        done_ids = set()

    all_task_ids = db["raw_pages"].distinct("task_id", {"project": project_id})
    pending = [t for t in all_task_ids if t not in done_ids]
    logger.info(f"待结构化: {len(pending)} 个 task（已完成: {len(done_ids)}）")

    # 多进程并发处理
    import multiprocessing
    cpu_count = multiprocessing.cpu_count()
    workers = min(cpu_count, 16)  # 最多16个worker
    logger.info(f"使用 {workers} 个 worker 并发处理")

    # 准备参数列表
    task_args = [(task_id, project_id) for task_id in pending]

    # 使用Pool并发处理
    with multiprocessing.Pool(processes=workers) as pool:
        results = pool.map(_worker_process, task_args)

    done = sum(1 for r in results if r)
    failed = len(results) - done

    logger.info(f"结构化完成: done={done} failed={failed}")
    result = {"status": "done", "done": done, "failed": failed}
    print(result)
    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description="Agent-2-Structurer")
    ap.add_argument("--project", required=True)
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()
    load_project_config(args.project)
    run_structure(args.project, resume=args.resume)


if __name__ == "__main__":
    main()
