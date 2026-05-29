"""
Agent-2-Structurer/common.py
API 配置、日志工厂、MongoDB 连接工具。
"""

import logging
import sys
from pathlib import Path

import yaml
from pymongo import MongoClient, errors as mongo_errors

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from shared.api_config import MONGO_URI, MONGO_DB  # noqa: E402

MONGO_RETRY = 3


def make_logger(project_id: str) -> logging.Logger:
    log_dir = _ROOT / "logs" / project_id
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"{project_id}.structurer")
    logger.setLevel(logging.DEBUG)
    if not logger.handlers:
        fh = logging.FileHandler(log_dir / "agent2_structure.log", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        fh.setFormatter(fmt)
        ch.setFormatter(fmt)
        logger.addHandler(fh)
        logger.addHandler(ch)
    return logger


def connect_mongo():
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    try:
        client.server_info()
    except mongo_errors.PyMongoError as e:
        raise RuntimeError(f"MongoDB 连接失败: {e}")
    return client[MONGO_DB]


def mongo_write_with_retry(collection, documents: list[dict], logger):
    import time
    from pymongo import UpdateOne
    if not documents:
        return
    ops = [
        UpdateOne({"_id": doc["_id"]}, {"$set": doc}, upsert=True)
        for doc in documents
    ]
    for attempt in range(1, MONGO_RETRY + 1):
        try:
            collection.bulk_write(ops, ordered=False)
            return
        except mongo_errors.PyMongoError as e:
            logger.warning(f"MongoDB 写入失败 (attempt {attempt}): {e}")
            if attempt == MONGO_RETRY:
                raise
            time.sleep(1)


def load_project_config(project_id: str) -> dict:
    cfg_path = _ROOT / "config" / "projects.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    projects = cfg.get("projects", {})
    if project_id not in projects:
        raise ValueError(f"project_id '{project_id}' 不在 projects.yaml 中")
    return projects[project_id]


def all_project_ids() -> list[str]:
    cfg_path = _ROOT / "config" / "projects.yaml"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return list(cfg.get("projects", {}).keys())
