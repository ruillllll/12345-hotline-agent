"""Offline accounting checks. The temporary model traces are synthetic and never published."""
import csv
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.hotline120_data import ROOT, jsonl, read_rows
from scripts.hotline120_llm_report import read_run, report, score_model
from scripts.hotline120_score import summary


def attempt(stage="intent", ok=True):
    return {"stage": stage, "ok": ok, "latency_ms": 123.0}


class ModelScoringTests(unittest.TestCase):
    def rejection(self, calls, reason="no_evidence", **trace):
        label = {"id": "test", "topic": "test", "type": "unsupported", "keys": [], "gold_clause_ids": []}
        human = {"action": "human", "needs_human": True, "reason": reason, "message": "需要核实。",
                 "citations": [], "top5": [], "retrieval_only": True}
        return score_model(human, {"calls": calls, **trace}, label, {})

    def test_unavailable_model_does_not_pad_refusal_rate(self):
        failed = [
            self.rejection([]), self.rejection([attempt(ok=False)]),
            self.rejection([attempt(), attempt("verify", False)]),
            self.rejection([attempt()], fallback=True),
            self.rejection([{**attempt(), "fallback": True}]),
            self.rejection([attempt()], "timeout"), self.rejection([attempt()], "dependency_failure"),
        ]
        self.assertEqual(summary(failed)["negative_pass"], 0)
        self.assertEqual(summary(failed)["explicit_abstention"], 0)
        self.assertEqual(summary(failed)["count"], len(failed))

    def test_retry_and_early_exit(self):
        clear = self.rejection([attempt(ok=False), attempt()])
        verify = self.rejection([attempt("answer"), attempt("verify")], "verification_failed")
        clarify = self.rejection([attempt()], "low_confidence")
        stats = summary([clear, verify, clarify])
        self.assertEqual(stats["negative_pass"], 1)
        self.assertEqual(stats["explicit_abstention"], 2 / 3)
        with self.assertRaises(ValueError):
            self.rejection([attempt(ok="false")])

    def test_predictions_must_match_the_complete_set(self):
        ids = {str(i) for i in range(120)}
        run = [{"id": str(i), "dataset_id": "one"} for i in range(120)]
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "environment.json").write_text("{}", encoding="utf-8")
            for rows in (run[:-1], run[:-1] + [run[0]], run[:-1] + [{"id": "119", "dataset_id": "other"}]):
                (folder / "predictions.jsonl").write_text(jsonl(rows), encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_run(folder, "one", ids)

    def test_full_comparison_joins_by_id_keeps_controls_and_escapes_output(self):
        baseline = ROOT / "results/bge"
        runs = read_rows(baseline / "predictions.jsonl")
        expected = json.loads((baseline / "metrics.json").read_text(encoding="utf-8"))
        rows = [{"id": r["id"], "dataset_id": r["dataset_id"], "hybrid": r["hybrid"],
                 "llm": {"calls": [attempt()]}} for r in reversed(runs)]
        with TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "environment.json").write_text('{"model":"synthetic-fixture"}', encoding="utf-8")
            (output / "predictions.jsonl").write_text(jsonl(rows), encoding="utf-8")
            results = report(ROOT, output)
            for metric in ("explicit_abstention", "negative_pass", "overall", "recall5", "citation_precision"):
                self.assertEqual(expected["hybrid"][metric], results["llm"][metric])
                self.assertEqual(expected["bm25"][metric], results["bm25"][metric])
            self.assertEqual(results["changes"], {"gained": [], "lost": []})
            self.assertEqual(results["calls"]["questions_with_success"], 120)
            for row in rows:
                row["llm"]["calls"] = [attempt(ok=False)]
            (output / "predictions.jsonl").write_text(jsonl(rows), encoding="utf-8")
            with self.assertRaises(ValueError):
                report(ROOT, output)
            rows[0]["llm"]["calls"] = [attempt()]
            rows[0]["hybrid"]["message"] = "=<script>test</script>"
            (output / "predictions.jsonl").write_text(jsonl(rows), encoding="utf-8")
            stats = report(ROOT, output)
            self.assertEqual(stats["calls"]["degraded_questions"], 119)
            self.assertLessEqual(stats["llm"]["passed"], 1)
            html = (output / "评测看板.html").read_text(encoding="utf-8")
            self.assertEqual(html.count('<details class="case"'), 120)
            self.assertNotIn("<script>test</script>", html)
            self.assertIn("&lt;script&gt;test&lt;/script&gt;", html)
            with (output / "逐题结果.csv").open(encoding="utf-8-sig", newline="") as fh:
                result_rows = list(csv.DictReader(fh))
            self.assertEqual(len(result_rows), 120)
            self.assertTrue(any(r["实际答复"].startswith("'=") for r in result_rows))

    def test_original_reports_are_protected(self):
        for folder in [ROOT, ROOT / "results", ROOT / "results/bge"]:
            with self.assertRaises(ValueError):
                report(ROOT, folder)

