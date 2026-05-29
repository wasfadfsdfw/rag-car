"""
model_server.py — 本地模型服务

统一暴露以下接口（与硅基流动 API 格式兼容）：
  POST /v1/embeddings        — BGE-M3 向量化
  POST /v1/rerank            — BGE-reranker-v2-m3 精排
  POST /v1/chat/completions  — Qwen2.5-7B（query改写 / 生成回答）
  POST /v1/vlm/completions   — Qwen2-VL-7B（电路图检测，仅 Agent-1 调用）
  POST /v1/classify          — BERT zero-shot 分类（意图识别）

启动：
  python model_server.py
  python model_server.py --port 8100 --no-vlm   # 不加载 VLM，节省显存
"""

import argparse
import time
import logging
from pathlib import Path
from typing import Optional

import torch
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("model_server")

# --------------------------------------------------------------------------- #
# 显存估算（bfloat16）
# BGE-M3:              ~0.5 GB
# BGE-reranker-v2-m3:  ~0.5 GB
# Qwen2.5-7B:          ~15 GB
# Qwen2-VL-7B:         ~15 GB
# BERT zero-shot:      ~0.5 GB
# 合计：~31 GB，RTX 5090 32GB 可以跑，VLM 用 --no-vlm 可省 15 GB
# --------------------------------------------------------------------------- #

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
logger.info(f"使用设备: {DEVICE}")

# --------------------------------------------------------------------------- #
# 全局模型（启动时加载）
# --------------------------------------------------------------------------- #

_embed_model = None
_rerank_model = None
_llm_tokenizer = None
_llm_model = None
_vlm_processor = None
_vlm_model = None
_classifier = None  # zero-shot 分类器


def _load_embedding(model_name: str = "/root/autodl-tmp/cache/modelscope/Xorbits/bge-m3"):
    global _embed_model
    logger.info(f"加载 Embedding 模型: {model_name}")
    from FlagEmbedding import FlagModel
    _embed_model = FlagModel(model_name,
                             query_instruction_for_retrieval="",
                             use_fp16=True)
    logger.info("Embedding 模型加载完成")


def _load_reranker(model_name: str = "/root/autodl-tmp/cache/modelscope/BAAI/bge-reranker-v2-m3"):
    global _rerank_model
    logger.info(f"加载 Reranker 模型: {model_name}")
    from sentence_transformers import CrossEncoder
    _rerank_model = CrossEncoder(model_name, max_length=512, local_files_only=True)
    logger.info("Reranker 模型加载完成")


def _load_llm(model_name: str = "/root/autodl-tmp/cache/modelscope/Qwen/Qwen2.5-7B-Instruct"):
    global _llm_tokenizer, _llm_model
    logger.info(f"加载 LLM: {model_name}")
    from transformers import AutoTokenizer, AutoModelForCausalLM
    _llm_tokenizer = AutoTokenizer.from_pretrained(model_name, trust_remote_code=True)
    _llm_model = AutoModelForCausalLM.from_pretrained(
        model_name,
        torch_dtype=torch.bfloat16,
        device_map="auto",
        trust_remote_code=True,
    )
    _llm_model.eval()
    logger.info("LLM 加载完成")


def _load_vlm(model_name: str = "/root/autodl-tmp/cache/modelscope/Qwen/Qwen2-VL-7B-Instruct"):
    global _vlm_processor, _vlm_model
    logger.info(f"加载 VLM: {model_name}")
    from transformers import AutoProcessor, Qwen2VLForConditionalGeneration
    _vlm_processor = AutoProcessor.from_pretrained(model_name, trust_remote_code=True)
    _vlm_model = Qwen2VLForConditionalGeneration.from_pretrained(
        model_name,
        torch_dtype=torch.bfloat16,
        device_map="auto",
        trust_remote_code=True,
    )
    _vlm_model.eval()
    logger.info("VLM 加载完成")


def _load_classifier(model_name: str = "/root/autodl-tmp/cache/huggingface/hfl/chinese-roberta-wwm-ext"):
    """
    加载 zero-shot 分类器（用于意图识别）。
    使用 transformers pipeline，无需微调。
    """
    global _classifier
    logger.info(f"加载 Zero-shot 分类器: {model_name}")
    from transformers import pipeline
    _classifier = pipeline(
        "zero-shot-classification",
        model=model_name,
        device=0 if DEVICE == "cuda" else -1,
        local_files_only=True,
    )
    logger.info("Zero-shot 分类器加载完成")


# --------------------------------------------------------------------------- #
# FastAPI
# --------------------------------------------------------------------------- #

app = FastAPI(title="本地模型服务")


# --- 请求/响应结构 ---

class EmbedRequest(BaseModel):
    model: str = "BAAI/bge-m3"
    input: list[str]
    encoding_format: str = "float"


class RerankRequest(BaseModel):
    model: str = "BAAI/bge-reranker-v2-m3"
    query: str
    documents: list[str]
    top_n: Optional[int] = None
    return_documents: bool = False


class ChatMessage(BaseModel):
    role: str
    content: object  # str 或 list（多模态）


class ChatRequest(BaseModel):
    model: str
    messages: list[ChatMessage]
    max_tokens: int = 512
    temperature: float = 0.1
    stream: bool = False


class ClassifyRequest(BaseModel):
    text: str
    labels: list[str] = ["汽车维修相关", "无关"]
    multi_label: bool = False


# --- Embedding ---

@app.post("/v1/embeddings")
def embeddings(req: EmbedRequest):
    if _embed_model is None:
        raise HTTPException(503, "Embedding 模型未加载")
    t0 = time.time()
    vecs = _embed_model.encode(req.input).tolist()
    logger.debug(f"Embedding {len(req.input)} 条，耗时 {time.time()-t0:.2f}s")
    return {
        "object": "list",
        "data": [{"object": "embedding", "index": i, "embedding": v}
                 for i, v in enumerate(vecs)],
        "model": req.model,
    }


# --- Rerank ---

@app.post("/v1/rerank")
def rerank(req: RerankRequest):
    if _rerank_model is None:
        raise HTTPException(503, "Reranker 模型未加载")
    t0 = time.time()
    pairs = [[req.query, doc] for doc in req.documents]
    scores = _rerank_model.predict(pairs)
    if not isinstance(scores, list):
        scores = scores.tolist()
    top_n = req.top_n or len(scores)
    indexed = sorted(enumerate(scores), key=lambda x: -x[1])[:top_n]
    results = []
    for rank, (idx, score) in enumerate(indexed):
        item = {"index": idx, "relevance_score": float(score)}
        if req.return_documents:
            item["document"] = req.documents[idx]
        results.append(item)
    logger.debug(f"Rerank {len(pairs)} 对，耗时 {time.time()-t0:.2f}s")
    return {"results": results, "model": req.model}


# --- Chat / 意图识别 / query改写 / 流式生成 ---

@app.post("/v1/chat/completions")
def chat(req: ChatRequest):
    if _vlm_model is not None and _is_multimodal(req.messages):
        return _vlm_chat(req)
    if _llm_model is None:
        raise HTTPException(503, "LLM 未加载")

    if req.stream:
        return _chat_stream(req)

    t0 = time.time()
    messages = [{"role": m.role, "content": m.content} for m in req.messages]
    text = _llm_tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True)
    inputs = _llm_tokenizer(text, return_tensors="pt").to(DEVICE)
    with torch.no_grad():
        out = _llm_model.generate(
            **inputs,
            max_new_tokens=req.max_tokens,
            temperature=req.temperature,
            do_sample=req.temperature > 0,
            pad_token_id=_llm_tokenizer.eos_token_id,
        )
    reply = _llm_tokenizer.decode(
        out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True)
    logger.debug(f"Chat 耗时 {time.time()-t0:.2f}s，回复: {reply[:80]}")
    return {
        "id": "local-0",
        "object": "chat.completion",
        "model": req.model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": reply},
                     "finish_reason": "stop"}],
    }


def _chat_stream(req: ChatRequest):
    """流式生成，返回 SSE 格式（与 OpenAI 兼容）。"""
    from fastapi.responses import StreamingResponse
    import json as _json

    messages = [{"role": m.role, "content": m.content} for m in req.messages]
    text = _llm_tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True)
    inputs = _llm_tokenizer(text, return_tensors="pt").to(DEVICE)

    def _generate():
        from transformers import TextIteratorStreamer
        from threading import Thread

        streamer = TextIteratorStreamer(
            _llm_tokenizer, skip_prompt=True, skip_special_tokens=True)

        generation_kwargs = {
            **inputs,
            "max_new_tokens": req.max_tokens,
            "temperature": req.temperature,
            "do_sample": req.temperature > 0,
            "pad_token_id": _llm_tokenizer.eos_token_id,
            "streamer": streamer,
        }

        thread = Thread(target=_llm_model.generate, kwargs=generation_kwargs)
        thread.start()

        for token in streamer:
            chunk = {
                "id": "local-stream-0",
                "object": "chat.completion.chunk",
                "model": req.model,
                "choices": [{"index": 0,
                              "delta": {"content": token},
                              "finish_reason": None}],
            }
            yield f"data: {_json.dumps(chunk, ensure_ascii=False)}\n\n"

        # 结束标记
        final = {
            "id": "local-stream-0",
            "object": "chat.completion.chunk",
            "model": req.model,
            "choices": [{"index": 0,
                          "delta": {},
                          "finish_reason": "stop"}],
        }
        yield f"data: {_json.dumps(final, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

        thread.join()

    return StreamingResponse(_generate(), media_type="text/event-stream")


# --- VLM（电路图检测，仅 Agent-1 调用）---

@app.post("/v1/vlm/completions")
def vlm_completions(req: ChatRequest):
    if _vlm_model is None:
        raise HTTPException(503, "VLM 未加载（启动时使用了 --no-vlm）")
    return _vlm_chat(req)


def _is_multimodal(messages: list[ChatMessage]) -> bool:
    for m in messages:
        if isinstance(m.content, list):
            for part in m.content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    return True
    return False


def _vlm_chat(req: ChatRequest):
    from transformers import AutoProcessor
    from qwen_vl_utils import process_vision_info
    t0 = time.time()
    messages = [{"role": m.role, "content": m.content} for m in req.messages]
    text = _vlm_processor.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True)
    image_inputs, video_inputs = process_vision_info(messages)
    inputs = _vlm_processor(
        text=[text], images=image_inputs, videos=video_inputs,
        padding=True, return_tensors="pt").to(DEVICE)
    with torch.no_grad():
        out = _vlm_model.generate(
            **inputs,
            max_new_tokens=req.max_tokens,
            temperature=req.temperature,
            do_sample=req.temperature > 0,
        )
    reply = _vlm_processor.batch_decode(
        out[:, inputs["input_ids"].shape[1]:],
        skip_special_tokens=True, clean_up_tokenization_spaces=False)[0]
    logger.debug(f"VLM 耗时 {time.time()-t0:.2f}s")
    return {
        "id": "local-vlm-0",
        "object": "chat.completion",
        "model": req.model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": reply},
                     "finish_reason": "stop"}],
    }


@app.get("/health")
def health():
    ready = _embed_model is not None and _rerank_model is not None
    return {
        "ready": ready,
        "embedding": _embed_model is not None,
        "reranker": _rerank_model is not None,
        "llm": _llm_model is not None,
        "vlm": _vlm_model is not None,
        "classifier": _classifier is not None,
        "device": DEVICE,
    }


# --- Zero-shot 分类（意图识别）---

@app.post("/v1/classify")
def classify(req: ClassifyRequest):
    """
    Zero-shot 分类接口（用于意图识别）。
    返回：最可能的标签及其得分。
    """
    if _classifier is None:
        raise HTTPException(503, "分类器未加载")
    t0 = time.time()
    result = _classifier(
        req.text,
        candidate_labels=req.labels,
        multi_label=req.multi_label,
    )
    logger.debug(f"分类耗时 {time.time()-t0:.3f}s，结果: {result['labels'][0]} ({result['scores'][0]:.2f})")
    return {
        "text": req.text,
        "labels": result["labels"],
        "scores": result["scores"],
        "top_label": result["labels"][0],
        "top_score": float(result["scores"][0]),
    }


# --------------------------------------------------------------------------- #
# 启动入口
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8100)
    ap.add_argument("--embed-model", default="/root/autodl-tmp/cache/modelscope/Xorbits/bge-m3")
    ap.add_argument("--rerank-model", default="/root/autodl-tmp/cache/modelscope/BAAI/bge-reranker-v2-m3")
    ap.add_argument("--llm-model", default="/root/autodl-tmp/cache/modelscope/Qwen/Qwen2.5-7B-Instruct")
    ap.add_argument("--vlm-model", default="/root/autodl-tmp/cache/modelscope/Qwen/Qwen2-VL-7B-Instruct")
    ap.add_argument("--classifier-model", default="/root/autodl-tmp/cache/huggingface/hfl/chinese-roberta-wwm-ext")
    ap.add_argument("--no-vlm", action="store_true", help="不加载 VLM，节省 ~15GB 显存")
    ap.add_argument("--no-llm", action="store_true", help="不加载 LLM（意图识别降级为放行）")
    ap.add_argument("--no-classifier", action="store_true", help="不加载分类器")
    args = ap.parse_args()

    _load_embedding(args.embed_model)
    _load_reranker(args.rerank_model)
    if not args.no_classifier:
        _load_classifier(args.classifier_model)
    if not args.no_llm:
        _load_llm(args.llm_model)
    if not args.no_vlm:
        _load_vlm(args.vlm_model)

    logger.info(f"模型服务启动，端口 {args.port}")
    uvicorn.run(app, host="0.0.0.0", port=args.port, workers=1)


if __name__ == "__main__":
    main()
