"""Fast protocol tests; the explicitly invoked CPU smoke checks real Trainer/PEFT."""
import json
import unittest

from training.model_lab import aggregate, collate, encode_target, score_step, tool_call


class WordlessTokenizer:
    eos_token = "<eos>"
    def apply_chat_template(self, messages, *, tools, tokenize, add_generation_prompt, enable_thinking):
        assert not tokenize and not enable_thinking
        prompt = json.dumps(tools) + json.dumps(messages[:1]) + "assistant"
        if add_generation_prompt:
            return prompt
        function = messages[-1]["tool_calls"][0]["function"]
        return prompt + "<tool_call>" + json.dumps(function, ensure_ascii=True) + "</tool_call><eos>\n"
    def encode(self, text, *, add_special_tokens):
        assert not add_special_tokens
        return [ord(c) for c in text]


class NoTorch:
    @staticmethod
    def tensor(value):
        return value


class ModelLabTests(unittest.TestCase):
    def test_strict_format_and_null_distinction(self):
        wanted = {"name": "select", "arguments": {"id": "001"}}
        self.assertTrue(score_step(wanted, '<tool_call>{"name":"select","arguments":{"id":"001"}}</tool_call>')["call_exact"])
        extra = score_step(wanted, '<tool_call>{"name":"select","arguments":{"id":"001","extra":null}}</tool_call>')
        self.assertTrue(extra["tool"])
        self.assertFalse(extra["args_exact"])
        for value in ('<tool_call>{"name":"select","arguments":{"a":1,"a":2}}</tool_call>',
                      '<tool_call>{"name":"select","arguments":{"a":NaN}}</tool_call>',
                      'explanation<tool_call>{"name":"select","arguments":{}}</tool_call>',
                      '<tool_call>{"name":"select","arguments":[]}</tool_call>',
                      '<tool_call>{"name":"select","arguments":{}}</tool_call> duplicate'):
            self.assertIsNone(tool_call(value))

    def test_completions_only_and_no_truncation(self):
        row = {"prompt": [{"role": "user", "content": "检查销售"}],
               "tools": [{"name": "sql_validate"}],
               "completion": [{"tool_calls": [{"function": {"name": "sql_validate",
                                                            "arguments": {"sql": "SELECT 1\n-- 中文"}}}]}]}
        x = encode_target(row, WordlessTokenizer(), 1000)
        n = len(x["prefix"])
        self.assertEqual(x["labels"][:n], [-100] * n)
        self.assertEqual(x["input_ids"][n:], x["labels"][n:])
        with self.assertRaises(ValueError):
            encode_target(row, WordlessTokenizer(), n)
        actual = collate([x, {"input_ids": [9], "labels": [9]}], 0, NoTorch)
        self.assertEqual(actual["labels"][-1], [9] + [-100]*(len(x["input_ids"])-1))
        self.assertEqual(actual["attention_mask"][-1], [1] + [0]*(len(x["input_ids"])-1))

    def test_equal_budget_requires_matching_pairs(self):
        row = {"case_id": "cold", "line": 1, "prefix_tokens": 15, "arm": "base", "action": "submit",
               "generated_tokens": 8, "elapsed_ms": 2.0,
               "score": {"parse": True, "tool": True, "args_exact": False, "call_exact": False}}
        good = aggregate(([row], [{**row, "arm": "adapter"}]))
        self.assertEqual(good["adapter"]["tasks_all_reference_steps_exact"], 0)
        with self.assertRaises(ValueError):
            aggregate(([row], [{**row, "arm": "adapter", "prefix_tokens": 16}]))


if __name__ == "__main__":
    unittest.main()
