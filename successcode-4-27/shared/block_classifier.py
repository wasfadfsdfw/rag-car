"""
shared/block_classifier.py
Agent-1-Parser 和 Agent-2-Structurer 共用的 block 字段分类器。
"""

import re
from typing import Optional


# 步骤编号正则（匹配行首）
_STEP_MAIN = re.compile(r'^\s*\d+[．.、]\s*(\S|$)')  # 1. 或 1、或 1．允许点号后面为空
_STEP_SUB = re.compile(r'^\s*([a-zA-Z]\.|\‐\d+\.)\s*\S')  # a. b. c. 或 ‐1. ‐2.
_STEP_SUB_ONLY = re.compile(r'^\s*\‐\d+\.\s*$')  # 仅破折号数字编号（后续文字在下一个block）
_STEP_MAIN_ONLY = re.compile(r'^\s*\d+[．.、]\s*$')  # 仅数字+点（后续文字在下一个block）
_STEP_SUB_ACTION = re.compile(r'^\s*[（(]\d+[)）]\s*\S')  # (1) （1）
_STEP_BULLET = re.compile(r'^\s*[•·▪◦‣－-]\s*\S')      # 各种 bullet

# 表格辅助信息关键词（需要过滤）
_TABLE_AUX_KW = re.compile(r'^列\d+[:：]|详细信息|说明和注意事项|更换|^\*?\d+$')

# 操作动词（过程类）
_OP_VERBS = re.compile(r'拆下|安装|检查|更换|拆卸|断开|拧紧|拆除|清洁|涂抹|对准|推入|拔出|按压')

# 警告/注意关键词
_WARNING_KW = re.compile(r'^(注意|警告|危险|小心|WARNING|CAUTION|DANGER|NOTE)\s*[：:!！]?')

# 端子/连接器关键词（reference 倾向）
_TERMINAL_KW = re.compile(r'端子|插接器|针脚|孔位|线束|接头|连接器')

# branch 跳转关键词
_BRANCH_GOTO = re.compile(r'转到|跳至|参见|见第|如.*?，转|如.*?，继续')
_BRANCH_TARGET = re.compile(r'第\s*(\d+)\s*步|步骤\s*(\d+)|Step\s*(\d+)', re.IGNORECASE)


def classify_block(block: dict, page_min_x0: Optional[float] = None) -> dict:
    """
    为 block 字典补充分类字段并返回，不修改原始字段。

    输入字段（可选）：text, font_size, is_bold, bbox
    输出补充字段：is_title, step_pattern, is_warning, branch_type, branch_target, degraded_table, is_table_aux

    page_min_x0: 当前页所有main_step block的最小x0，作为基准线用于缩进判断
    """
    text: str = block.get('text', '') or ''
    font_size: Optional[float] = block.get('font_size')
    is_bold: bool = block.get('is_bold', False)
    text_stripped = text.strip()
    bbox = block.get('bbox', [])
    x0 = bbox[0] if bbox and len(bbox) >= 4 else None

    result = dict(block)

    # is_title
    result['is_title'] = _classify_title(text_stripped, font_size, is_bold, block)

    # step_pattern（传入x0和page_min_x0用于缩进判断）
    result['step_pattern'] = _classify_step_pattern(text_stripped, x0, page_min_x0)

    # is_warning
    result['is_warning'] = bool(_WARNING_KW.match(text_stripped))

    # is_table_aux（表格辅助信息）
    result['is_table_aux'] = bool(_TABLE_AUX_KW.match(text_stripped))

    # branch_type / branch_target
    branch_type, branch_target = _classify_branch(text_stripped)
    result['branch_type'] = branch_type
    result['branch_target'] = branch_target

    # 是/否单独一行识别为 yes/no 分支
    if text_stripped in ('是', '否', 'YES', 'NO'):
        result['branch_type'] = 'yes' if text_stripped in ('是', 'YES') else 'no'

    # degraded_table — 由调用方在表格检测时设置，默认 False
    if 'degraded_table' not in result:
        result['degraded_table'] = False

    return result


def _classify_title(text: str, font_size: Optional[float], is_bold: bool,
                    block: dict) -> bool:
    if not text:
        return False

    # 步骤编号模式不算 title（提前排除，避免加粗步骤被误判）
    if _STEP_MAIN.match(text) or _STEP_SUB.match(text):
        return False
    # 纯数字不算 title（步骤编号单独成 block 的情况）
    if text.strip().isdigit():
        return False

    page_num = block.get('page_num')

    # 维修手册PDF：只有第1页有标题，后续页全是步骤内容
    if page_num is not None and page_num > 0:
        return False

    # 第1页：标题在页面顶部（y0 < page_height * 0.15）
    page_height = block.get('page_height', 842.0)
    bbox = block.get('bbox')
    if bbox and len(bbox) >= 4:
        y0 = bbox[1]  # bbox: [x0, y0, x1, y1]
        if y0 > page_height * 0.15:
            return False

    # 有 font_size（digital 模式）
    if font_size is not None:
        page_avg = block.get('_page_avg_font_size')
        if page_avg and font_size >= page_avg * 1.2:
            return True
        if is_bold and len(text) < 30:
            return True

    # scanned 模式（无 font_size）：短文本独占行
    if font_size is None and len(text) < 20:
        return True

    return False


def _classify_step_pattern(text: str, x0: Optional[float] = None,
                           page_min_x0: Optional[float] = None) -> Optional[str]:
    """
    判断步骤模式，支持基于x0缩进的判断。

    参数：
        text: 文本内容
        x0: block的左边界x坐标
        page_min_x0: 当前页所有main_step block的最小x0，作为基准线

    逻辑：
        1. 如果page_min_x0存在且x0 > page_min_x0 + 15，不管文字格式如何，都识别为sub_step
        2. 如果x0在基准线附近（或page_min_x0不存在），用正则判断是main_step还是sub_step
    """
    INDENT_THRESHOLD = 15.0

    # 基于x0缩进判断：如果缩进明显大于基准线，直接判定为sub_step
    if page_min_x0 is not None and x0 is not None:
        if x0 > page_min_x0 + INDENT_THRESHOLD:
            return 'sub_step'

    # 正则匹配判断
    if _STEP_MAIN.match(text):
        return 'main_step'
    if _STEP_SUB.match(text):
        return 'sub_step'
    # 仅破折号数字编号（后续文字在下一个block）
    if _STEP_SUB_ONLY.match(text):
        return 'sub_step'
    # 仅数字+点（后续文字在下一个block）
    if _STEP_MAIN_ONLY.match(text):
        return 'main_step'
    if _STEP_SUB_ACTION.match(text):
        return 'sub_action'
    if _STEP_BULLET.match(text):
        return 'bullet'
    return None


def _classify_branch(text: str):
    if not _BRANCH_GOTO.search(text):
        return None, None
    branch_type = 'conditional' if re.search(r'如果|若|当', text) else 'unconditional'
    m = _BRANCH_TARGET.search(text)
    branch_target = m.group(1) or m.group(2) or m.group(3) if m else None
    return branch_type, branch_target
