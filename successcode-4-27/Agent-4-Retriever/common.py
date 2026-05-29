"""
Agent-4-Retriever/common.py
日志工厂、MongoDB 连接、Zilliz 连接。
"""

import logging
import sys
from pathlib import Path

from pymongo import MongoClient, errors as mongo_errors

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from shared.api_config import MONGO_URI, MONGO_DB  # noqa: E402


def make_logger(name: str = "retriever") -> logging.Logger:
    log_dir = _ROOT / "logs" / "retriever"
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    if not logger.handlers:
        fh = logging.FileHandler(log_dir / "agent4_retriever.log", encoding="utf-8")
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
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000,
                         maxPoolSize=50)
    try:
        client.server_info()
    except mongo_errors.PyMongoError as e:
        raise RuntimeError(f"MongoDB 连接失败: {e}")
    return client[MONGO_DB]


def connect_zilliz():
    from pymilvus import MilvusClient
    from shared.api_config import ZILLIZ_URI, ZILLIZ_TOKEN, ZILLIZ_COLLECTION
    client = MilvusClient(uri=ZILLIZ_URI, token=ZILLIZ_TOKEN)
    return client, ZILLIZ_COLLECTION
