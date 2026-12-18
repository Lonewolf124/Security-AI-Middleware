"""
Benchmark A3: performance.

    python bench_perf.py [--detector regex] [--quick]

  * latency of hide() and restore() against prompt length (p50 / p95 / p99)
  * where the time goes: format rules, model, span cleanup, fakes + vault
  * cold start (import + model load + first call) and memory, each measured
    in a fresh process
  * throughput under concurrency (threads sharing one pipeline and vault)
  * the old pipeline's latency, for comparison

Timings depend on the machine; the machine is recorded in the output.
"""

import argparse
import json
import os
import platform
import random
import subprocess
import sys
import threading
import time

from common import (
    CAPSTONE, HERE, NewPipeline, OldPipeline, TempVault, data_path,
    load_config, read_jsonl, results_dir, summarize_times, write_json,
)

import csv

COLD_SCRIPT = r"""
import json, sys, time
t0 = time.perf_counter()
sys.path.insert(0, {here!r})
import psutil
proc = psutil.Process()
rss0 = proc.memory_info().rss
from common import NewPipeline, TempVault, read_jsonl
import hide_seek.hide
t_import = time.perf_counter() - t0
t1 = time.perf_counter()
pipe = NewPipeline({backend!r}, 0.5, None)
t_load = time.perf_counter() - t1
rss_loaded = proc.memory_info().rss
texts = [r["text"] for r in read_jsonl({data!r})][:60]
tv = TempVault()
t2 = time.perf_counter()
pipe.hider.hide(texts[0], tv.session())
t_first = time.perf_counter() - t2
for t in texts[1:]:
    pipe.hider.hide(t, tv.session())
rss_after = proc.memory_info().rss
print(json.dumps(dict(import_s=t_import, model_load_s=t_load, first_hide_s=t_first,
      rss_start_mb=rss0/2**20, rss_loaded_mb=rss_loaded/2**20, rss_after_60_mb=rss_after/2**20)))
"""


class Stages:
    """Accumulates time per stage by wrapping bound methods on one Hider."""

    def __init__(self):
        self.acc = {}
        self._depth = {}

    def wrap(self, obj, attr, label):
        fn = getattr(obj, attr)

        def timed(*a, **k):
            depth = self._depth.get(label, 0)
            self._depth[label] = depth + 1
            t = time.perf_counter()
            try:
                return fn(*a, **k)
            finally:
                if depth == 0:             # outermost call only (assign nests)
                    self.acc[label] = self.acc.get(label, 0.0) + time.perf_counter() - t
                self._depth[label] = depth

        setattr(obj, attr, timed)

    def reset(self):
        self.acc = {}


def build_prompt(rng, pool, target_words):
    """Whole prompts joined until the word count reaches the target."""

    parts, words = [], 0
    entities = 0

    while words < target_words:
        item = rng.choice(pool)
        parts.append(item["text"])
        words += len(item["text"].split())
        entities += len(item["entities"])

    return "\n\n".join(parts), words, entities


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--detector", default=None, choices=["model", "regex"])
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config)
    backend = args.detector or cfg.get("detector", "model")
    pc = cfg["perf"]
    out = results_dir(cfg, "perf")
    rng = random.Random(cfg.get("seed", 7))

    from hide_seek.seek import restore

    try:
        import onnxruntime
        ort_version = onnxruntime.__version__
    except Exception:
        ort_version = None

    meta = {
        "backend": backend, "python": platform.python_version(),
        "platform": platform.platform(), "processor": platform.processor(),
        "cpu_count": os.cpu_count(), "onnxruntime": ort_version,
    }
    print(meta)

    pool = [r for r in read_jsonl(data_path(cfg, "detection"))
            if r["set"] in ("typed", "mixed", "hard_negative")]
    pool += read_jsonl(data_path(cfg, "prompts"))

    lengths = pc["lengths_words"][:3] if args.quick else pc["lengths_words"]
    repeats = 8 if args.quick else pc["repeats"]

    # ------------------------------------------------------------ latency
    pipe = NewPipeline(backend, cfg.get("sensitivity", 0.5), None)
    stages = Stages()
    stages.wrap(pipe.hider, "_format_spans", "format_rules")
    stages.wrap(pipe.hider, "_detect", "model")
    stages.wrap(pipe.hider, "_detect_spans", "detect_total")

    old = OldPipeline(backend) if pc.get("include_old_pipeline", True) else None
    tv = TempVault()

    latency_rows = []
    print(f"\n{'words':>6} {'hide p50':>9} {'p95':>8} {'p99':>8} {'restore p50':>12} "
          f"{'old p50':>9}   stage share of hide (format / model / cleanup / fakes+vault / other)")

    for target in lengths:
        prompts = [build_prompt(rng, pool, target) for _ in range(repeats + pc["warmup"])]

        hide_t, restore_t, old_t = [], [], []
        stage_tot = {"format_rules": 0.0, "model": 0.0, "span_cleanup": 0.0,
                     "fakes_and_vault": 0.0, "other": 0.0}
        n_words = n_chars = n_ent = 0

        for i, (text, words, ents) in enumerate(prompts):
            session = tv.session()
            assign = Stages()
            assign.wrap(session, "assign", "assign")
            stages.reset()

            t = time.perf_counter()
            masked, _ = pipe.hider.hide(text, session)
            total = time.perf_counter() - t

            t = time.perf_counter()
            restore(masked, session)
            rt = time.perf_counter() - t

            ot = None
            if old is not None:
                t = time.perf_counter()
                old.redact(text)
                ot = time.perf_counter() - t

            if i < pc["warmup"]:
                continue

            hide_t.append(total)
            restore_t.append(rt)
            if ot is not None:
                old_t.append(ot)

            s = stages.acc
            fmt, mdl = s.get("format_rules", 0.0), s.get("model", 0.0)
            cleanup = max(0.0, s.get("detect_total", 0.0) - mdl)
            fv = assign.acc.get("assign", 0.0)
            stage_tot["format_rules"] += fmt
            stage_tot["model"] += mdl
            stage_tot["span_cleanup"] += cleanup
            stage_tot["fakes_and_vault"] += fv
            stage_tot["other"] += max(0.0, total - fmt - mdl - cleanup - fv)
            n_words += words
            n_chars += len(text)
            n_ent += ents

        h = summarize_times(hide_t)
        r = summarize_times(restore_t)
        o = summarize_times(old_t) if old_t else {}
        denom = sum(stage_tot.values()) or 1.0
        shares = {k: v / denom for k, v in stage_tot.items()}

        row = {
            "target_words": target, "mean_words": n_words / repeats,
            "mean_chars": n_chars / repeats, "mean_entities": n_ent / repeats,
            **{f"hide_{k}": v for k, v in h.items()},
            **{f"restore_{k}": v for k, v in r.items()},
            **{f"old_{k}": v for k, v in o.items()},
            **{f"stage_{k}_share": v for k, v in shares.items()},
            **{f"stage_{k}_ms": v / repeats * 1000 for k, v in stage_tot.items()},
        }
        latency_rows.append(row)
        print(f"{target:>6} {h['p50_ms']:>8.1f}ms {h['p95_ms']:>7.1f} {h['p99_ms']:>7.1f} "
              f"{r['p50_ms']:>11.2f}ms {o.get('p50_ms', float('nan')):>8.1f}   "
              + " / ".join(f"{shares[k] * 100:4.0f}%" for k in stage_tot))

    with open(os.path.join(out, "latency.csv"), "w", newline="", encoding="utf-8") as handle:
        w = csv.DictWriter(handle, fieldnames=list(latency_rows[0]))
        w.writeheader()
        w.writerows(latency_rows)

    # --------------------------------------------------------- throughput
    print("\nthroughput (threads share one pipeline and vault)")
    medium = [build_prompt(rng, pool, 100)[0] for _ in range(40)]
    clean = NewPipeline(backend, cfg.get("sensitivity", 0.5), None)   # no timing wrappers
    tv2 = TempVault()
    throughput_rows = []
    levels = pc["concurrency"][:3] if args.quick else pc["concurrency"]
    per_thread = 8 if args.quick else pc["prompts_per_thread"]

    for c in levels:
        lat, errors = [], []
        lock = threading.Lock()

        def worker(seed):
            local = random.Random(seed)
            mine = []
            try:
                for _ in range(per_thread):
                    text = local.choice(medium)
                    session = tv2.session()
                    t = time.perf_counter()
                    clean.hider.hide(text, session)
                    mine.append(time.perf_counter() - t)
            except Exception as exc:                  # noqa: BLE001
                errors.append(repr(exc))
            with lock:
                lat.extend(mine)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(c)]
        t0 = time.perf_counter()
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        wall = time.perf_counter() - t0
        s = summarize_times(lat)
        row = {"threads": c, "prompts": len(lat), "wall_s": wall,
               "prompts_per_s": len(lat) / wall, "errors": len(errors), **s}
        throughput_rows.append(row)
        print(f"  {c} thread(s): {row['prompts_per_s']:6.1f} prompts/s   "
              f"p50 {s['p50_ms']:.1f} ms   p95 {s['p95_ms']:.1f} ms   errors {len(errors)}")

    with open(os.path.join(out, "throughput.csv"), "w", newline="", encoding="utf-8") as handle:
        w = csv.DictWriter(handle, fieldnames=list(throughput_rows[0]))
        w.writeheader()
        w.writerows(throughput_rows)

    # ------------------------------------------------- cold start, memory
    print("\ncold start and memory (fresh process each time)")
    cold = []
    runs = 1 if args.quick else 3
    script = COLD_SCRIPT.format(here=HERE, backend=backend, data=data_path(cfg, "prompts"))

    for i in range(runs):
        try:
            proc = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                  text=True, cwd=CAPSTONE, timeout=600)
            if proc.returncode != 0:
                print("  cold-start run failed:", proc.stderr.strip().splitlines()[-1:])
                continue
            line = [l for l in proc.stdout.splitlines() if l.startswith("{")][-1]
            res = json.loads(line)
            cold.append(res)
            print(f"  run {i + 1}: import {res['import_s']:.2f}s  model load {res['model_load_s']:.2f}s  "
                  f"first hide {res['first_hide_s'] * 1000:.0f} ms  "
                  f"RSS {res['rss_loaded_mb']:.0f} MB loaded, {res['rss_after_60_mb']:.0f} MB after 60 prompts")
        except Exception as exc:                       # noqa: BLE001
            print("  cold-start run failed:", exc)

    write_json(os.path.join(out, "summary.json"), {
        "meta": meta, "latency": latency_rows, "throughput": throughput_rows,
        "cold_start_runs": cold,
        "note": "Cold-start runs after the first benefit from the OS file cache.",
    })
    tv.close()
    tv2.close()
    print(f"\nresults written to {out}")


if __name__ == "__main__":
    main()
