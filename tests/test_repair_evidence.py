"""临时字节样本只核对证据链、计数和隔离，不评价实际成片。"""
import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from scripts import (
    blind_review,
    generation_trace,
    manifest,
    repair_evidence,
    review_ledger,
    state_io,
    task_ledger,
)


class RepairEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def attempt(self, shot, n, symptoms=(), *, unit="第1集", strategy=None, cost=3, reviewed=True,
                checked=("F19", "F20"), line="general", status="success", **params):
        spec = {"model": "seedance", "model_version": "2.5", "provider": "local", "seed": 0, "fps": 24,
                "width": 960, "height": 544, "frames": 96, "parameters": {"mode": "t2v"},
                "prompt": f"私密正文{unit}-{shot}第{n}次"}
        spec.update(params)
        if spec["provider"] is None:
            del spec["provider"]
        (self.root / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        trace = generation_trace.capture(self.root, "spec.json")
        key = {"unit": unit, "shot": shot, "attempt": n}
        submit = {**key, "event": "submit", "model": spec["model"], "trace": trace,
                  "prompt_sha256": manifest.prompt_hash(spec["prompt"])}
        if strategy:
            submit["strategy"] = strategy
        receipt = {**key, "event": "result", "input_sha256": trace["sha256"],
                   "status": status, "actual_credits": cost}
        path = self.root / f"保密文件{unit}-{shot}-{n}.mp4"
        if status == "success":
            path.write_bytes(path.name.encode())
            receipt.update(artifact=path.name, artifact_sha256=generation_trace.hash_file(self.root, path.name))
        ledger = task_ledger.ledger_path(self.root)
        with state_io.write_lock(ledger):
            state_io.append_jsonl(ledger, submit)
            if status != "pending":
                state_io.append_jsonl(ledger, receipt)
        if reviewed and status == "success":
            options = argparse.Namespace(project=self.root, shot=f"{unit}/{shot}", attempt=n, file="",
                                         verdict="fail" if symptoms else "pass", note="私有审片笔记",
                                         reviewer="内部审阅人", line=line, checked=checked, symptom=symptoms)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(review_ledger.cmd_mark(options), 0)
        return path

    def pair(self, shot, *, after=(), strategy="F19.contact", cost=3, **params):
        self.attempt(shot, 1, ("F19",), cost=99, **params)
        self.attempt(shot, 2, after, strategy=strategy, cost=cost, **params)

    def vote(self, shot, outcome, attempts=(1, 2)):
        pair = blind_review.prepare(self.root, "第1集", shot, attempts)["pair"]
        private = self.root / "_eval/blind/private"
        data = json.loads((private / f"{pair}.json").read_text(encoding="utf-8"))
        choice = outcome
        if outcome in ("newer", "older"):
            choice = "A" if (outcome == "newer") == data["newer_a"] else "B"
        blind_review.vote(self.root, pair, choice, reviewer="私密评委")
        return private / f"{pair}.vote.json"

    def report(self, *holdout_units, ok=True):
        data = repair_evidence.evaluate(self.root, holdout_units)
        self.assertEqual(data["ok"], ok, data)
        text = json.dumps(data, ensure_ascii=False, allow_nan=False)
        for hidden in ("私密正文", "保密文件", "内部审阅人", "私有审片笔记", "私密评委",
                       "spec.json", self.root.name, "内部路径"):
            self.assertNotIn(hidden, text)
        return data

    def test_holdout_counterexample_does_not_select_or_veto_candidate(self):
        self.pair("A")
        self.pair("B")
        self.pair("C", after=("F19",), unit="第2集")
        data = self.report("第2集")
        self.assertEqual(data, self.report("第2集"))
        dev, hold = data["strategies"]
        self.assertEqual((dev["split"], dev["candidate"], dev["independent_shots"]), ("develop", True, 2))
        self.assertEqual((dev["added_credits"], dev["credits_per_effective"]), (6, 3))
        self.assertEqual((hold["split"], hold["candidate"], hold["counterexamples"]), ("holdout", False, 1))
        self.assertIsNone(hold["credits_per_effective"])
        self.assertEqual(data["summary"]["candidates"], 1)
        self.assertEqual(self.report()["summary"]["candidates"], 0)

    def test_only_holdout_comparisons_do_not_promote(self):
        self.attempt("A", 1)
        for shot in "BC":
            self.pair(shot, unit="第2集")
        data = self.report("第2集")
        self.assertEqual(data["summary"]["candidates"], 0)
        self.assertEqual(data["strategies"][0]["effective"], 2)

    def test_retries_are_not_independent_and_nonadjacent_vote_is_not_reused(self):
        self.pair("A")
        self.attempt("A", 3, ("F19",))
        self.attempt("A", 4, strategy="F19.contact")
        self.vote("A", "newer", (1, 4))
        data = self.report()
        self.assertEqual(data["summary"]["unlabelled"], 1)
        group = data["strategies"][0]
        self.assertEqual((group["independent_shots"], group["eligible"], group["candidate"]), (1, 2, False))
        self.assertEqual(group["votes"]["unvoted"], 2)
        self.assertEqual([(x["from"], x["to"]) for x in data["comparisons"]], [(1, 2), (3, 4)])

    def test_renaming_a_shot_changing_seed_or_moving_reference_does_not_replicate(self):
        for shot, seed, prompt in (("A", 1, "她  握住Ａ"), ("B", 8, "她 握住a")):
            ref = self.root / f"{shot}.png"
            ref.write_bytes(b"same bytes")
            params = {"references": [{"role": "image", "path": ref.name}],
                      "parameters": {"mode": "m2v"}, "seed": seed}
            self.attempt(shot, 1, ("F19",), prompt=prompt, **params)
            self.attempt(shot, 2, strategy="F19.contact", prompt=prompt + "，指尖压住碗沿", **params)
        group, = self.report()["strategies"]
        self.assertFalse(group["candidate"])
        self.assertEqual((group["eligible"], group["distinct_baselines"]), (2, 1))
        ref = self.root / "C.png"
        ref.write_bytes(b"different bytes")
        params = {"references": [{"role": "image", "path": ref.name}], "parameters": {"mode": "m2v"}}
        self.attempt("C", 1, ("F19",), prompt="她 握住a", **params)
        self.attempt("C", 2, strategy="F19.contact", prompt="她 握住a，指尖压住碗沿", **params)
        group, = self.report()["strategies"]
        self.assertTrue(group["candidate"])
        self.assertEqual(group["distinct_baselines"], 2)

    def test_resolved_with_new_defect_still_counts_as_counterexample(self):
        self.pair("A", cost=1)
        self.pair("B", after=("F19",), cost=2)
        self.pair("C", after=("F20", "F07"), cost=3)
        data = self.report()
        group = data["strategies"][0]
        self.assertEqual((group["resolved"], group["effective"], group["counterexamples"]), (2, 1, 2))
        self.assertEqual((group["new_symptom_pairs"], group["credits_per_effective"]), (1, 6))
        pair = data["comparisons"][-1]
        self.assertTrue(pair["resolved"])
        self.assertFalse(pair["effective"])
        self.assertEqual((pair["symptoms_new"], pair["newly_observed"]), (["F20"], ["F07"]))
        self.assertEqual(pair["before"]["symptoms"], ["F19"])
        self.assertEqual(pair["after"]["verdict"], "fail")

    def test_blind_outcomes_do_not_replace_formal_reviews(self):
        for shot, vote in zip("ABCD", ("older", "newer", "tie", "both_bad"), strict=True):
            self.pair(shot)
            ballot = self.vote(shot, vote)
        group = self.report()["strategies"][0]
        self.assertEqual(group["votes"], {"older": 1, "newer": 1, "tie": 1, "both_bad": 1, "unvoted": 0})
        self.assertEqual(group["effective"], 4)
        self.assertFalse(group["candidate"])
        ballot.write_text("{}", encoding="utf-8")
        invalid = self.report(ok=False)
        self.assertIn("RE02", {f["rule"] for f in invalid["findings"]})
        self.assertEqual(invalid["strategies"], [])

    def test_mixed_conditions_no_unchecked_or_unconfirmed_repairs(self):
        for shot, arg in enumerate(({"seed": 7}, {"provider": "elsewhere"}, {"model_version": "2.0"},
                                    {"negative_prompt": "静止"}, {"fps": 30}, {"parameters": {"mode": "m2v"}})):
            self.attempt(str(shot), 1, ("F19",))
            self.attempt(str(shot), 2, strategy="F19.contact", **arg)
        self.pair("A", seed=None)
        self.pair("B", provider=None)
        self.attempt("C", 1, ("F19",))
        self.attempt("C", 2, checked=["F20"], strategy="F19.contact")
        self.attempt("D", 1)
        self.attempt("D", 2, strategy="F19.contact")
        self.attempt("E", 1, ("F19",))
        self.attempt("E", 2, line="walk", strategy="F19.contact")
        self.attempt("F", 1, ("F19",), prompt="私密正文Ａ")
        self.attempt("F", 2, prompt="私密正文a  ", strategy="F19.contact")
        data = self.report(ok=False)
        self.assertEqual(data["summary"]["exclusions"], {
            "seed_unknown": 1, "provider_unknown": 1, "unchecked": 1, "absent_before": 1,
            "mixed_or_unchanged": 6, "line_changed": 1, "no_substantive_change": 1})
        self.assertTrue(all(c["effective"] is None for c in data["comparisons"]))

    def test_unreviewed_or_unsettled_and_missing_old_output_cannot_be_ignored(self):
        self.pair("A")
        self.pair("B")
        old = self.attempt("C", 1, ("F19",))
        self.attempt("C", 2, strategy="F19.contact")
        old.write_bytes(b"changed")
        self.attempt("D", 1, ("F19",), reviewed=False)
        self.attempt("D", 2, strategy="F19.contact")
        for shot, status in (("E", "pending"), ("F", "failed")):
            self.attempt(shot, 1, ("F19",))
            self.attempt(shot, 2, strategy="F19.contact", status=status)
        data = self.report()
        self.assertEqual(data["summary"]["exclusions"],
                         {"review_or_artifact_unavailable": 2, "generation_not_successful": 2})
        group = data["strategies"][0]
        self.assertEqual((group["unsettled"], group["added_credits"]), (1, 15))
        self.assertFalse(group["candidate"])
        self.assertIsNone(group["credits_per_effective"])

    def test_mode_and_gait_require_confirmed_scope(self):
        for shot in "AB":
            self.pair(shot, parameters={})
        for shot, line in (("C", "general"), ("D", "walk")):
            self.attempt(shot, 1, ("F07",), line=line)
            self.attempt(shot, 2, checked=["F07"], line=line, strategy="F07.gait")
        data = self.report()
        self.assertEqual(data["summary"]["exclusions"], {"mode_unknown": 2, "walk_required": 1})
        self.assertEqual((data["summary"]["included"], data["summary"]["candidates"]), (1, 0))

    def test_entirely_unreviewed_trial_does_not_escape_into_an_unrelated_line(self):
        self.pair("A")
        self.pair("B")
        self.pair("C", reviewed=False)
        data = self.report()
        self.assertEqual(data["summary"]["candidates"], 0)
        group = next(g for g in data["strategies"] if g["line"] == "general")
        self.assertEqual(group["unknown_line_pairs"], 1)
        self.assertIsNone(group["credits_per_effective"])

    def test_same_unit_written_differently_cannot_cross_holdout(self):
        self.pair("A", unit="EP１")
        self.pair("B", unit="ep1")
        self.assertEqual(self.report("ep1", ok=False)["strategies"], [])

    def test_distinct_strategies_models_and_providers_are_separate(self):
        self.pair("A")
        self.pair("B", strategy="F19.occlusion")
        self.pair("C", model_version="2.0")
        self.pair("D", provider="内部路径/服务")
        self.pair("E", parameters={"mode": "m2v"})
        self.pair("F", line="walk")
        data = self.report()
        self.assertEqual(len(data["strategies"]), 6)
        self.assertEqual(data["summary"]["candidates"], 0)
        self.assertEqual(data["comparisons"][3]["provider"], repair_evidence.identifier("内部路径/服务"))

    def test_empty_legacy_and_corrupt_data_no_scores(self):
        self.assertEqual(self.report(ok=False)["strategies"], [])
        self.assertFalse(repair_evidence.evaluate(self.root / "不存在")["ok"])
        self.pair("A", strategy=None)
        legacy = self.report(ok=False)
        self.assertEqual(legacy["summary"]["unlabelled"], 1)
        self.assertEqual(legacy["comparisons"], [])
        self.pair("B")
        with task_ledger.ledger_path(self.root).open("a", encoding="utf-8") as stream:
            stream.write("私密正文\n")
        invalid = self.report(ok=False)
        self.assertIn("RE01", {f["rule"] for f in invalid["findings"]})
        self.assertEqual(invalid["comparisons"], [])

    def test_holdout_invalid_or_leaking_suppresses_all_groups(self):
        self.pair("A")
        self.assertIn("KQ5", {f["rule"] for f in self.report("第2集", ok=False)["findings"]})
        self.attempt("B", 1, ("F19",), unit="第2集", prompt="私密正文第1集-a第1次")
        self.attempt("B", 2, unit="第2集", strategy="F19.contact")
        data = self.report("第2集", ok=False)
        self.assertIn("KQ3", {f["rule"] for f in data["findings"]})
        self.assertEqual(data["strategies"], [])
