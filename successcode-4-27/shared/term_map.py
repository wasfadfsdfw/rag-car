"""
shared/term_map.py
汽车维修术语扩展表。Agent-3-Indexer 和 Agent-4-Retriever 共用。

expand_terms() 只替换独立出现的缩写（前后不是汉字/字母/数字），
避免误替换（如"CAN总线"里的CAN不替换，因为后面紧跟汉字）。
"""

import re

_TERM_MAP: dict[str, str] = {
    # 控制模块
    "PCM": "PCM（动力总成控制模块）",
    "ECM": "ECM（发动机控制模块）",
    "TCM": "TCM（变速器控制模块）",
    "BCM": "BCM（车身控制模块）",
    "ABS": "ABS（防抱死制动系统）",
    "VSA": "VSA（车辆稳定性辅助系统）",
    "SRS": "SRS（辅助约束系统/安全气囊）",
    "EPS": "EPS（电动助力转向）",
    "TPMS": "TPMS（胎压监测系统）",
    "LKAS": "LKAS（车道保持辅助系统）",
    "ACM": "ACM（主动控制发动机支座）",
    "MICU": "MICU（多路集成控制单元）",
    "IPU": "IPU（智能动力装置）",
    "MME": "MME（电机驱动模块）",
    # 总线/通信
    "CAN": "CAN（控制器局域网络总线）",
    "DLC": "DLC（数据链路连接器）",
    "OBD": "OBD（车载诊断系统）",
    "DTC": "DTC（故障诊断码）",
    # 传感器/执行器
    "MAP": "MAP（进气歧管绝对压力传感器）",
    "MAF": "MAF（质量空气流量传感器）",
    "IAT": "IAT（进气温度传感器）",
    "ECT": "ECT（发动机冷却液温度传感器）",
    "TPS": "TPS（节气门位置传感器）",
    "O2S": "O2S（氧传感器）",
    "HO2S": "HO2S（加热型氧传感器）",
    "EGR": "EGR（废气再循环）",
    "EVAP": "EVAP（燃油蒸发排放控制系统）",
    "VTC": "VTC（可变气门正时控制）",
    "VTEC": "VTEC（可变气门正时和升程电子控制）",
    # 高压/混动
    "HV": "HV（高压）",
    "IPU": "IPU（智能动力装置）",
    "MCU": "MCU（电机控制单元）",
    "IGBT": "IGBT（绝缘栅双极型晶体管）",
    "SOC": "SOC（电池荷电状态）",
}

# 预编译：匹配独立出现的缩写（前后不是字母/数字/汉字）
_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r'(?<![A-Za-z0-9一-鿿])' + re.escape(k) +
                r'(?![A-Za-z0-9一-鿿])'), v)
    for k, v in _TERM_MAP.items()
]


def expand_terms(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text
