"""Private P0.2 preflight. Counts and hashes cannot certify scientific labels."""

import argparse
from collections import Counter
from hashlib import file_digest
import json
from pathlib import Path
import re

from .evaluate import SPLITS, bind_split, index, read_rows, text, validate_gold

MINIMUM = dict(projects=10, documents=30, gis=3, positive=200, negative=50, relations=50)
STRATA = {"native", "scan", "continued", "tiered", "multiple_deposits",
          "multiple_estimates", "multiple_bases"}


def strings(row, field, minimum=0):
    values = row.get(field, [])
    if (not isinstance(values, list) or not all(map(text, values))
            or len(set(values)) != len(values) or len(values) < minimum):
        raise ValueError(f"{row['id']}: invalid {field}")
    return values


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def history_check(docs, history):
    """Compare canonical identifiers. Absence from a supplied list is not proof."""
    if history is None:
        return dict(status="missing", blind_without_match=None)
    records = index(history, "history")
    if not records:
        raise ValueError("empty history")
    known = set()
    for item in records.values():
        fingerprint = item.get("sha256")
        if not text(fingerprint) or not re.fullmatch("[0-9a-f]{64}", fingerprint):
            raise ValueError(f"{item['id']}: invalid history source sha256")
        known.update(strings(item, "links", 1))
    matched = {split: set() for split in SPLITS}
    blind = set()
    for doc in docs.values():
        split, family = doc["split"], doc["family"]
        keys = {"family:" + family, "project:" + doc["project"],
                "sha256:" + doc["sha256"], *doc["links"]}
        if split == "blind":
            blind.add(family)
        if keys & known:
            matched[split].add(family)
    return dict(status="overlap" if any(matched.values()) else "no_key_match",
                matched_families={s: len(v) for s, v in matched.items()},
                blind_without_match=len(blind - matched["blind"]))


def audit(items, gold_rows, root, history=None):
    gold = validate_gold(gold_rows)
    root = root.resolve()
    docs, owner, splits, hashes = {}, {}, {}, set()
    relations = set()
    for key, item in index(items, "manifest").items():
        kind = item.get("kind")
        if kind == "relation":
            group = frozenset(strings(item, "documents", 2))
            if group in relations:
                raise ValueError(f"{key}: duplicate relation document group")
            relations.add(group)
            continue
        if kind not in ("document", "gis") or not text(item.get("path")):
            raise ValueError(f"{key}: invalid kind or path")
        path = (root / item["path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"{key}: path outside manifest root")
        actual = digest(path)
        if path.stat().st_size == 0 or actual != item.get("sha256"):
            raise ValueError(f"{key}: empty file or sha256 mismatch")
        if actual in hashes:
            raise ValueError(f"{key}: duplicate content, use one canonical ID")
        hashes.add(actual)
        if kind == "gis":
            continue
        if (item.get("split") not in SPLITS or not text(item.get("family"))
                or not text(item.get("project"))):
            raise ValueError(f"{key}: invalid document metadata")
        family = item["family"]
        bind_split(splits, "family", family, item["split"])
        # Use canonical issuer, alias and version keys, including all shared projects.
        for token in ["project:" + item["project"], *strings(item, "links", 1)]:
            if owner.setdefault(token, family) != family:
                raise ValueError(f"{key}: shared link assigned to another family")
        strings(item, "tags")
        docs[key] = item

    for references in relations:
        if any(doc not in docs for doc in references):
            raise ValueError("unregistered relation document")
        if len({docs[doc]["family"] for doc in references}) != 1:
            raise ValueError("relation crosses family boundary")
    for key, row in gold.items():
        bind_split(splits, "family", row["family"], row["split"])
        for ref in row["accepted"]:
            doc = docs.get(ref["document"])
            if doc is None or doc["family"] != row["family"]:
                raise ValueError(f"{key}: unregistered document or wrong family")

    counts = Counter(r["status"] for r in gold.values())
    counts.update(projects=len({r["project"] for r in docs.values()}),
                  documents=len(docs), gis=len(hashes)-len(docs), relations=len(relations))
    by_split = {}
    for split in SPLITS:
        questions = [r for r in gold.values() if r["split"] == split]
        sources = [r for r in docs.values() if r["split"] == split]
        tags = Counter(tag for r in sources for tag in r.get("tags", []))
        by_split[split] = dict(questions=len(questions), documents=len(sources),
                               families=len({r["family"] for r in sources}),
                               labels=Counter(r["status"] for r in questions),
                               tags=tags, missing_tags=sorted(STRATA - tags.keys()))
    families = {r["family"] for r in docs.values()}
    return dict(counts=counts, splits=by_split, history=history_check(docs, history),
                questions_without_source_family=sum(r["family"] not in families for r in gold.values()),
                shortfall={k: max(0, n-counts[k]) for k, n in MINIMUM.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--history", type=Path)
    args = parser.parse_args()
    try:
        history = read_rows(args.history) if args.history else None
        result = audit(read_rows(args.manifest), read_rows(args.gold), args.manifest.parent, history)
        if args.history:
            result["history_sha256"] = digest(args.history)
        result.update(manifest_sha256=digest(args.manifest), gold_sha256=digest(args.gold))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
