"""Strict Qwen function call decoding shared by local inference and evaluation."""
import json


TOOL_START = "<tool_call>"
TOOL_END = "</tool_call>"


def tool_call(text):
    """Strict Qwen-style JSON tool payload; do not try to execute predictions."""
    if text.count(TOOL_START) != 1 or text.count(TOOL_END) != 1:
        return None
    before, suffix = text.split(TOOL_START)
    if TOOL_END not in suffix:
        return None
    payload, after = suffix.split(TOOL_END)
    if before.strip() or after.strip():
        return None
    def unique_keys(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            raise ValueError("Duplicate keys")
        return dict(pairs)
    def reject_constant(token):
        raise ValueError(f"Nonfinite literal: {token}")
    try:
        value = json.loads(payload, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(value, dict) or set(value) != {"name", "arguments"}
            or not isinstance(value["name"], str) or not isinstance(value["arguments"], dict)):
        return None
    return value
