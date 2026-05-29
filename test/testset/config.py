import os
from dotenv import load_dotenv

load_dotenv()

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB")
SILICONFLOW_API_KEY = os.getenv("SILICONFLOW_API_KEY")

SILICONFLOW_BASE_URL = "https://api.siliconflow.cn/v1"

GENERATOR_MODEL = "deepseek-ai/DeepSeek-V3"
JUDGE_MODEL = "MiniMaxAI/MiniMax-M2.5"

PARENT_MATCH = {
    "doc_type": "procedural",
    "child_count": {"$gte": 10, "$lte": 30},
}
MAX_PARENTS_PER_CATEGORY = 10

DOCS_OUTPUT_PATH = "data/docs.json"
TESTSET_OUTPUT_PATH = "data/testset_v1.csv"
TESTSET_SIZE_PER_DOC = 2
