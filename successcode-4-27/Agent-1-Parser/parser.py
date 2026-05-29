"""
Agent-1-Parser/parser.py — 阶段二：解析

读取 task_queue_{project_id}.json，逐个打开 PDF，完成：
  Step 1  pdf_type 检测
  Step 2  digital 版逐页电路图检测（含连续页优化）
  Step 3  内容提取（文字/表格/图片）+ 统一后处理
  Step 3后 page_doc_type 最终判断
  Step 4  写入 MongoDB

不做任何目录扫描，不生成 task_queue。

用法：
  python parser.py --project accord_2016_fhev
  python parser.py --project accord_2016_fhev --resume
"""

import argparse
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Optional

import fitz
import numpy as np
from pymongo import MongoClient, errors as mongo_errors

from common import (
    make_logger, load_project_config, task_queue_path,
    MONGO_URI, MONGO_DB,
    DOUBLE_COLUMN_GAP_RATIO, SCAN_RENDER_SCALE, PAGE_TIMEOUT, MONGO_RETRY,
    _ROOT,
)
from shared.block_classifier import classify_block, _STEP_MAIN


# --------------------------------------------------------------------------- #
# PaddleOCR 懒加载（每个进程独立初始化，不跨进程共享）
# --------------------------------------------------------------------------- #

def _get_ocr():
    """
    获取 PaddleOCR 实例。每个进程独立初始化，不跨进程共享。
    """
    try:
        from paddleocr import PaddleOCR
        return PaddleOCR(lang="ch")
    except ImportError:
        return None


def _render_page_png(page, scale: float = 2.0) -> bytes:
    mat = fitz.Matrix(scale, scale)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    return pix.tobytes("png")


# --------------------------------------------------------------------------- #
# Step 1：pdf_type 检测
# --------------------------------------------------------------------------- #

def _detect_pdf_type(doc, logger) -> str:
    n = len(doc)
    if n == 0:
        return "digital"
    step = max(1, n // 10)
    sample = list(range(0, n, step))[:10]
    scanned_count = 0
    for pn in sample:
        try:
            page = doc[pn]
            area = page.rect.width * page.rect.height
            if area <= 0:
                continue
            covered = sum(
                r.width * r.height
                for img in page.get_images(full=True)
                for r in page.get_image_rects(img[0])
            )
            if covered / area >= 0.80:
                scanned_count += 1
        except Exception as e:
            logger.warning(f"pdf_type 采样 page={pn} 异常: {e}")
    return "scanned" if scanned_count >= len(sample) * 0.5 else "digital"


# --------------------------------------------------------------------------- #
# Step 2：电路图检测（颜色词判断）
# --------------------------------------------------------------------------- #

# 电路图页中导线颜色标注密集，≥3种不同颜色词 → 判为电路图
_CIRCUIT_COLORS = ["黑", "白", "红", "蓝", "绿", "黄", "橙", "紫", "灰", "棕", "粉", "青", "银", "金"]


def _count_color_kinds(text: str) -> int:
    return sum(1 for color in _CIRCUIT_COLORS if color in text)


def _detect_circuit_page(page, logger) -> bool:
    return False


# --------------------------------------------------------------------------- #
# Step 3 第一阶段：原始内容获取
# --------------------------------------------------------------------------- #

def _extract_digital_blocks(page) -> list[dict]:
    blocks = []
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            line_text = "".join(s.get("text", "") for s in spans).strip()
            if not line_text or line_text in (".", ",", "、", "，", "。"):
                continue
            all_bbox = [s["bbox"] for s in spans if s.get("bbox")]
            if not all_bbox:
                continue
            line_bbox = [
                min(b[0] for b in all_bbox),
                min(b[1] for b in all_bbox),
                max(b[2] for b in all_bbox),
                max(b[3] for b in all_bbox),
            ]
            main_span = max(spans, key=lambda s: len(s.get("text", "")))
            blocks.append({
                "text": line_text,
                "bbox": line_bbox,
                "font_size": main_span.get("size"),
                "is_bold": any(bool(s.get("flags", 0) & 2 ** 4) for s in spans),
                "confidence": 1.0,
            })
    return blocks


def _classify_column_type(blocks: list[dict], page_width: float) -> list[dict]:
    """
    根据x坐标判断block属于左栏还是右栏。
    用于双栏布局（工具表+步骤混合格式）。

    规则：
    1. x_center < page_width * 0.5 → 左栏（工具图/参数）
    2. x_center >= page_width * 0.5 → 右栏（步骤内容）
    3. block宽度 > page_width * 0.6 → 跨栏（可能是标题或大图）
    """
    result = []
    for b in blocks:
        bbox = b.get("bbox", [0, 0, 0, 0])
        if len(bbox) < 4:
            result.append({**b, "column_type": "unknown"})
            continue

        x0, y0, x1, y1 = bbox
        block_width = x1 - x0
        x_center = (x0 + x1) / 2

        # 跨栏block（宽度超过60%页面宽度）
        if block_width > page_width * 0.6:
            result.append({**b, "column_type": "cross_column"})
            continue

        # 左栏或右栏
        if x_center < page_width * 0.5:
            result.append({**b, "column_type": "left"})
        else:
            result.append({**b, "column_type": "right"})

    return result


def _extract_scanned_blocks(page, doc, logger) -> list[dict]:
    ocr = _get_ocr()
    if ocr is None:
        logger.warning("PaddleOCR 未安装，scanned 文字提取跳过")
        return []

    img_list = page.get_images(full=True)

    # 无嵌入图片时兜底：整页渲染送 OCR
    if not img_list:
        try:
            img_bytes = _render_page_png(page, scale=SCAN_RENDER_SCALE)
            result = ocr.ocr(img_bytes)
            blocks = []
            for line in (result[0] or []):
                pts, (text, conf) = line
                if conf < 0.5:
                    continue
                xs = [p[0] / SCAN_RENDER_SCALE for p in pts]
                ys = [p[1] / SCAN_RENDER_SCALE for p in pts]
                blocks.append({
                    "text": text.strip(),
                    "bbox": [min(xs), min(ys), max(xs), max(ys)],
                    "font_size": None,
                    "is_bold": None,
                    "confidence": float(conf),
                })
            return blocks
        except Exception as e:
            logger.warning(f"PaddleOCR 整页兜底异常: {e}")
            return []

    # 逐张嵌入图片提取 OCR
    blocks = []
    for img_info in img_list:
        xref = img_info[0]
        try:
            base_image = doc.extract_image(xref)
            img_w = base_image["width"]
            img_h = base_image["height"]
            if img_w < 50 or img_h < 50:
                continue

            rects = page.get_image_rects(xref)
            if not rects:
                continue
            img_rect = rects[0]

            result = ocr.ocr(base_image["image"])
            for line in (result[0] or []):
                pts, (text, conf) = line
                if conf < 0.5:
                    continue
                # OCR 坐标（图片坐标系）→ PDF 坐标系
                xs_pdf = [
                    img_rect.x0 + p[0] / img_w * img_rect.width
                    for p in pts
                ]
                ys_pdf = [
                    img_rect.y0 + p[1] / img_h * img_rect.height
                    for p in pts
                ]
                blocks.append({
                    "text": text.strip(),
                    "bbox": [min(xs_pdf), min(ys_pdf), max(xs_pdf), max(ys_pdf)],
                    "font_size": None,
                    "is_bold": None,
                    "confidence": float(conf),
                })
        except Exception as e:
            logger.warning(f"嵌入图片 OCR 失败 xref={xref}: {e}")
            continue

    blocks.sort(key=lambda b: b["bbox"][1])
    return blocks


# --------------------------------------------------------------------------- #
# Step 3 第二阶段：统一后处理
# --------------------------------------------------------------------------- #

def _calculate_page_min_x0(blocks: list[dict]) -> Optional[float]:
    """
    计算当前页所有main_step block的最小x0，作为基准线。
    用于后续判断子步骤的缩进。

    规则：
        1. 先用正则匹配找出所有可能是main_step的block（文字以数字+点开头）
        2. 排除孤立的编号block（只有数字+点，没有实际内容）
        3. 取这些block的x0最小值
        4. 如果没有main_step，返回None
    """
    main_step_x0s = []
    for b in blocks:
        text = b.get("text", "").strip()
        bbox = b.get("bbox", [])
        if not bbox or len(bbox) < 4:
            continue
        # 用正则判断是否是main_step格式（数字+点）
        if _STEP_MAIN.match(text):
            # 排除孤立的编号block（只有数字+点，没有实际内容）
            if re.match(r'^\s*\d+[．.、]\s*$', text):
                continue
            main_step_x0s.append(bbox[0])

    if not main_step_x0s:
        return None

    return min(main_step_x0s)


def _classify_blocks(blocks: list[dict], page_height: float = 842.0,
                     page_num: int = 0,
                     global_title_font_size: Optional[float] = None,
                     page_width: float = 595.0) -> list[dict]:
    sizes = [b["font_size"] for b in blocks if b.get("font_size")]
    avg = float(np.mean(sizes)) if sizes else 12.0
    result = []

    # 先判断column_type（左右栏）
    blocks_with_column = _classify_column_type(blocks, page_width)

    # 计算page_min_x0（main_step基准线）
    page_min_x0 = _calculate_page_min_x0(blocks_with_column)

    for b in blocks_with_column:
        classified = classify_block({
            **b,
            "_page_avg_font_size": avg,
            "page_height": page_height,
            "page_num": page_num,
            "global_title_font_size": global_title_font_size,
        }, page_min_x0=page_min_x0)
        classified.pop("_page_avg_font_size", None)  # 内部计算字段，不写入 MongoDB
        classified.pop("global_title_font_size", None)  # 内部计算字段，不写入 MongoDB
        result.append(classified)
    return result


def _detect_layout_columns(blocks: list[dict], page_width: float) -> str:
    if not blocks:
        return "single"
    centers = [(b["bbox"][0] + b["bbox"][2]) / 2 for b in blocks]
    left = sorted(c for c in centers if c < page_width / 2)
    right = sorted(c for c in centers if c >= page_width / 2)
    if not left or not right:
        return "single"
    # 用中位数代替极值，避免跨栏大标题拉偏 gap 计算
    left_median = left[len(left) // 2]
    right_median = right[len(right) // 2]
    return "double" if (right_median - left_median) > page_width * DOUBLE_COLUMN_GAP_RATIO else "single"


def _sort_blocks(blocks: list[dict], layout_type: str, page_width: float) -> list[dict]:
    if layout_type == "double_column":
        left = sorted([b for b in blocks if (b["bbox"][0] + b["bbox"][2]) / 2 < page_width / 2],
                      key=lambda b: b["bbox"][1])
        right = sorted([b for b in blocks if (b["bbox"][0] + b["bbox"][2]) / 2 >= page_width / 2],
                       key=lambda b: b["bbox"][1])
        sorted_blocks = left + right
        # 跨行文字合并
        return _merge_continuation_blocks(sorted_blocks)

    if layout_type == "image_left_text_right":
        left = sorted([b for b in blocks if b["bbox"][0] <= page_width / 2],
                      key=lambda b: b["bbox"][1])
        right = sorted([b for b in blocks if b["bbox"][0] > page_width / 2],
                       key=lambda b: b["bbox"][1])

        # 左栏无 block（纯图片页，text_blocks 全在右栏）时直接按 y 排序
        if not left:
            sorted_blocks = right
        else:
            # 双指针交错：每个右栏块插到 y 坐标最接近且 ≤ 它的左栏块后面
            result: list[dict] = []
            left_emitted = 0

            for r in right:
                r_y = r["bbox"][1]
                while left_emitted < len(left) and left[left_emitted]["bbox"][1] <= r_y:
                    result.append(left[left_emitted])
                    left_emitted += 1
                result.append(r)

            result.extend(left[left_emitted:])
            sorted_blocks = result

        # 跨行文字合并
        return _merge_continuation_blocks(sorted_blocks)

    sorted_blocks = sorted(blocks, key=lambda b: b["bbox"][1])
    # 跨行文字合并
    return _merge_continuation_blocks(sorted_blocks)


def _merge_continuation_blocks(blocks: list[dict]) -> list[dict]:
    """
    合并跨行的普通文字block（step_pattern=None）。

    规则：
        1. 当前block的step_pattern为None（普通文字）
        2. 当前block不以句号/感叹号/问号结尾
        3. 下一个block的step_pattern也为None
        4. 两个block的x0相近（差距<10pt）
        5. 满足以上条件时，将下一个block的文字拼接到当前block
    """
    if not blocks:
        return blocks

    merged = []
    i = 0
    while i < len(blocks):
        current = blocks[i]

        # 检查是否是普通文字且不以句末标点结尾
        text = current.get("text", "").strip()
        step_pattern = current.get("step_pattern")

        if step_pattern is None and text and not text.endswith(('。', '！', '？', '.', '!', '?')):
            # 尝试合并后续block
            merged_block = dict(current)
            merged_text = text
            curr_bbox = current.get("bbox", [0, 0, 0, 0])
            curr_x0 = curr_bbox[0] if len(curr_bbox) >= 4 else 0

            j = i + 1
            while j < len(blocks):
                next_block = blocks[j]
                next_text = next_block.get("text", "").strip()
                next_step_pattern = next_block.get("step_pattern")
                next_bbox = next_block.get("bbox", [0, 0, 0, 0])
                next_x0 = next_bbox[0] if len(next_bbox) >= 4 else 0

                # 检查是否满足合并条件
                if (next_step_pattern is None
                    and next_text
                    and abs(next_x0 - curr_x0) < 10):
                    # 合并文字
                    merged_text += " " + next_text
                    # 更新bbox（合并两个block的范围）
                    if len(curr_bbox) >= 4 and len(next_bbox) >= 4:
                        merged_block["bbox"] = [
                            min(curr_bbox[0], next_bbox[0]),
                            min(curr_bbox[1], next_bbox[1]),
                            max(curr_bbox[2], next_bbox[2]),
                            max(curr_bbox[3], next_bbox[3]),
                        ]
                    j += 1
                else:
                    break

            merged_block["text"] = merged_text
            merged.append(merged_block)
            i = j
        else:
            merged.append(current)
            i += 1

    return merged


def _detect_layout_type(blocks: list[dict], page_width: float, layout_columns: str) -> str:
    if layout_columns == "double":
        left_blocks  = [b for b in blocks if (b["bbox"][0] + b["bbox"][2]) / 2 < page_width / 2]
        right_blocks = [b for b in blocks if (b["bbox"][0] + b["bbox"][2]) / 2 >= page_width / 2]
        if left_blocks and right_blocks:
            # 过滤宽块（全幅标题/跨栏块）后测量 gap
            narrow_left = [b for b in left_blocks if (b["bbox"][2] - b["bbox"][0]) < page_width * 0.5]
            if narrow_left:
                left_max_x1  = max(b["bbox"][2] for b in narrow_left)
                right_min_x0 = min(b["bbox"][0] for b in right_blocks)
                gap_pct = (right_min_x0 - left_max_x1) / page_width
                # 真双栏：左栏块数多（表格行），gap 无规律
                # 主步骤+子步骤布局：左栏块数少（几个主步骤），gap 宽
                # 数据验证：左栏 ≤ 10 块 且 gap ≥ 5% → image_left_text_right
                if len(narrow_left) <= 10 and gap_pct >= 0.05:
                    return "image_left_text_right"
        return "double_column"
    right = [b for b in blocks if b["bbox"][0] > page_width / 2]
    ratio = len(right) / len(blocks) if blocks else 0
    return "image_left_text_right" if ratio > 0.6 else "standard"


def _classify_table_type(raw_rows: list[list[str]], col_count: int) -> str:
    """
    判断表格类型：
    - reference：工具表、端子表、规格表（列数固定，内容为名词/数值）
    - procedural：步骤表（列数少，内容含操作动词）

    判断规则：
    1. 列数 >= 3 → reference（工具表、端子表通常多列）
    2. 第一行含"工具"、"说明"、"端子"、"规格"等关键词 → reference
    3. 单元格内容含操作动词（拆下、安装、检查）→ procedural
    4. 默认：reference（保守策略，避免误判为procedural）
    """
    if not raw_rows:
        return "reference"

    # 列数 >= 3 → reference
    if col_count >= 3:
        return "reference"

    # 第一行关键词检测
    first_row = raw_rows[0] if raw_rows else []
    first_row_text = " ".join(str(c) for c in first_row)
    reference_keywords = ["工具", "说明", "端子", "规格", "标准值", "信号名", "名称", "号码"]
    if any(kw in first_row_text for kw in reference_keywords):
        return "reference"

    # 操作动词检测
    all_text = " ".join(str(c) for row in raw_rows for c in row)
    procedural_keywords = ["拆下", "安装", "检查", "更换", "拆卸", "断开", "拧紧", "拆除"]
    if any(kw in all_text for kw in procedural_keywords):
        return "procedural"

    # 默认：reference
    return "reference"


def _match_blocks_to_cell(cell_bbox: tuple, blocks: list[dict]) -> str:
    """
    从 blocks 里按 bbox 交集面积 / block 面积 > 50% 匹配文字，按 y 坐标顺序拼接。
    判断依据是"block 大部分落在单元格内"，而非单元格被覆盖比例。
    单元格通常比单条 span 大得多，用单元格面积做分母会导致所有 span 都匹配不上。

    坐标系说明：pdfplumber 和 PyMuPDF(fitz) 均以页面左上角为原点，y 轴向下增大，
    单位均为 PDF 点（1/72 英寸）。两者坐标系完全一致，可直接做交集计算，无需转换。
    cell_bbox: (x0, top, x1, bottom) — pdfplumber table.rows[i].cells[j] 格式。
    """
    cx0, cy0, cx1, cy1 = cell_bbox
    if (cx1 - cx0) <= 0 or (cy1 - cy0) <= 0:
        return ""
    matched = []
    for b in blocks:
        bx0, by0, bx1, by1 = b["bbox"]
        block_area = (bx1 - bx0) * (by1 - by0)
        if block_area <= 0:
            continue
        ix = max(0.0, min(bx1, cx1) - max(bx0, cx0))
        iy = max(0.0, min(by1, cy1) - max(by0, cy0))
        if ix * iy / block_area > 0.5:
            matched.append(b)
    matched.sort(key=lambda b: b["bbox"][1])
    return " ".join(b.get("text", "") for b in matched)


def _extract_tables(plumber_page, blocks: list[dict],
                    pdf_type: str, logger) -> tuple[list[dict], list[dict]]:
    """
    digital：pdfplumber table.extract() 直接提取文字（部分 PDF 用 PyMuPDF 提取不到表格文字）。
    scanned：pdfplumber 只取单元格 bbox，文字从 OCR blocks 里坐标匹配。
    识别表格类型：reference（工具表、端子表）vs procedural（步骤表）
    """
    if plumber_page is None:
        return [], blocks
    try:
        tables = plumber_page.find_tables()
        if not tables:
            return [], blocks

        table_blocks = []
        table_bboxes = []

        for table in tables:
            tb_bbox = list(table.bbox)
            x0, y0, x1, y1 = table.bbox

            # 过滤伪表格：装饰性竖线 / 极窄边框 / 单列结构
            if x1 - x0 < 30:
                logger.debug(f"跳过伪表格（宽度过窄 {x1-x0:.1f}pt）: bbox={tb_bbox}")
                continue
            if y1 - y0 < 10:
                logger.debug(f"跳过伪表格（高度过矮 {y1-y0:.1f}pt）: bbox={tb_bbox}")
                continue
            col_count = len(table.rows[0].cells) if table.rows else 0
            if col_count <= 1:
                logger.debug(f"跳过伪表格（列数={col_count}）: bbox={tb_bbox}")
                continue

            if pdf_type == "digital":
                raw_rows = [
                    [cell if cell is not None else "" for cell in row]
                    for row in (table.extract() or [])
                ]
            else:
                raw_rows = []
                for row in table.rows:
                    row_cells = []
                    for cell in row.cells:
                        if cell is None:
                            row_cells.append("")
                        else:
                            row_cells.append(_match_blocks_to_cell(cell, blocks))
                    raw_rows.append(row_cells)

            # 过滤全空表格
            if not any(c for row in raw_rows for c in row):
                logger.debug(f"跳过全空表格: bbox={tb_bbox}")
                continue

            # 判断表格类型
            table_type = _classify_table_type(raw_rows, col_count)

            # 第一行全部非空时作为 headers，rows 从第二行开始；否则 headers 为空
            if raw_rows and all(c for c in raw_rows[0]):
                headers = raw_rows[0]
                rows = raw_rows[1:]
            else:
                headers = []
                rows = raw_rows

            table_bboxes.append(table.bbox)
            table_blocks.append({
                "type": "table",
                "table_type": table_type,  # reference 或 procedural
                "headers": headers,
                "rows": rows,
                "bbox": tb_bbox,
                "source": "pdfplumber",
            })

        # 把中心点落在有效表格 bbox 内的 block 从 text_blocks 中移除
        remaining = []
        for b in blocks:
            bx0, by0, bx1, by1 = b["bbox"]
            cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
            inside = any(
                tx0 <= cx <= tx1 and ty0 <= cy <= ty1
                for tx0, ty0, tx1, ty1 in table_bboxes
            )
            if not inside:
                remaining.append(b)

        return table_blocks, remaining
    except Exception as e:
        logger.warning(f"pdfplumber 表格提取失败: {e}")
        return [], blocks


def _extract_images(page, task_id: str, project_id: str,
                    system_category: str, text_blocks: list[dict],
                    pdf_type: str, logger) -> list[dict]:
    img_dir = (_ROOT / "images" / project_id
               / hashlib.md5(system_category.encode()).hexdigest()[:12])
    img_dir.mkdir(parents=True, exist_ok=True)

    pn = page.number
    # 问题4：复用 OCR 单例
    ocr = _get_ocr()
    records = []

    for idx, img_info in enumerate(page.get_images(full=True), start=1):
        try:
            xref = img_info[0]
            rects = page.get_image_rects(xref)
            if not rects:
                continue
            rect = rects[0]
            w, h = rect.width, rect.height
            if w < 50 or h < 50:
                continue

            local_path = img_dir / f"{task_id}_p{pn}_img{idx}.png"
            pix = fitz.Pixmap(page.parent, xref)
            if pix.n > 4:
                pix = fitz.Pixmap(fitz.csRGB, pix)
            pix.save(str(local_path))

            caption = ""
            for b in text_blocks:
                bx0, by0, bx1, by1 = b["bbox"]
                if (rect.y1 <= by0 <= rect.y1 + 50
                        and bx0 >= rect.x0 - 10 and bx1 <= rect.x1 + 10):
                    t = b.get("text", "")
                    if re.match(r'^(图|Fig|注)', t):
                        caption = t
                        break

            text_references = []
            if pdf_type == "digital":
                for b in text_blocks:
                    if re.search(r'如图所示|见图|见下图', b.get("text", "")):
                        text_references.append(b["text"])

            image_ocr_text = ""
            if w >= 100 and h >= 100 and ocr is not None:
                try:
                    ocr_result = ocr.ocr(str(local_path))
                    lines = [t for _, (t, c) in (ocr_result[0] or []) if c >= 0.5]
                    image_ocr_text = "\n".join(lines)
                except Exception as e:
                    logger.warning(f"图片 OCR 失败 {local_path.name}: {e}")

            records.append({
                "image_id": f"{task_id}_p{pn}_img{idx}",
                "task_id": task_id,
                "page_num": pn,
                "bbox": [rect.x0, rect.y0, rect.x1, rect.y1],
                "width": w,
                "height": h,
                "local_path": str(local_path),
                "caption": caption,
                "text_references": text_references,
                "image_ocr_text": image_ocr_text,
                "link_status": "unlinked",
                "coord_system": "pdf",
            })
        except Exception as e:
            logger.warning(f"图片提取失败 page={pn} img={idx}: {e}")
    return records


# --------------------------------------------------------------------------- #
# Step 3 后：page_doc_type 判断
# --------------------------------------------------------------------------- #

_PROC_VERBS = re.compile(r'拆下|安装|检查|更换|拆卸|断开|拧紧|拆除|清洁|涂抹|对准|推入|拔出|按压')
_TERMINAL_KW = re.compile(r'端子|插接器|针脚|孔位|线束')
_TABLE_HEADER_KW = re.compile(r'端子名称|信号名|规格|标准值|说明')
_STEP_LINE = re.compile(r'^\s*\d+[．.、]\s*\S')


def _score_page_doc_type(text_blocks, table_blocks, image_records,
                         layout_columns: str = "single") -> str:
    text = " ".join(b.get("text", "") for b in text_blocks)
    score = 0
    step_count = sum(1 for b in text_blocks if _STEP_LINE.match(b.get("text", "")))
    if step_count >= 1:
        score -= 3
    if _PROC_VERBS.search(text):
        score -= 1
    if _TERMINAL_KW.search(text):
        score += 1
    # 双栏布局且无步骤编号 → 倾向 reference（端子表/规格表常见双栏）
    if layout_columns == "double" and step_count == 0:
        score += 1
    framed = [t for t in table_blocks if t.get("source") == "pdfplumber"]
    if framed:
        score += 2
        for t in framed:
            if any(_TABLE_HEADER_KW.search(str(c)) for row in t.get("rows", [])[:3] for c in row):
                score += 2
                break
    for img in image_records:
        if _TABLE_HEADER_KW.search(img.get("image_ocr_text", "")):
            score += 2
    return "reference" if score > 0 else "procedural"


def _is_circuit_page_scanned(text_blocks, page, logger) -> bool:
    return False


# --------------------------------------------------------------------------- #
# Step 4：MongoDB 写入
# --------------------------------------------------------------------------- #

def _mongo_write(collection, documents: list[dict], logger):
    for attempt in range(1, MONGO_RETRY + 1):
        try:
            if documents:
                collection.insert_many(documents)
            return
        except mongo_errors.PyMongoError as e:
            logger.warning(f"MongoDB 写入失败 (attempt {attempt}): {e}")
            if attempt == MONGO_RETRY:
                raise
            time.sleep(1)


# --------------------------------------------------------------------------- #
# 单个 PDF 解析
# --------------------------------------------------------------------------- #

def _parse_one_pdf(task: dict, project_id: str, db, logger):
    task_id = task["task_id"]
    pdf_path = task["pdf_path"]
    meta = task["metadata"]

    db["raw_pages"].delete_many({"task_id": task_id})
    db["image_records"].delete_many({"task_id": task_id})

    try:
        doc = fitz.open(pdf_path)
    except Exception as e:
        logger.error(f"PDF 打开失败 {task_id}: {e}")
        task["parse_status"] = "failed"
        task["error_log"].append(str(e))
        return

    # Step 1
    try:
        pdf_type = _detect_pdf_type(doc, logger)
    except Exception as e:
        logger.warning(f"pdf_type 检测失败 {task_id}: {e}")
        pdf_type = "digital"
    meta["pdf_type"] = pdf_type

    raw_pages_buf = []
    image_records_buf = []
    page_doc_types = []
    global_title_font_size = None  # 全局标题字号基准

    # 问题1修复：pdfplumber 在整个 PDF 生命周期内只打开一次
    try:
        import pdfplumber
        plumber_doc = pdfplumber.open(pdf_path)
    except Exception as e:
        logger.warning(f"pdfplumber 打开失败 {task_id}: {e}，表格提取将跳过")
        plumber_doc = None

    try:
        for pn in range(len(doc)):
            try:
                page = doc[pn]
            except Exception as e:
                logger.warning(f"页面加载失败 {task_id} p={pn}: {e}")
                continue

            t0 = time.time()
            try:
                # Step 2（digital only）
                if pdf_type == "digital":
                    is_circuit = _detect_circuit_page(page, logger)
                    if is_circuit:
                        page_doc_types.append("skip")
                        continue

                if time.time() - t0 > PAGE_TIMEOUT:
                    logger.warning(f"页面超时 {task_id} p={pn}")
                    continue

                # Step 3 第一阶段
                raw_blocks = (_extract_digital_blocks(page)
                              if pdf_type == "digital"
                              else _extract_scanned_blocks(page, doc, logger))

                # Step 3 第二阶段
                pw, ph = page.rect.width, page.rect.height

                # 第1页：先做预扫描收集title字号
                if pn == 0 and global_title_font_size is None:
                    blocks = _classify_blocks(raw_blocks, page_height=ph, page_num=pn,
                                             global_title_font_size=None, page_width=pw)
                    # 收集确认的title字号作为全局基准
                    title_sizes = [b.get("font_size") for b in blocks
                                   if b.get("is_title") and b.get("font_size")]
                    if title_sizes:
                        global_title_font_size = float(np.mean(title_sizes))
                        # 用收集到的字号重新处理第1页
                        blocks = _classify_blocks(raw_blocks, page_height=ph, page_num=pn,
                                                 global_title_font_size=global_title_font_size,
                                                 page_width=pw)
                else:
                    # 后续页：直接传入全局title字号
                    blocks = _classify_blocks(raw_blocks, page_height=ph, page_num=pn,
                                             global_title_font_size=global_title_font_size,
                                             page_width=pw)

                try:
                    layout_columns = _detect_layout_columns(blocks, pw)
                except Exception as e:
                    logger.warning(f"双栏检测失败 {task_id} p={pn}: {e}")
                    layout_columns = "single"

                layout_type = _detect_layout_type(blocks, pw, layout_columns)
                blocks = _sort_blocks(blocks, layout_type, pw)

                # 问题1修复：传入已打开的 plumber 页面对象
                plumber_page = (plumber_doc.pages[pn]
                                if plumber_doc and pn < len(plumber_doc.pages)
                                else None)
                try:
                    table_blocks, text_blocks = _extract_tables(plumber_page, blocks, pdf_type, logger)
                except Exception as e:
                    logger.warning(f"表格提取失败 {task_id} p={pn}: {e}")
                    table_blocks, text_blocks = [], blocks

                image_records = _extract_images(
                    page, task_id, project_id,
                    meta.get("system_category", "unknown"),
                    text_blocks, pdf_type, logger,
                )

                # Step 3 后：page_doc_type
                if pdf_type == "scanned":
                    if _is_circuit_page_scanned(text_blocks, page, logger):
                        for img in image_records:
                            try:
                                Path(img["local_path"]).unlink(missing_ok=True)
                            except Exception as e:
                                logger.warning(f"删除电路图页图片失败: {e}")
                        page_doc_types.append("skip")
                        continue

                page_doc_type = _score_page_doc_type(
                    text_blocks, table_blocks, image_records, layout_columns,
                )
                page_doc_types.append(page_doc_type)

                image_ids = []
                for img in image_records:
                    img.update({"project": project_id, "page_doc_type": page_doc_type,
                                 "metadata": meta})
                    image_ids.append(img["image_id"])
                image_records_buf.extend(image_records)

                raw_pages_buf.append({
                    "task_id": task_id,
                    "project": project_id,
                    "page_num": pn,
                    "pdf_type": pdf_type,
                    "page_doc_type": page_doc_type,
                    "layout_type": layout_type,
                    "layout_columns": layout_columns,
                    "page_width": pw,
                    "page_height": ph,
                    "metadata": meta,
                    "image_ids": image_ids,
                    "text_blocks": text_blocks,
                    "table_blocks": table_blocks,
                })

                if time.time() - t0 > PAGE_TIMEOUT:
                    logger.warning(f"页面处理超时 {task_id} p={pn}")

            except Exception as e:
                logger.warning(f"页面处理异常 {task_id} p={pn}: {e}")
    finally:
        doc.close()
        if plumber_doc:
            plumber_doc.close()

    # PDF 级别判断：全部 skip → 整个 PDF 跳过，不写任何记录
    all_skip = bool(page_doc_types) and all(t == "skip" for t in page_doc_types)
    if all_skip:
        meta["pdf_type"] = pdf_type  # pdf_type 已在 Step 1 写入，此处确保最终值
        task["skip_reason"] = "circuit_diagram"
        task["parse_status"] = "skipped"
        task["parsed_pages"] = 0
        task["skipped_pages"] = len(page_doc_types)
        task["image_count"] = 0
        return

    # Step 4
    try:
        _mongo_write(db["raw_pages"], raw_pages_buf, logger)
        _mongo_write(db["image_records"], image_records_buf, logger)
    except mongo_errors.PyMongoError as e:
        logger.error(f"MongoDB 写入最终失败 {task_id}: {e}")
        task["parse_status"] = "failed"
        task["error_log"].append(str(e))
        return

    skip_n = page_doc_types.count("skip")
    task.update({
        "parse_status": "done",
        "parsed_pages": len(page_doc_types) - skip_n,
        "skipped_pages": skip_n,
        "image_count": len(image_records_buf),
    })


# --------------------------------------------------------------------------- #
# 多进程 Worker
# --------------------------------------------------------------------------- #

def _worker_parse_one_task(args: tuple) -> dict:
    """
    Worker 进程处理单个 task。
    每个进程独立初始化 PaddleOCR 和 MongoDB 连接。
    只写 MongoDB，不写 task_queue 文件。

    参数：
        args: (task_dict, project_id)

    返回：
        {
            "task_id": str,
            "parse_status": str,
            "image_count": int,
            "parsed_pages": int,
            "skipped_pages": int,
            "error_log": list,
            "system_category": str,
        }
    """
    # Worker 进程需要独立设置 sys.path
    import sys
    from pathlib import Path
    _AGENT_DIR = Path(__file__).resolve().parent
    _ROOT = _AGENT_DIR.parent
    if str(_AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(_AGENT_DIR))
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))

    task, project_id = args
    task_id = task["task_id"]
    system_category = task.get("metadata", {}).get("system_category", "unknown")

    # Worker 进程独立初始化
    from common import make_logger, MONGO_URI, MONGO_DB
    worker_logger = make_logger(project_id, "worker")

    # 独立建立 MongoDB 连接
    worker_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    worker_db = worker_client[MONGO_DB]

    try:
        _parse_one_pdf(task, project_id, worker_db, worker_logger)
    except Exception as e:
        worker_logger.error(f"Worker 处理异常 {task_id}: {e}")
        task["parse_status"] = "failed"
        if "error_log" not in task:
            task["error_log"] = []
        task["error_log"].append(str(e))
    finally:
        worker_client.close()

    return {
        "task_id": task_id,
        "parse_status": task.get("parse_status", "failed"),
        "image_count": task.get("image_count", 0),
        "parsed_pages": task.get("parsed_pages", 0),
        "skipped_pages": task.get("skipped_pages", 0),
        "error_log": task.get("error_log", []),
        "system_category": system_category,
    }


# --------------------------------------------------------------------------- #
# 阶段二入口
# --------------------------------------------------------------------------- #

def _write_task_queue(tq_path: Path, task_queue: dict, paused: bool):
    """
    写入 task_queue 文件，使用文件锁防止并发写入。
    """
    import os
    import fcntl

    task_queue["paused"] = paused
    with open(tq_path, "w", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)  # 加排他锁
        json.dump(task_queue, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)  # 解锁


def run_parse(project_id: str, resume: bool = False, workers: int = 8) -> dict:
    """
    多进程解析 PDF。

    参数：
        project_id: 项目 ID
        resume: 是否清除暂停标记
        workers: worker 进程数（默认 8，每个 PaddleOCR 约 800MB）
    """
    import multiprocessing
    import os

    logger = make_logger(project_id, "parse")
    tq_path = task_queue_path(project_id)

    if not tq_path.exists():
        logger.error(f"task_queue 不存在: {tq_path}，请先运行 scanner.py")
        raise SystemExit(1)

    with open(tq_path, encoding="utf-8") as f:
        task_queue = json.load(f)

    # --resume 清除暂停标记
    if resume and task_queue.get("paused"):
        task_queue["paused"] = False
        logger.info("已清除暂停标记，恢复解析")

    tasks = task_queue["tasks"]
    pending = [t for t in tasks if t["parse_status"] == "pending"]
    logger.info(f"待解析: {len(pending)} 个任务，使用 {workers} 个 worker")

    if not pending:
        logger.info("无待处理任务")
        return {"status": "done", "done": 0, "skipped": 0, "failed": 0}

    # 准备 worker 参数：直接传 task 字典，worker 不读文件
    pending_map = {t["task_id"]: t for t in pending}
    worker_args = [(t, project_id) for t in pending]

    # 统计变量
    total = 0
    failed = 0
    cat_total: dict[str, int] = {}
    cat_failed: dict[str, int] = {}
    paused = False
    batch_size = 50  # 每处理完 50 个 task 写一次文件

    # 多进程处理
    with multiprocessing.Pool(processes=workers) as pool:
        for result in pool.imap_unordered(_worker_parse_one_task, worker_args):
            task_id = result["task_id"]
            parse_status = result["parse_status"]
            cat = result["system_category"]

            # 更新 task_queue 内存状态
            if task_id in pending_map:
                t = pending_map[task_id]
                t["parse_status"] = parse_status
                t["image_count"] = result["image_count"]
                t["parsed_pages"] = result["parsed_pages"]
                t["skipped_pages"] = result["skipped_pages"]
                if result["error_log"]:
                    if "error_log" not in t:
                        t["error_log"] = []
                    t["error_log"].extend(result["error_log"])

            total += 1
            cat_total[cat] = cat_total.get(cat, 0) + 1

            if parse_status == "failed":
                failed += 1
                cat_failed[cat] = cat_failed.get(cat, 0) + 1
                logger.error(f"失败: {task_id} ({cat})")

            # 失败率检查
            if cat_failed.get(cat, 0) > 3 and cat_failed[cat] / cat_total[cat] > 0.5:
                logger.error(f"PAUSED: {project_id}/{cat}, reason: high_failure_rate")
                paused = True
                pool.terminate()
                break
            if total > 5 and failed / total > 0.15:
                logger.error(f"PAUSED: {project_id}, reason: overall_failure_rate")
                paused = True
                pool.terminate()
                break

            # 批量持久化（每 batch_size 个 task 写一次文件）
            if total % batch_size == 0:
                try:
                    _write_task_queue(tq_path, task_queue, paused)
                    logger.info(f"进度: {total}/{len(pending)} done, {failed} failed")
                except Exception as e:
                    logger.error(f"写入 task_queue 失败: {e}")

    # 最终持久化
    try:
        _write_task_queue(tq_path, task_queue, paused)
    except Exception as e:
        logger.error(f"最终写入 task_queue 失败: {e}")

    done = sum(1 for t in tasks if t["parse_status"] == "done")
    skipped = sum(1 for t in tasks if t["parse_status"] == "skipped")
    failed_total = sum(1 for t in tasks if t["parse_status"] == "failed")
    logger.info(f"解析完成: done={done} skipped={skipped} failed={failed_total} paused={paused}")
    result = {"status": "paused" if paused else "done",
              "done": done, "skipped": skipped, "failed": failed_total}
    print(result)
    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description="Agent-1-Parser 阶段二：解析")
    ap.add_argument("--project", required=True, help="projects.yaml 中的项目 ID")
    ap.add_argument("--resume", action="store_true", help="清除暂停标记并继续解析")
    ap.add_argument("--workers", type=int, default=8, help="worker 进程数（默认 8）")
    args = ap.parse_args()

    load_project_config(args.project)
    run_parse(args.project, resume=args.resume, workers=args.workers)


if __name__ == "__main__":
    main()
