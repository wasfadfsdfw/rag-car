"""
Agent-1-Parser/common.py
scanner.py 和 parser.py 共用的常量、日志工厂、配置加载。
API 相关配置统一从 shared/api_config.py 读取。
"""

import logging
import sys
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from shared.api_config import MONGO_URI, MONGO_DB  # noqa: E402

# --------------------------------------------------------------------------- #
# Agent-1 内部常量
# --------------------------------------------------------------------------- #
DOUBLE_COLUMN_GAP_RATIO = 0.10
SCAN_RENDER_SCALE = 2.0
PAGE_TIMEOUT = 300
MONGO_RETRY = 3


# --------------------------------------------------------------------------- #
# 日志工厂
# --------------------------------------------------------------------------- #

def make_logger(project_id: str, phase: str) -> logging.Logger:
    log_dir = _ROOT / "logs" / project_id
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"{project_id}.{phase}")
    logger.setLevel(logging.DEBUG)
    if not logger.handlers:
        fh = logging.FileHandler(log_dir / f"agent1_{phase}.log", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        fh.setFormatter(fmt)
        ch.setFormatter(fmt)
        logger.addHandler(fh)
        logger.addHandler(ch)
    return logger


# --------------------------------------------------------------------------- #
# 项目配置加载
# --------------------------------------------------------------------------- #

def load_project_config(project_id: str) -> dict:
    cfg_path = _ROOT / "config" / "projects.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    projects = cfg.get("projects", {})
    if project_id not in projects:
        raise ValueError(f"project_id '{project_id}' 不在 projects.yaml 中")
    return projects[project_id]


def task_queue_path(project_id: str) -> Path:
    return _ROOT / f"task_queue_{project_id}.json"
