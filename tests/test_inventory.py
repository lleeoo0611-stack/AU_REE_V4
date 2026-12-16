import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.evaluate import read_rows
from benchmarks.inventory import audit


class Inventory(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.gold = read_rows(Path(__file__).resolve().parents[1] / "benchmarks/fixtures/gold.jsonl")
        self.items = []
        for i, q in enumerate(self.gold[:3]):
            name = q["accepted"][0]["document"]
            data = f"fiction {i}".encode()
            (self.root / name).write_bytes(data)
            self.items.append(dict(id=name, kind="document", path=name,
                                   sha256=hashlib.sha256(data).hexdigest(),
                                   family=q["family"], project="project-" + str(i),
                                   split=q["split"], links=["issuer-" + str(i)]))

    def check(self):
        return audit(self.items, self.gold, self.root)

    def test_small_corpus_reports_deficits(self):
        result = self.check()
        self.assertEqual(result["counts"]["documents"], 3)
        self.assertEqual(result["shortfall"]["documents"], 27)
        self.assertEqual(result["shortfall"]["positive"], 197)
        self.assertEqual(result["shortfall"]["negative"], 49)
        self.assertEqual(result["shortfall"]["gis"], 3)
        self.assertEqual(result["splits"]["blind"]["families"], 0)

    def test_missing_tampered_or_unregistered(self):
        with self.assertRaisesRegex(ValueError, "unregistered"):
            audit(self.items[:-1], self.gold, self.root)
        f = self.root / self.items[0]["path"]
        f.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "sha256"):
            self.check()
        f.unlink()
        with self.assertRaisesRegex(OSError, "fiction-edition-1"):
            self.check()

    def test_alias_issuer_hash_and_version_leakage(self):
        self.items[1]["split"] = self.gold[1]["split"] = "blind"
        for field, value in (("project", "project-0"), ("links", ["issuer-0"]),
                             ("links", ["edition-group-1"])):
            with self.subTest(field=field):
                self.items[0]["links"] = ["issuer-0", "edition-group-1"]
                other = dict(self.items[1], **{field: value})
                with self.assertRaisesRegex(ValueError, "family"):
                    audit([self.items[0], other, self.items[2]], self.gold, self.root)
        for field in ("path", "sha256"):
            self.items[1][field] = self.items[0][field]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.check()

    def test_relation_must_be_inside_one_family(self):
        edge = dict(kind="relation", id="r1", documents=[x["id"] for x in self.items[:2]])
        self.items.append(edge)
        with self.assertRaisesRegex(ValueError, "family"):
            self.check()
        self.items[1]["family"] = self.gold[1]["family"] = self.gold[0]["family"]
        self.assertEqual(self.check()["counts"]["relations"], 1)

    def test_gis_integrity_and_path_escape(self):
        gis = self.root / "layer"
        gis.write_bytes(b"fixture")
        layer = dict(kind="gis", id="layer", path="layer",
                     sha256=hashlib.sha256(gis.read_bytes()).hexdigest())
        self.items.append(layer)
        self.assertEqual(self.check()["counts"]["gis"], 1)
        layer["path"] = "../elsewhere"
        with self.assertRaisesRegex(ValueError, "outside"):
            self.check()

    def test_mismatched_gold_split(self):
        self.items[0]["split"] = "validation"
        with self.assertRaisesRegex(ValueError, "split"):
            self.check()

    def test_exposure_is_not_an_internal_split_collision(self):
        self.items[0]["split"] = self.gold[0]["split"] = "blind"
        self.assertEqual(self.check()["history"]["status"], "missing")
        for key in ["family:family-A", "issuer-0", "project:project-0",
                    "sha256:" + self.items[0]["sha256"]]:
            with self.subTest(key=key):
                history = [dict(id="source", links=[key], sha256="a"*64)]
                info = audit(self.items, self.gold, self.root, history)["history"]
                self.assertEqual(info["matched_families"]["blind"], 1)
                self.assertEqual(info["blind_without_match"], 0)
                self.assertEqual(info["status"], "overlap")

    def test_history_no_match_is_limited_to_supplied_keys(self):
        self.items[0]["split"] = self.gold[0]["split"] = "blind"
        history = [dict(id="s", links=["issuer-9"], sha256="1"*64)]
        info = audit(self.items, self.gold, self.root, history)["history"]
        self.assertEqual(info["status"], "no_key_match")
        self.assertEqual(info["blind_without_match"], 1)
        for invalid in [[], [dict(id="s", links=["issuer-9"])], history*2,
                        [dict(history[0], links=[])]]:
            with self.assertRaises(ValueError):
                audit(self.items, self.gold, self.root, invalid)

    def test_relation_count_does_not_reward_reversed_duplicates(self):
        self.items[1]["family"] = self.gold[1]["family"] = self.gold[0]["family"]
        keys = [x["id"] for x in self.items[:2]]
        self.items.extend([dict(id="r1", kind="relation", documents=keys),
                           dict(id="r2", kind="relation", documents=keys[::-1])])
        with self.assertRaisesRegex(ValueError, "duplicate relation"):
            self.check()
