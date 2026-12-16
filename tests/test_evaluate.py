from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from benchmarks.evaluate import evaluate, read_rows

FIXTURES = Path(__file__).resolve().parents[1] / "benchmarks" / "fixtures"


class Evaluation(unittest.TestCase):
    def setUp(self):
        self.gold = read_rows(FIXTURES / "gold.jsonl")
        self.pred = read_rows(FIXTURES / "predictions.jsonl")
        self.first = self.pred[0]["candidates"][0]

    def score(self):
        return evaluate(self.gold, self.pred)

    def test_parent_header_does_not_identify_the_treo_column(self):
        # Equal literals isolate the header error from value and unit errors.
        ref = self.gold[0]["accepted"][0]
        ref.update(column="TREO_(Total)", quote="Total 45 1.20 1.20")
        for column in ("TREO", "TREO_(- CeO2)", "TREO_(Total)"):
            with self.subTest(column=column):
                self.first.update(ref, column=column)
                result = self.score()
                if column == ref["column"]:
                    self.assertEqual(result["details"]["A"]["rank"], 1)
                else:
                    self.assertIsNone(result["details"]["A"]["rank"])
                    self.assertEqual(result["details"]["A"]["mismatch"], ["column"])

    def test_continuation_needs_the_previous_page_and_full_header_path(self):
        ref = self.gold[0]["accepted"][0]
        parent = dict(page=2, bbox=[10, 10, 60, 18], text="Whole ore")
        child = dict(page=2, bbox=[10, 20, 35, 28], text="TREO")
        ref.update(page=3, context=[parent, child])
        self.first.update(page=3)
        for context in (None, [child], [child, parent],
                        [dict(parent, text="Heavy minerals"), child],
                        [dict(parent, page=1), child]):
            with self.subTest(context=context):
                if context is not None:
                    self.first["context"] = context
                result = self.score()["details"]["A"]
                self.assertIsNone(result["rank"])
                self.assertIn("context", result["mismatch"])
        self.first["context"] = [parent, child]
        self.assertEqual(self.score()["details"]["A"]["rank"], 1)

    def test_reference_context_must_be_local_and_locatable(self):
        ref = self.gold[0]["accepted"][0]
        ref["page"] = 3
        anchor = dict(page=2, bbox=[1, 2, 3, 4], text="Grade")
        for invalid in [[], [anchor, anchor], [dict(anchor, page=1)],
                        [dict(anchor, page=True)], [dict(anchor, page=4)],
                        [dict(anchor, bbox=[1, 2, 1, 3])], [dict(anchor, text=" ")],
                        [dict(anchor, document="other")], [None]]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                ref["context"] = invalid
                self.score()

    def test_fixed_example_and_diagnostics(self):
        self.pred.reverse()
        result = self.score()
        for metric, n, d in [
            ("top1", 1, 3), ("top5", 2, 3), ("precision", 1, 2),
            ("correct_rejection", 1, 1), ("answer_rate", 2, 4),
        ]:
            self.assertEqual(result[metric], {"n": n, "d": d, "rate": n / d})
        self.assertEqual(result["unlabelled"], 1)
        self.assertIn("row", result["details"]["B"]["mismatch"])
        self.assertEqual(result["details"]["B"]["rank"], 2)
        self.assertEqual(result["details"]["C"]["reason"], "abstain")

    def test_each_field_matters(self):
        for field, wrong in (("unit", "ppm"), ("estimate", "older"), ("value", "1.2"),
                             ("basis", "concentrate"), ("row", "Measured"), ("page", 8)):
            with self.subTest(field=field):
                self.pred[0]["candidates"] = [dict(self.first, **{field: wrong})]
                self.assertEqual(self.score()["top1"]["n"], 0)

    def test_no_splicing_and_alternative_answer(self):
        other = dict(self.first, document="alternate", page=8)
        self.gold[0]["accepted"].append(other)
        self.pred[0]["candidates"] = [dict(other, page=7), dict(self.first, page=8)]
        self.assertEqual(self.score()["top5"]["n"], 1)
        self.pred[0]["candidates"].insert(0, other)
        self.assertEqual(self.score()["top1"]["n"], 1)

    def test_unsupported_answer_is_a_false_positive(self):
        self.pred[3].update(action="answer", candidates=[{"value": "99"}])
        result = self.score()
        self.assertEqual(result["precision"], {"n": 1, "d": 3, "rate": 1 / 3})
        self.assertEqual(result["correct_rejection"]["n"], 0)
        self.pred[0]["candidates"] = [{"value": "1.20"}]
        self.assertEqual(self.score()["top1"]["n"], 0)

    def test_error_is_neither_rejection_nor_hit(self):
        for i in [0, 3]:
            self.pred[i].update(action="error", error="timeout", candidates=[])
        result = self.score()
        self.assertEqual(result["errors"], 2)
        self.assertEqual(result["correct_rejection"]["n"], 0)
        self.assertEqual(result["top1"]["d"], 3)
        self.assertEqual(result["top1"]["n"], 0)

    def test_unlabelled_and_empty_denominators(self):
        self.gold, self.pred = self.gold[-1:], self.pred[-1:]
        self.pred[0].update(action="answer", candidates=[{"value": "0"}])
        result = self.score()
        for key in ("precision", "correct_rejection", "top1", "top5", "answer_rate"):
            self.assertEqual(result[key], {"n": 0, "d": 0, "rate": None})

    def test_family_and_document_leakage(self):
        self.gold[1]["split"] = "blind"
        self.gold[1]["family"] = self.gold[0]["family"]
        with self.assertRaisesRegex(ValueError, "family"):
            self.score()
        self.gold[1]["family"] = "other"
        self.gold[1]["accepted"][0]["document"] = self.first["document"]
        with self.assertRaisesRegex(ValueError, "document"):
            self.score()

    def test_id_contract(self):
        for gold, pred, error in [
            ([], [], "empty"), (self.gold * 2, self.pred, "duplicate"),
            (self.gold, self.pred * 2, "duplicate"), (self.gold, self.pred[:-1], "missing"),
            (self.gold[:-1], self.pred, "unknown")
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                evaluate(gold, pred)

    def test_reject_contradictory_inputs(self):
        for change in ({"action": "abstain"}, {"action": "unknown"},
                       {"candidates": []}, {"answer": 2}, {"candidates": [None]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                evaluate(self.gold, [dict(self.pred[0], **change), *self.pred[1:]])
        del self.gold[0]["accepted"][0]["unit"]
        with self.assertRaisesRegex(ValueError, "unit"):
            self.score()

    def test_cli_nonzero_and_line_number(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "bad.jsonl"
            bad.write_text('{}\n{broken')
            run = subprocess.run([sys.executable, "-m", "benchmarks.evaluate", "--gold",
                                  str(FIXTURES / "gold.jsonl"), "--predictions", str(bad)],
                                 capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("bad.jsonl:2", run.stderr)
            self.assertNotIn("Traceback", run.stderr)

    def test_top_five_cutoff_and_duplicate_positions(self):
        misses = [dict(self.first, page=p) for p in range(1, 6)]
        self.pred[0]["candidates"] = misses + [self.first]
        self.assertEqual(self.score()["details"]["A"]["rank"], 6)
        self.assertEqual(self.score()["top5"]["n"], 1)
        self.pred[0]["candidates"] = [misses[0]] * 6 + misses[1:4] + [self.first]
        self.assertEqual(self.score()["details"]["A"]["rank"], 5)
        self.assertEqual(self.score()["top5"]["n"], 2)

    def test_paragraph_and_split_reporting(self):
        for item in (self.first, self.gold[0]["accepted"][0]):
            for name in ("table", "row", "column"):
                del item[name]
            item["paragraph"] = "paragraph-3"
        self.gold[0]["split"] = "blind"
        self.assertEqual(self.score()["by_split"]["blind"]["top1"]["n"], 1)
        self.first["paragraph"] = "paragraph-4"
        self.assertEqual(self.score()["by_split"]["blind"]["top1"]["n"], 0)

    def test_json_duplicate_key_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "duplicate.jsonl"
            path.write_text('{"id":"A","id":"B"}')
            with self.assertRaisesRegex(ValueError, "duplicate key"):
                read_rows(path)
