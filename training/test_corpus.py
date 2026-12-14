"""Offline tests. Product capture is explicitly exercised by python -m training, not mocked here."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .export import examples, ledger
from .render import render_one
from .scenarios import collection


class CorpusTests(unittest.TestCase):
    def test_unseen_seed_oracles_and_links(self):
        with TemporaryDirectory() as tmp:
            for seed in (0, 20261214, 2**32 - 1):
                tasks = [task for variant in range(12) for task in collection(seed, variant)]
                ledger(tasks)
                for task in tasks:
                    task.materialize(Path(tmp) / task.key)
                    self.assertEqual(task.bench_case().prompts, (task.question,))
                    self.assertNotIn(task.tables[-1].name, task.sql)
                    for name, fields in task.links["tables"].items():
                        self.assertIn(name, task.sql)
                        for field in fields:
                            self.assertIn(field, task.sql)

    def test_changed_sql_does_not_rewrite_expected_rows(self):
        task = collection(3, 1)[0]
        broken = replace(task, sql=task.sql.replace("l.qty*l.price_cent", "l.qty"))
        with TemporaryDirectory() as tmp, self.assertRaisesRegex(RuntimeError, "independent reference"):
            broken.materialize(Path(tmp) / "synthetic.sqlite")

    def test_family_and_exact_leakage(self):
        train, *_, val = collection(3, 1)
        for key in ("schema_family", "intent_family", "scenario", "question", "sql", "tables"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                ledger([train, replace(val, **{key: getattr(train, key)})])

    def test_rejection_is_context_only(self):
        task = collection(19, 0)[1]
        rejection = {"name": "sql_validate", "arguments": {"sql": task.invalid_sql},
                     "target": False, "feedback": {"can_execute": False}}
        fix = {"name": "schema_inspect", "arguments": {"targets": task.targets},
               "target": True, "feedback": {"inspections": []}}
        rows = list(examples(task, {"system": "synthetic", "events": [rejection, fix]}, []))
        self.assertEqual(len(rows), 1)
        idx, example = rows[0]
        self.assertEqual(idx, 1)
        self.assertEqual(example["prompt"][-1]["role"], "tool")
        self.assertIn(task.invalid_sql, str(example["prompt"]))
        self.assertNotIn(task.invalid_sql, str(example["completion"]))

    def test_template_loss_is_not_silently_accepted(self):
        class MissingToolCalls:
            @staticmethod
            def apply_chat_template(messages, **kwargs):
                return "x"
        with self.assertRaisesRegex(ValueError, "dropped tool"):
            render_one({"prompt": [], "completion": [{"tool_calls": [{"function": {"name": "f"}}]}],
                        "tools": []}, MissingToolCalls(), 100)


if __name__ == "__main__":
    unittest.main()
