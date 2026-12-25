"""Offline contract tests only. Event fragments here are never research observations."""

from pathlib import Path
from tempfile import TemporaryDirectory
import csv
import unittest
from unittest.mock import patch

from training.field_cases import CASES, materialize
from training.field_batch import summarize
from training.field_queue import plan
from training.field_review import selected_turns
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
    def test_probabilities_cover_hidden_rows_once(self):
        with TemporaryDirectory() as d:
            work = Path(d)
            truth = dict(labels={"1": 1, "2": 0}, brier=0.25)
            path = work / "scores.csv"
            for invalid in ["1,1\n", "1,1\n1,0\n2,0\n", "1,nan\n2,0\n", "1,1.1\n2,0\n"]:
                path.write_text("session_id,probability\n" + invalid)
                with self.assertRaises(ValueError):
                    artifact_check("propensity", work, truth)
            path.write_text("session_id,probability\n2,0\n1,1\n")
            self.assertEqual(artifact_check("propensity", work, truth)["brier"], 0)

    def test_resume_labels_keep_history_separate(self):
        self.assertEqual(
            list(plan(["pick", "pick+history", "pick"])),
            [("pick", "pick", False), ("pick+history", "pick", True)],
        )
        for task in ["office", "revise", "late+history", "../bad"]:
            with self.assertRaises(ValueError):
                list(plan([task]))

    def test_independently_verified_actions_only(self):
        call = dict(stopReason="toolUse", content=[dict(type="toolCall", name="write")])
        turns = [call, call, dict(stopReason="stop")]
        decision = dict(verdict="partial", fragments={"1": "CSV rechecked"}, exclude=[])
        stats = dict(exclude=[0])
        self.assertEqual(selected_turns(decision, stats, turns), {1})
        for fragments in [{}, {"0": "failed tool"}, {"1": ""}, {"2": "final"}, {"-1": "invalid"}]:
            with self.assertRaises(ValueError):
                selected_turns(dict(decision, fragments=fragments), stats, turns)

    def test_mechanism_data_and_splits(self):
        with TemporaryDirectory() as tmp:
            for key in ("returns", "power", "milk1", "milk2", "milk3", "leak", "monitor"):
                case = CASES[key]
                self.assertEqual(case.split, "train" if key in {"monitor", "leak"} else "test")
                work = Path(tmp) / key
                materialize(case.environment, work)
                baseline = load(Path(__file__).with_name("field-manifest.json"))["environments"][
                    case.environment
                ]
                self.assertEqual(sources(work), baseline["files"])
                write_reference(Path(tmp) / "reference.json", oracle(case.environment, work))
                self.assertEqual(
                    fingerprint(Path(tmp) / "reference.json"), baseline["oracle_sha256"]
                )

    def test_training_rights_are_not_transitive(self):
        from training.field_review import authorized

        review = dict(clean=True, rights=True)
        self.assertFalse(authorized(review, False, "leak"))
        review.update(rights_evidence="account contract")
        self.assertTrue(authorized(review, False, "leak"))
        self.assertFalse(authorized(review, True, "leak"))
        review.update(gateway_training_grant=True)
        self.assertTrue(authorized(review, True, "leak"))
        self.assertFalse(authorized(review, True, "edit"))
        review.update(source_training_grant=True)
        self.assertTrue(authorized(review, True, "edit"))

    def test_new_oracles(self):
        with TemporaryDirectory() as d:
            for env in ["carrier", "depot", "clearing"]:
                folder = Path(d) / env
                materialize(env, folder)
                ref = oracle(env, folder)
                if env == "carrier":
                    self.assertEqual(ref["total"], 47 * 300)
                    self.assertEqual(ref["sla"]["S"]["late"], 81)
                elif env == "clearing":
                    self.assertEqual(ref["JUL"]["saving"], 9856)
                    self.assertEqual(ref["JUL"]["shortfall"], 375)
                    self.assertEqual(ref["JUN"]["exposure"], 5300)
                else:
                    self.assertEqual(
                        ref["shortages"], [("东", "A", 23), ("西", "A", 6), ("西", "B", 37)]
                    )

    def test_batch_counts_missing_receipts_and_rejects_duplicate_logs(self):
        row = dict(
            model="test",
            events_sha256="digest",
            requests=2,
            http_responses=1,
            tokens=dict(totalTokens=7),
        )
        with patch("training.field_batch.observations", return_value=[row]):
            report = summarize(["one"])
            self.assertEqual(report["requests"], 2)
            self.assertEqual(report["http_responses"], 1)
            self.assertEqual(report["reported_tokens"], {"totalTokens": 7})
            self.assertIsNone(report["billed_usd"])
            with self.assertRaises(ValueError):
                summarize(["one", "one"])

    def test_split(self):
        validate_splits()
        self.assertEqual(CASES.keys(), CRITERIA.keys())
        with patch.dict(
            CASES, {"supply": CASES["supply"].__class__("test", 4, "market", "x", "x", ())}
        ):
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
                self.assertEqual(
                    fingerprint(target), manifest["environments"][env]["oracle_sha256"]
                )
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

    def test_card_submission_needs_a_matching_product_answer(self):
        events = [
            dict(event="request", messages=[dict(role="user", content="test")], tools=[]),
            dict(
                event="message",
                role="assistant",
                provider="dbfox",
                model="deepseek-v4-pro",
                stopReason="toolUse",
                content=[
                    dict(
                        type="toolCall",
                        name="submit_answer",
                        id="final",
                        arguments=dict(parts=[dict(text="test result")]),
                    )
                ],
            ),
            dict(
                event="message",
                role="toolResult",
                toolName="submit_answer",
                toolCallId="final",
                isError=False,
                content=[dict(type="text", text="ack")],
            ),
        ]
        outcome = dict(status="completed", answer="test result")

        def problems():
            return inspect_events(events, "dbfox", "deepseek-v4-pro", outcome)[0]["problems"]

        self.assertFalse(problems())
        outcome["status"] = "failed"
        self.assertIn("missing_final", problems())
        outcome.update(status="completed", answer="other")
        self.assertIn("missing_final", problems())
        outcome["answer"] = "test result with extra claims"
        self.assertIn("missing_final", problems())
        events[1]["content"][0]["arguments"]["parts"][0]["citations"] = ["artifact_abc"]
        outcome["answer"] = "test result{{cite:artifact_abc}}"
        self.assertFalse(problems())
        events[-1]["isError"] = True
        self.assertIn("missing_final", problems())

    def test_text_delivery_must_match_and_request_must_use_expected_model(self):
        req = dict(
            event="request", model="wrong", tools=[], messages=[dict(role="user", content="test")]
        )
        msg = dict(
            event="message",
            role="assistant",
            provider="deepseek",
            model="deepseek-flash",
            content=[dict(type="text", text="one")],
            stopReason="stop",
        )
        stats, _, _ = inspect_events([req, msg], outcome=dict(status="completed", answer="two"))
        self.assertEqual(stats["problems"], ["answer_mismatch", "unexpected_request_model"])
