"""Offline evidence scoring. Only the scorer reads the separately held gold file."""

import argparse
import json
import math
from pathlib import Path

SPLITS = ("dev", "validation", "blind")
TEXT = {"document", "value", "unit", "quantity", "basis", "deposit", "estimate", "quote"}
CELL = {"table", "row", "column"}


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key {key}")
        obj[key] = value
    return obj


def read_rows(path):
    rows = []
    with Path(path).open(encoding="utf-8") as stream:
        for i, line in enumerate(stream, 1):
            try:
                rows.append(json.loads(line, object_pairs_hook=unique_keys))
            except ValueError as exc:
                raise ValueError(f"{path}:{i}: {exc}") from exc
    return rows


def text(x):
    return isinstance(x, str) and bool(x.strip())


def index(rows, label):
    result = {}
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not text(row.get("id")):
            raise ValueError(f"{label}:{i}: invalid id")
        key = row["id"]
        if key in result:
            raise ValueError(f"{label}: duplicate id {key}")
        result[key] = row
    return result


def valid_box(value):
    return (isinstance(value, list) and len(value) == 4
            and all(type(x) is int or (type(x) is float and math.isfinite(x)) for x in value)
            and value[0] < value[2] and value[1] < value[3])


def valid_context(anchors, page, reference):
    """Ordered evidence in the same document, e.g. parent and child headers."""
    if not isinstance(anchors, list) or not anchors:
        return False
    seen = set()
    for anchor in anchors:
        if not isinstance(anchor, dict) or set(anchor) != {"page", "bbox", "text"}:
            return False
        n = anchor["page"]
        if (type(n) is not int or n < 1 or not valid_box(anchor["bbox"])
                or not text(anchor["text"])):
            return False
        # A wrong but well-formed prediction must count as a miss.
        if reference and (type(page) is not int or n not in (page - 1, page)):
            return False
        location = n, tuple(anchor["bbox"])
        if location in seen:
            return False
        seen.add(location)
    return True


def evidence(item, key, *, reference):
    # Predictions may lack evidence. Keep these answers in the precision denominator.
    if not isinstance(item, dict) or not text(item.get("value")):
        raise ValueError(f"{key}: expected an object with a literal string value")
    fields = TEXT | {"page", "bbox"} | (CELL if CELL.intersection(item) else {"paragraph"})
    if reference and fields - item.keys():
        raise ValueError(f"{key}: incomplete reference {sorted(fields - item.keys())}")
    fields.add("context")
    for name, value in item.items():
        if name not in fields:
            raise ValueError(f"{key}: unknown evidence field {name}")
        if name == "page":
            ok = type(value) is int and value > 0
        elif name == "bbox":
            ok = valid_box(value)
        elif name == "context":
            ok = valid_context(value, item.get("page"), reference)
        else:
            ok = text(value)
        if not ok:
            raise ValueError(f"{key}: invalid {name}")


def bind_split(registry, field, name, split):
    if registry.setdefault((field, name), split) != split:
        raise ValueError(f"{field} {name} occurs in multiple splits")


def validate_gold(rows):
    gold = index(rows, "gold")
    if not gold:
        raise ValueError("empty gold")
    registry = {}
    for key, row in gold.items():
        if set(row) != {"id", "split", "family", "status", "accepted"}:
            raise ValueError(f"{key}: invalid gold fields")
        if row["split"] not in SPLITS or not text(row["family"]):
            raise ValueError(f"{key}: invalid split or family")
        bind_split(registry, "family", row["family"], row["split"])
        refs = row["accepted"]
        if (row["status"] not in ("positive", "negative", "unlabelled")
                or not isinstance(refs, list) or bool(refs) != (row["status"] == "positive")):
            raise ValueError(f"{key}: incompatible status and accepted references")
        for ref in refs:
            evidence(ref, key, reference=True)
            bind_split(registry, "document", ref["document"], row["split"])
    return gold


def validate_prediction(row):
    key, action = row["id"], row.get("action")
    fields = {"id", "action", "candidates"}
    if action == "error":
        fields.add("error")
        if not text(row.get("error")):
            raise ValueError(f"{key}: missing error reason")
    if set(row) != fields or action not in ("answer", "abstain", "error"):
        raise ValueError(f"{key}: invalid action or fields")
    pool = row["candidates"]
    if not isinstance(pool, list) or bool(pool) != (action == "answer"):
        raise ValueError(f"{key}: inconsistent candidates and action")
    for item in pool:
        evidence(item, key, reference=False)


def unique_locations(items):
    seen = set()
    for item in items:
        location = (item.get("document"), item.get("page"), tuple(item.get("bbox", [])))
        if not all(location) or location not in seen:
            yield item
        seen.add(location)


def diagnose(row, prediction):
    status, action = row["status"], prediction["action"]
    result = {"action": action, "rank": None}
    if status == "unlabelled":
        return dict(result, reason="unlabelled")
    if action == "error":
        return dict(result, reason="error")
    if status == "negative":
        return dict(result, reason="correct_rejection" if action == "abstain" else "false_answer")
    if action == "abstain":
        return dict(result, reason="abstain")

    refs = row["accepted"]
    pool = prediction["candidates"]
    result["rank"] = next((i for i, item in enumerate(unique_locations(pool), 1)
                           if item in refs), None)
    if result["rank"] == 1:
        return dict(result, reason="correct")
    first = pool[0]
    diffs = [sorted(k for k in first.keys() | ref.keys() if first.get(k) != ref.get(k))
             for ref in refs]
    return dict(result, reason="evidence_mismatch", mismatch=min(diffs, key=len))


def fraction(n, d):
    return {"n": n, "d": d, "rate": n / d if d else None}


def summary(rows, details):
    scored = [details[k] for k in rows]
    positives = sum(r["status"] == "positive" for r in rows.values())
    negatives = sum(r["status"] == "negative" for r in rows.values())
    answered = sum(d["action"] == "answer" and d["reason"] != "unlabelled" for d in scored)
    correct = sum(d["rank"] == 1 for d in scored)
    return {
        "questions": len(rows), "families": len({r["family"] for r in rows.values()}),
        "unlabelled": len(rows) - positives - negatives,
        "errors": sum(d["action"] == "error" for d in scored),
        "wrong_answers": answered - correct,
        "top1": fraction(correct, positives),
        "top5": fraction(sum(d["rank"] in range(1, 6) for d in scored), positives),
        "precision": fraction(correct, answered),
        "answer_rate": fraction(answered, positives + negatives),
        "correct_rejection": fraction(sum(d["reason"] == "correct_rejection" for d in scored),
                                      negatives),
    }


def evaluate(gold_rows, predictions):
    gold = validate_gold(gold_rows)
    pred = index(predictions, "predictions")
    if gold.keys() != pred.keys():
        raise ValueError(f"missing {sorted(gold.keys()-pred.keys())}, "
                         f"unknown {sorted(pred.keys()-gold.keys())}")
    details = {}
    for key, row in gold.items():
        validate_prediction(pred[key])
        details[key] = diagnose(row, pred[key])
    by_split = {}
    for split in SPLITS:
        subset = {k: r for k, r in gold.items() if r["split"] == split}
        if subset:
            by_split[split] = summary(subset, details)
    return dict(summary(gold, details), by_split=by_split, details=details)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", required=True)
    parser.add_argument("--predictions", required=True)
    args = parser.parse_args()
    try:
        predictions = read_rows(args.predictions)
        result = evaluate(read_rows(args.gold), predictions)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
