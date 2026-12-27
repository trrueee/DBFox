"""Local-only Qwen inference for Pi and LoRA comparisons, using the training environment."""
import argparse
import json
from pathlib import Path
from threading import Event, Lock
from time import time
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, StoppingCriteriaList
import uvicorn

from training.qwen import tool_call


def messages_for_template(messages):
    for m in messages:
        message = dict(m)
        if message.get("tool_calls"):
            for call in message["tool_calls"]:
                fn = call["function"]
                if isinstance(fn["arguments"], str):
                    fn["arguments"] = json.loads(fn["arguments"])
        if isinstance(message.get("content"), list):
            message["content"] = "\n".join(p["text"] for p in message["content"] if p["type"] == "text")
        yield message


def create_app(path, adapter, port):
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True, trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(
        path, local_files_only=True, trust_remote_code=False, use_safetensors=True, torch_dtype="auto",
    )
    if adapter:
        from peft import PeftModel
        model = PeftModel.from_pretrained(model, adapter, local_files_only=True)
    model.eval().to("cuda" if torch.cuda.is_available() else "cpu")
    lock = Lock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @torch.inference_mode()
    def generate(payload, cancelled):
        with lock:
            if cancelled.is_set():
                return
            ids = tokenizer.apply_chat_template(
                list(messages_for_template(payload["messages"])), tools=payload.get("tools"),
                tokenize=True, return_tensors="pt", add_generation_prompt=True,
            ).to(model.device)
            start = ids.shape[1]
            budget = min(1024, payload.get("max_completion_tokens") or payload.get("max_tokens") or 1024,
                         model.config.max_position_embeddings - start)
            if budget < 1:
                raise ValueError("Model context exhausted")
            output = model.generate(
                ids, attention_mask=torch.ones_like(ids), do_sample=False, max_new_tokens=budget,
                pad_token_id=tokenizer.eos_token_id, use_cache=True,
                stopping_criteria=StoppingCriteriaList([lambda *a, **kw: cancelled.is_set()]),
            )[0, start:]
            text = tokenizer.decode(output, skip_special_tokens=True)
            action = tool_call(text)
            if action:
                delta = {"tool_calls": [{"type": "function", "index": 0, "id": "call_" + uuid4().hex,
                                         "function": {"name": action["name"], "arguments": json.dumps(action["arguments"])}}]}
                reason = "tool_calls"
            else:
                delta = {"content": text}
                reason = "length" if len(output) == budget else "stop"
            return delta, reason, {"prompt_tokens": start, "completion_tokens": len(output),
                                   "total_tokens": start + len(output)}

    @app.post("/v1/chat/completions")
    async def complete(request: Request):
        import asyncio
        if request.headers.get("host") != f"127.0.0.1:{port}" or request.headers.get("origin"):
            raise HTTPException(403)
        payload = await request.json()
        if payload.get("model") != "qwen" or not payload.get("stream") or not payload.get("messages"):
            raise HTTPException(400)

        async def stream():
            cancelled = Event()
            base = dict(model="qwen", object="chat.completion.chunk",
                        created=int(time()), id="chatcmpl-" + uuid4().hex)
            def chunk(delta, reason=None, usage=None):
                choice = dict(index=0, delta=delta, finish_reason=reason)
                return "data: " + json.dumps(dict(**base, choices=[choice], usage=usage)) + "\n\n"
            try:
                yield chunk({"role": "assistant"})
                result = await asyncio.to_thread(generate, payload, cancelled)
                if result:
                    delta, reason, usage = result
                    yield chunk(delta)
                    yield chunk({}, reason, usage)
                    yield "data: [DONE]\n\n"
            finally:
                cancelled.set()

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--port", type=int, default=18742)
    args = parser.parse_args()
    uvicorn.run(create_app(args.model.resolve(strict=True),
                           args.adapter.resolve(strict=True) if args.adapter else None, args.port),
                host="127.0.0.1", port=args.port, access_log=False)
