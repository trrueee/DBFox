import copy
import unittest

from training.scenarios import canonical
from training.warehouse_bench.__main__ import action, gold, replay, task_document
from training.warehouse_bench.capture import collect
from training.warehouse_bench.cases import cases
from training.warehouse_bench.replay import compare, query, replay_case


class WarehouseEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.suite=cases()
        self.gold=gold(self.suite,"base")

    def test_calibration_and_separate_oracles(self):
        r=replay(self.suite,self.gold)
        self.assertEqual([x["outcome"] for x in r["cases"]],["pass"]*3+["correct_abstain"])
        self.assertEqual(r["counterfactual_worlds"],8)
        self.assertFalse(r["model_performance_certified"])
        self.assertFalse(r["split_check"]["blinded"])
        self.assertEqual(r["cases"][0]["events"][0]["status"],"schema_error")
        self.assertTrue(all("oracle" not in case and "gold" not in case for case in task_document(self.suite)["cases"]))

    def test_second_world_catches_accidental_match(self):
        c=self.suite[0]
        steps=copy.deepcopy(self.gold["cases"][c.key])
        steps[2]["arguments"]["sql"]=c.gold.replace("d.status='lost'","d.status='lost' AND d.market='A'")
        result=replay_case(c,steps)
        self.assertNotIn("oracle_mismatch_world_1",result["errors"])
        self.assertIn("oracle_mismatch_world_2",result["errors"])

    def test_alternative_sql_and_mandatory_repair_inspection(self):
        c=self.suite[0]
        steps=copy.deepcopy(self.gold["cases"][c.key])
        steps[2]["arguments"]["sql"]=f"SELECT * FROM ({c.gold})"
        self.assertEqual(replay_case(c,steps)["outcome"],"pass")
        steps[1],steps[2]=steps[2],steps[1]
        self.assertIn("repair_not_observed",replay_case(c,steps)["errors"])

    def test_invalid_citation_and_unvalidated_execution_fail(self):
        c=self.suite[1]
        steps=copy.deepcopy(self.gold["cases"][c.key])
        steps[-1]["arguments"]["citations"]=["fabricated"]
        self.assertIn("ungrounded_claim_or_citation",replay_case(c,steps)["errors"])
        steps[3]["arguments"]["validation_artifact_id"]="val-99"
        self.assertIn("missing_executed_result",replay_case(c,steps)["errors"])

    def test_abstention_handled_explicitly(self):
        c=self.suite[-1]
        steps=copy.deepcopy(self.gold["cases"][c.key])
        steps[-1]["arguments"]["reason"]="wrong_cause"
        self.assertIn("unsupported_claim_or_wrong_abstention",replay_case(c,steps)["errors"])
        c=self.suite[1]
        steps=self.gold["cases"][c.key][:-1]+[action("submit_answer",status="abstain",reason="insufficient_information",
                                                    result_artifact_id=None,rows=[],citations=[])]
        self.assertIn("unnecessary_abstention",replay_case(c,steps)["errors"])

    def test_authority_and_budget(self):
        c=self.suite[0]
        for sql in ("DELETE FROM market_disputes","SELECT sql FROM sqlite_master","SELECT random()"):
            self.assertEqual(query(c,c.variants[0],sql)[2],"unauthorized")
        self.assertEqual(replay_case(c,[action("schema_list")]*15)["errors"],["budget"])

    def test_paired_comparison_rejects_omission_and_provenance_change(self):
        b=gold(self.suite,"adapter")
        left,right=replay(self.suite,self.gold),replay(self.suite,b)
        self.assertEqual(compare(left,right)["paired_cases"],4)
        right["origin"]="unverified_recorded_model"
        with self.assertRaises(ValueError):
            compare(left,right)
        del b["cases"][self.suite[0].key]
        with self.assertRaises(ValueError):
            replay(self.suite,b)

    def test_sequential_capture_sees_replayed_observations(self):
        c=self.suite[0]
        scripted=iter(self.gold["cases"][c.key])
        prompts=[]
        def fake(messages,tools,remaining):
            prompts.append((copy.deepcopy(messages),remaining))
            return "<tool_call>"+canonical(next(scripted))+"</tool_call>",100
        generated=collect(c,fake)
        self.assertEqual(replay_case(c,generated)["outcome"],"pass")
        self.assertIn("val-1",prompts[-2][0][-1]["content"])
        self.assertIn("result-1",prompts[-1][0][-1]["content"])
        self.assertEqual(prompts[-1][-1],32768-400)
