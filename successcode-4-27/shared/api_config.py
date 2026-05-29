"""
shared/api_config.py
统一 API 配置加载入口。所有 Agent 从此处 import，不直接读 os.getenv。

加载顺序：
  1. 读取 config/api.env（项目根目录）
  2. 环境变量可覆盖 api.env 中的同名配置（用于 CI / 容器部署）
"""

import os
from pathlib import Path

_ENV_PATH = Path(__file__).resolve().parent.parent / "config" / "api.env"


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            # 环境变量已有值时不覆盖（允许外部 override）
            if key and key not in os.environ:
                os.environ[key] = value


_load_env_file(_ENV_PATH)


def _get(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


# --------------------------------------------------------------------------- #
# MongoDB
# --------------------------------------------------------------------------- #
MONGO_URI: str = _get("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB: str = _get("MONGO_DB", "repair_manual")

# --------------------------------------------------------------------------- #
# Zilliz
# --------------------------------------------------------------------------- #
ZILLIZ_URI: str = _get("ZILLIZ_URI", "")
ZILLIZ_TOKEN: str = _get("ZILLIZ_TOKEN", "")
ZILLIZ_COLLECTION: str = _get("ZILLIZ_COLLECTION", "repair_manual_chunks")

# --------------------------------------------------------------------------- #
# 硅基流动通用
# --------------------------------------------------------------------------- #
# 硅基流动通用 base URL，各 Agent 调用时自行拼接具体路径：
# VLM/chat:      {SILICONFLOW_API_URL}/chat/completions
# Embedding:     {SILICONFLOW_API_URL}/embeddings
# Reranker:      {SILICONFLOW_API_URL}/rerank
SILICONFLOW_API_URL: str = _get("SILICONFLOW_API_URL", "https://api.siliconflow.cn/v1")
SILICONFLOW_API_KEY: str = _get("SILICONFLOW_API_KEY", "")

# --------------------------------------------------------------------------- #
# VLM（Agent-1）
# --------------------------------------------------------------------------- #
VLM_MODEL: str = _get("VLM_MODEL", "Qwen/Qwen2-VL-7B-Instruct")
VLM_TIMEOUT: int = int(_get("VLM_TIMEOUT", "10"))

# --------------------------------------------------------------------------- #
# Embedding（Agent-3、4）
# --------------------------------------------------------------------------- #
EMBEDDING_MODEL: str = _get("EMBEDDING_MODEL", "BAAI/bge-m3")
EMBEDDING_DIM: int = int(_get("EMBEDDING_DIM", "1024"))
EMBEDDING_BATCH_SIZE: int = int(_get("EMBEDDING_BATCH_SIZE", "32"))

# --------------------------------------------------------------------------- #
# Reranker（Agent-4）
# --------------------------------------------------------------------------- #
RERANKER_MODEL: str = _get("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")
RERANKER_TIMEOUT: int = int(_get("RERANKER_TIMEOUT", "10"))

# --------------------------------------------------------------------------- #
# 意图识别轻量模型（Orchestrator）
# --------------------------------------------------------------------------- #
INTENT_MODEL: str = _get("INTENT_MODEL", "Qwen/Qwen2.5-7B-Instruct")
INTENT_TIMEOUT: int = int(_get("INTENT_TIMEOUT", "3"))

# --------------------------------------------------------------------------- #
# Agent-1 图形检测阈值
# --------------------------------------------------------------------------- #
SMALL_RECT_AREA_THRESHOLD: float = float(_get("SMALL_RECT_AREA_THRESHOLD", "2000"))
