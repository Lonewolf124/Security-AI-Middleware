"""
Benchmark A1: detection quality.

    python bench_detection.py                  full run (needs the ONNX model)
    python bench_detection.py --quick          fewer sweep points
    python bench_detection.py --detector regex harness smoke test only; the
                                               numbers say nothing about the model

Measures, on labelled prompts with exact character spans:
  * precision / recall / F1, per type and overall
      relaxed = same type and span overlap (IoU) >= 0.5   (headline)
      strict  = same type and identical span
  * leak rate: share of sensitive values still readable in the masked text
    (measured on the real output of hide(), not on the spans)
  * false-alarm rate: share of clean prompts that were altered
  * a sensitivity sweep, a masking-profile comparison, and the old
    pipeline (dlp_engine) against the new one (hide_seek) on the same data
"""

import argparse
import csv
import os
from collections import defaultdict

from common import (
    NewPipeline, OldPipeline, TempVault, hide_fresh, load_config, data_path,
    read_jsonl, results_dir, value_leaked, write_json, write_jsonl,
)

IOU_MATCH = 0.5
LATE_CHAR_OFFSET = 2000   # roughly where the 512-token window ends


def iou(a, b):
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    union = (a[1] - a[0]) + (b[1] - b[0]) - inter
    return inter / union if union else 0.0


def match_spans(gold, pred, relaxed=True):
    """Greedy one-to-one matching. gold/pred: (start, end, type). Returns
    (matched_pairs, unmatched_gold_idx, unmatched_pred_idx)."""

    cands = []

    for gi, g in enumerate(gold):
        for pi, p in enumerate(pred):
            if g[2] != p[2]:
                continue
            if relaxed:
                score = iou(g, p)
                if score >= IOU_MATCH:
                    cands.append((score, gi, pi))
            elif g[0] == p[0] and g[1] == p[1]:
                cands.append((1.0, gi, pi))

    cands.sort(reverse=True)
    used_g, used_p, pairs = set(), set(), []

    for _, gi, pi in cands:
        if gi in used_g or pi in used_p:
            continue
        used_g.add(gi)
        used_p.add(pi)
        pairs.append((gi, pi))

    return (
        pairs,
        [i for i in range(len(gold)) if i not in used_g],
        [i for i in range(len(pred)) if i not in used_p],
    )


def coverage(gold_span, pred_spans):
    """Fraction of the gold span's characters covered by any predicted span."""

    covered = set()
    for s, e, _ in pred_spans:
        covered.update(range(max(s, gold_span[0]), min(e, gold_span[1])))
    length = gold_span[1] - gold_span[0]
    return len(covered) / length if length else 0.0


def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else float("nan")
    r = tp / (tp + fn) if tp + fn else float("nan")
    f = 2 * p * r / (p + r) if p == p and r == r and p + r else float("nan")
    return p, r, f


def evaluate(items, spans_fn, redact_fn, eval_types=None, collect_errors=False):
    """
    items: dataset rows. spans_fn(text) -> [(s, e, type)].
    redact_fn(text) -> masked text. eval_types: restrict scoring to these
    entity types (a masking profile), or None for all.
    """

    tot = defaultdict(lambda: defaultdict(int))     # per type counters
    by_set = defaultdict(lambda: defaultdict(int))
    clean_total = clean_altered = clean_spurious = 0
    errors = []

    for item in items:
        text = item["text"]
        gold_all = [(e["start"], e["end"], e["type"], e["value"]) for e in item["entities"]]
        gold = [g for g in gold_all if eval_types is None or g[2] in eval_types]
        pred = spans_fn(text)
        masked = redact_fn(text)

        gold3 = [g[:3] for g in gold]
        rel, miss_r, fp_r = match_spans(gold3, pred, relaxed=True)
        strict, _, _ = match_spans(gold3, pred, relaxed=False)

        for gi, pi in rel:
            tot[gold3[gi][2]]["tp"] += 1
        for gi in miss_r:
            tot[gold3[gi][2]]["fn"] += 1
        for pi in fp_r:
            tot[pred[pi][2]]["fp"] += 1
        for gi, pi in strict:
            tot[gold3[gi][2]]["strict_tp"] += 1

        for g in gold:
            leaked = value_leaked(g[3], masked, g[2])
            t = g[2]
            tot[t]["n"] += 1
            tot[t]["leaked"] += leaked
            tot[t]["covered"] += coverage(g[:2], pred) >= 0.9
            by_set[item["set"]]["n"] += 1
            by_set[item["set"]]["leaked"] += leaked
            if g[0] > LATE_CHAR_OFFSET:
                by_set["late_entities"]["n"] += 1
                by_set["late_entities"]["leaked"] += leaked

            if collect_errors and leaked:
                errors.append({"kind": "leak", "id": item["id"], "type": t, "value": g[3],
                               "context": text[max(0, g[0] - 40):g[1] + 40]})

        if not gold_all:
            clean_total += 1
            altered = masked != text
            clean_altered += altered
            clean_spurious += len(pred)
            if collect_errors and altered:
                errors.append({"kind": "false_alarm", "id": item["id"],
                               "text": text[:300], "masked": masked[:300]})

    overall = {k: sum(v[k] for v in tot.values())
               for k in ("tp", "fp", "fn", "strict_tp", "n", "leaked", "covered")}
    p, r, f = prf(overall["tp"], overall["fp"], overall["fn"])
    n_pred = overall["tp"] + overall["fp"]
    sp = overall["strict_tp"]
    strict_p = sp / n_pred if n_pred else float("nan")
    strict_r = sp / overall["n"] if overall["n"] else float("nan")
    strict_f = (2 * strict_p * strict_r / (strict_p + strict_r)
                if strict_p == strict_p and strict_r == strict_r and strict_p + strict_r else float("nan"))

    per_type = []
    for t, c in sorted(tot.items()):
        tp_, rp_, fp_ = prf(c["tp"], c["fp"], c["fn"])
        per_type.append({
            "type": t, "n_gold": c["n"], "tp": c["tp"], "fp": c["fp"], "fn": c["fn"],
            "precision": tp_, "recall": rp_, "f1": fp_,
            "leak_rate": c["leaked"] / c["n"] if c["n"] else float("nan"),
            "coverage_recall": c["covered"] / c["n"] if c["n"] else float("nan"),
        })

    summary = {
        "n_values": overall["n"],
        "precision": p, "recall": r, "f1": f,
        "strict_precision": strict_p, "strict_recall": strict_r, "strict_f1": strict_f,
        "coverage_recall": overall["covered"] / overall["n"] if overall["n"] else float("nan"),
        "leak_rate": overall["leaked"] / overall["n"] if overall["n"] else float("nan"),
        "values_leaked": overall["leaked"],
        "extra_spans_fp": overall["fp"],
        "clean_prompts": clean_total,
        "clean_altered": clean_altered,
        "false_alarm_rate": clean_altered / clean_total if clean_total else float("nan"),
        "spurious_spans_per_clean_prompt": clean_spurious / clean_total if clean_total else float("nan"),
        "leak_by_set": {s: (c["leaked"] / c["n"] if c["n"] else float("nan"), c["n"])
                        for s, c in by_set.items()},
    }

    return summary, per_type, errors


def write_csv(path, rows):
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as handle:
        w = csv.DictWriter(handle, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def flat(label, s):
    row = {"config": label}
    row.update({k: v for k, v in s.items() if not isinstance(v, dict)})
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--detector", default=None, choices=["model", "regex"])
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--no-old", action="store_true", help="skip the old pipeline")
    args = ap.parse_args()

    cfg = load_config(args.config)
    backend = args.detector or cfg.get("detector", "model")
    out = results_dir(cfg, "detection")
    dcfg = cfg["detection"]

    items = read_jsonl(data_path(cfg, "detection"))
    if dcfg.get("include_task_prompts", True):
        for r in read_jsonl(data_path(cfg, "prompts")):
            r = dict(r)
            r["set"] = "task_prompts"
            items.append(r)

    print(f"detector backend: {backend}   prompts: {len(items)}   "
          f"values: {sum(len(i['entities']) for i in items)}")
    if backend == "regex":
        print("NOTE: regex stand-in detector. This only checks the harness; "
              "it says nothing about the ONNX model.\n")

    from hide_seek import config as has_config

    tv = TempVault()
    all_rows, sweep_rows, profile_rows = [], [], []
    errors_default = []

    def run_new(label, sensitivity, types, eval_types, keep_errors=False):
        pipe = NewPipeline(backend, sensitivity, types)
        masked_cache = {}

        def redact(text):
            if text not in masked_cache:
                masked_cache[text] = hide_fresh(pipe, tv, text)[0]
            return masked_cache[text]

        summary, per_type, errs = evaluate(items, pipe.spans, redact, eval_types, keep_errors)
        print(f"{label:34s} P={summary['precision']:.3f} R={summary['recall']:.3f} "
              f"F1={summary['f1']:.3f} leak={summary['leak_rate']:.3f} "
              f"false-alarm={summary['false_alarm_rate']:.3f}")
        return summary, per_type, errs

    # --- default configuration, with error listing -------------------------
    default_s = dcfg.get("default_sensitivity", cfg.get("sensitivity", 0.5))
    new_sum, new_types, errors_default = run_new(
        f"hide_seek s={default_s} all", default_s, None, None, keep_errors=True)
    all_rows.append(flat("hide_seek_default", new_sum))
    write_csv(os.path.join(out, "per_type_hide_seek.csv"),
              [dict(r, pipeline="hide_seek") for r in new_types])
    write_jsonl(os.path.join(out, "errors_hide_seek.jsonl"), errors_default[:500])

    # --- old pipeline -------------------------------------------------------
    old_sum = None
    if not args.no_old:
        old = OldPipeline(backend)
        cache = {}

        def old_redact(text):
            if text not in cache:
                cache[text] = old.redact(text)
            return cache[text]

        old_sum, old_types, old_errs = evaluate(items, old.spans, old_redact, None, True)
        print(f"{'old dlp_engine (one-way tags)':34s} P={old_sum['precision']:.3f} "
              f"R={old_sum['recall']:.3f} F1={old_sum['f1']:.3f} "
              f"leak={old_sum['leak_rate']:.3f} false-alarm={old_sum['false_alarm_rate']:.3f}")
        all_rows.append(flat("old_dlp_engine", old_sum))
        write_csv(os.path.join(out, "per_type_old.csv"),
                  [dict(r, pipeline="old") for r in old_types])
        write_jsonl(os.path.join(out, "errors_old.jsonl"), old_errs[:500])

    # --- sensitivity sweep ---------------------------------------------------
    sens_list = dcfg["sensitivities"][:2] if args.quick else dcfg["sensitivities"]
    print()
    for s in sens_list:
        summary, _, _ = run_new(f"hide_seek sensitivity {s}", s, None, None)
        sweep_rows.append(dict(flat(f"s={s}", summary), sensitivity=s))

    # --- profile comparison --------------------------------------------------
    print()
    profiles = dcfg["profiles"][:2] if args.quick else dcfg["profiles"]
    for prof in profiles:
        if prof == "all":
            types = None
        else:
            names = [n.strip() for n in prof.split("+")]
            types = frozenset().union(*(has_config.PROFILES[n] for n in names))
        summary, _, _ = run_new(f"hide_seek profile {prof}", default_s, types, types)
        profile_rows.append(dict(flat(prof, summary), profile=prof))

    write_csv(os.path.join(out, "sweep.csv"), sweep_rows)
    write_csv(os.path.join(out, "profiles.csv"), profile_rows)
    write_csv(os.path.join(out, "summary.csv"), all_rows)
    write_json(os.path.join(out, "summary.json"), {
        "backend": backend, "n_prompts": len(items),
        "new": new_sum, "old": old_sum,
        "sweep": sweep_rows, "profiles": profile_rows,
    })
    tv.close()
    print(f"\nresults written to {out}")


if __name__ == "__main__":
    main()
