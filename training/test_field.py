"""Offline contract tests only. Event fragments here are never research observations."""

from pathlib import Path
from tempfile import TemporaryDirectory
import csv
import unittest
from unittest.mock import patch

from training.field_cases import CASES, materialize
from training.field_check import (
    validate_splits,
    artifact_check,
    oracle,
    sources,
    write_reference,
    fingerprint,
)
from training.field_review import inspect_events, load, CRITERIA, review


class FieldTest(unittest.TestCase):
    def test_split(self):
        validate_splits()
        self.assertEqual(CASES.keys(), CRITERIA.keys())
        with patch.dict(CASES, {"supply": CASES["supply"].__class__("test", 4, "market", "x", "x", ())}):
            with self.assertRaises(ValueError):
                validate_splits()

    def test_reference_and_resubmission(self):
        manifest = load(Path(__file__).with_name("field-manifest.json"))
        with TemporaryDirectory() as d:
            for name in ("mart", "supply"):
                env = CASES[name].environment
                work = Path(d) / env
                materialize(env, work)
                before = sources(work)
                result = oracle(env, work)
                self.assertEqual(before, sources(work))
                target = work.parent / "ref.json"
                write_reference(target, result)
                self.assertEqual(fingerprint(target), manifest["environments"][env]["oracle_sha256"])
                path, header = (
                    ("contribution.csv", "platform,order_id,profit_fen")
                    if name == "mart"
                    else ("shortage.csv", "depot,item,missing")
                )
                with (work / path).open("w", newline="") as f:
                    f.write(header + "\n")
                    csv.writer(f).writerows(reversed(result["detail"]))
                artifact_check(name, work, result)
                with (work / path).open("a", newline="") as f:
                    csv.writer(f).writerow(result["detail"][0])
                with self.assertRaises(ValueError):
                    artifact_check(name, work, result)

    def test_no_export_without_live_run(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "setup.json").write_text('{"case":"locker","live":false}')
            with self.assertRaises(ValueError):
                review(root, root / "out.jsonl")
            self.assertFalse((root / "out.jsonl").exists())

    def test_exclude_bad_action_and_require_next_context(self):
        req = dict(event="request", tools=[], messages=[dict(role="user", content="unit test")])
        call = dict(type="toolCall", name="unit_test", id="x")
        msg = dict(
            event="message",
            role="assistant",
            provider="deepseek",
            model="deepseek-flash",
            content=[call],
            stopReason="toolUse",
        )
        result = dict(
            event="message",
            role="toolResult",
            toolCallId="x",
            toolName="unit_test",
            isError=False,
            content=[dict(type="text", text='{"status":"failed"}')],
        )
        end = dict(msg, content=[dict(type="text", text="test")], stopReason="stop")
        first = [req, msg, result]
        stats, _, _ = inspect_events(first + [req, end])
        self.assertIn("missing_next_context", stats["problems"])
        nxt = dict(req, messages=[dict(role="tool", tool_call_id="x")])
        stats, _, _ = inspect_events(first + [nxt, end])
        self.assertEqual(stats["exclude"], [0])
        self.assertFalse(stats["problems"])
        self.assertIsNone(stats["pi_estimate_usd"])
        self.assertIn("unmatched_reply", inspect_events(first + [result, nxt, end])[0]["problems"])

    def test_nested_failure_masks_parent(self):
        step = dict(
            event="message", role="assistant", content=[dict(type="toolCall", name="unit", id="p")]
        )
        stats, _, _ = inspect_events(
            [
                step,
                dict(event="execution_start", toolCallId="p/1", parentToolCallId="p"),
                dict(event="execution_end", toolCallId="p/1", isError=True),
            ]
        )
        self.assertEqual(stats["exclude"], [0])
