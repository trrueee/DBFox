"""Offline, count-only preflight for reviewed training candidates and Qwen tool templates."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from training.field_check import fingerprint, require
from training.field_review import review


def history(messages):
    """Qwen templates associate tool replies by position, not by Pi's call IDs."""
    converted = []
    pending = []
    for message in messages:
        role = message["role"]
        body = message.get("content")
        if isinstance(body, list):
            require(len(body) == 1 and body[0]["type"] == "text", "Expected a text message")
            body = body[0]["text"]
        require(isinstance(body, str) or body is None, "Unsupported content")
        item = {"role": role, "content": body or ""}
        if role == "tool":
            require(pending and pending.pop(0) == message["tool_call_id"], "Ambiguous reply order")
        else:
            require(not pending, "Missing tool replies")
            if message.get("tool_calls"):
                require(role == "assistant", "Unexpected tool call")
                item["tool_calls"] = []
                for call in message["tool_calls"]:
                    pending.append(call["id"])
                    fn = call["function"]
                    args = json.loads(fn["arguments"])
                    require(isinstance(args, dict), "Expected an argument object")
                    item["tool_calls"].append(function(fn["name"], args))
        converted.append(item)
    require(not pending, "Incomplete tool history")
    return converted


def function(name, args):
    return {"type": "function", "function": {"name": name, "arguments": args}}


def answer(parts):
    if len(parts) == 1 and parts[0]["type"] == "text":
        return {"role": "assistant", "content": parts[0]["text"]}
    require(parts and all(p["type"] == "toolCall" for p in parts), "Unsupported target")
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [function(p["name"], p["arguments"]) for p in parts],
    }


def measure(tokenizer, req, parts):
    messages = history(req["messages"])
    final = answer(parts)
    names = {tool["function"]["name"] for tool in req["tools"]}
    calls = final.get("tool_calls", [])
    require(all(c["function"]["name"] in names for c in calls), "Undeclared target tool")
    options = dict(tools=req["tools"], enable_thinking=False, tokenize=False)
    render = tokenizer.apply_chat_template
    prompt = render(messages, add_generation_prompt=True, **options)
    full = render([*messages, final], add_generation_prompt=False, **options)
    require(all(name in prompt for name in names), "Missing tool declaration")
    ids = tokenizer.encode(prompt, add_special_tokens=False)
    combined = tokenizer.encode(full, add_special_tokens=False)
    prefix = full.startswith(prompt) and combined[: len(ids)] == ids
    suffix = full[len(prompt) :] if prefix else ""
    return {
        "prompt": len(ids),
        "total": len(combined),
        "prefix": prefix,
        "eos": prefix and combined[len(ids) :].count(tokenizer.eos_token_id) == 1,
        "calls": len(calls),
        "call_blocks": suffix.count("<tool_call>"),
    }


def measure_reviews(tokenizer, paths):
    seen = set()
    for path in paths:
        require(path.name in {"review.json", "history-review.json"}, "Expected review file")
        prior = path.name == "history-review.json"
        index = review(path.parent, index_only=True, prior=prior)
        source = index["source"]
        require(source not in seen, "Duplicate trajectory")
        seen.add(source)
        events = path.parent / ("history" if prior else "raw") / "events.jsonl"
        require(fingerprint(events) == source, "Unverified events")
        rows = list(map(json.loads, events.read_text(encoding="utf8").splitlines()))
        requests = [e for e in rows if e["event"] == "request"]
        turns = [e for e in rows if e["event"] == "message" and e["role"] == "assistant"]
        for i in index["selected"]:
            yield dict(
                source=source,
                case=index["case"],
                turn=i,
                **measure(tokenizer, requests[i], turns[i]["content"]),
            )


def preflight(directory, paths):
    from transformers import PreTrainedTokenizerFast, __version__

    tokenizer = PreTrainedTokenizerFast.from_pretrained(
        str(directory.resolve()), local_files_only=True, trust_remote_code=False
    )
    require(tokenizer.chat_template and tokenizer.eos_token_id is not None, "Missing native template")
    return dict(
        transformers=__version__,
        tokenizer=fingerprint(directory / "tokenizer.json"),
        template=sha256(tokenizer.chat_template.encode("utf8")).hexdigest(),
        eos_token_id=tokenizer.eos_token_id,
        counts=list(measure_reviews(tokenizer, paths)),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tokenizer", type=Path)
    parser.add_argument("reviews", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = preflight(args.tokenizer, args.reviews)
    with args.out.open("x", encoding="utf8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")
