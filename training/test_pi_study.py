"""Small deterministic checks without a GPU or live credentials."""

import json
import unittest

from training.pi_score import check_transfer, observed, row_values, score
from training.pi_study import teacher, tasks
from training.pi_verify import verify


class StudyTest(unittest.TestCase):
    def test_tool_reply_is_counted_once_and_empty_search_is_separate(self):
        history = []
        for name, facts in [
            ("schema_search", {"returned_count": 0}),
            ("schema_inspect", {"inspection_count": 1, "agent_notes": {"statement": "批次"}}),
            ("query_data", {"rows": [{"net": "3979"}], "truncated": True}),
        ]:
            history.append(
                dict(role="assistant", tool_calls=[dict(id=name, function=dict(name="db__" + name))])
            )
            history.append(
                dict(
                    role="tool",
                    tool_call_id=name,
                    content=json.dumps(dict(status="succeeded", facts=facts)),
                )
            )
        trace = [dict(messages=history[:4]), dict(messages=history)]
        result = observed(trace, row_values([dict(net="3979")]), "批次")
        self.assertEqual(result, dict(nonempty=1, empty=1, note_seen=1, sql_seen=1, sql_value_match=0))

    def test_prior_conversation_must_not_leak(self):
        task = tasks("transfer")[0]
        feedback = json.dumps(dict(status="succeeded", facts={}))
        messages = [dict(role="user", content=[dict(type="text", text=task.question)])]
        row = dict(controls=[[dict(messages=[dict(content=feedback)])]], trace=[dict(messages=messages)])
        check_transfer(row, task, 0, "private statement")
        messages.insert(0, dict(role="system", content="private statement"))
        with self.assertRaises(ValueError):
            check_transfer(row, task, 0, "private statement")

    def test_numbers_need_completed_run_and_exact_value(self):
        row = dict(
            answer="39790 分",
            status="completed",
            cut=False,
            calls=[],
            seconds=1,
            trace=[dict(input_tokens=1, generated_tokens=1, seconds=0.2, peak_bytes=3)],
            expected=[dict(net="3979")],
        )
        self.assertEqual(score(row)["numeric_hit"], 0)
        row.update(answer="3,979 分")
        self.assertEqual(score(row)["numeric_hit"], 1)
        self.assertEqual(score(row)["answer_candidate"], 1)
        broken = score(dict(row, answer='<tool_call>{"sql":"SELECT 3979'))
        self.assertEqual(broken["numeric_hit"], 1)
        self.assertEqual(broken["answer_candidate"], 0)
        for text in ["-3979", "3979.1", "13979"]:
            self.assertEqual(score(dict(row, answer=text))["numeric_hit"], 0)
        self.assertEqual(score(dict(row, cut=True))["numeric_hit"], 0)

    def test_non_sql_success_is_not_a_recovery(self):
        row = dict(
            answer="",
            status="failed",
            cut=True,
            calls=[("query_data", "failed"), ("schema_list", "succeeded")],
            seconds=1,
            trace=[dict(input_tokens=1, generated_tokens=1, seconds=0.2, peak_bytes=3)],
            expected=[dict(net="3979")],
        )
        self.assertEqual(score(row)["after_error"], 0)
        row["calls"].append(("query_data", "succeeded"))
        self.assertEqual(score(row)["after_error"], 1)

    def test_refuse_nontraining_task(self):
        with self.assertRaises(ValueError):
            verify(tasks("dev")[0], {"split": "validation"})

    def test_teacher_uses_real_namespace(self):
        body = dict(messages=[], tools=[{"function": {"name": "custom__schema_list"}}])
        action = teacher(tasks("teach")[0], "db", body)
        self.assertEqual(action["tool_calls"][0]["function"]["name"], "custom__schema_list")
