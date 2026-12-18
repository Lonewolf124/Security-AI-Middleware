"""
Benchmark A2: correctness of Hide -> Seek.

    python bench_roundtrip.py [--detector regex]

Checks, on every labelled prompt:
  1. Round trip      hide() then restore() gives back the original text,
                     character for character.
  2. Streaming       the same restore, but the masked text arrives in random
                     small chunks (a fake can be split across chunks).
  3. Multi-turn      in one chat, every turn round-trips, and a value that is
                     said again later gets the same fake and never shows in clear.
  4. Isolation       a different chat cannot restore this chat's fakes, and the
                     database file holds no plaintext original or fake.
  5. Repeat          hiding the same text twice in one chat is stable (a change
                     is allowed only when session memory catches a missed value).
"""

import argparse
import difflib
import os
import random
from collections import defaultdict

from common import (
    NewPipeline, TempVault, load_config, data_path, read_jsonl, results_dir,
    value_leaked, write_json, write_jsonl,
)


def diff_window(a, b, pad=30):
    """The first place two strings differ, with a little context."""

    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            return {"expected": a[max(0, i1 - pad):i2 + pad], "got": b[max(0, j1 - pad):j2 + pad]}

    return {}


def rate(ok, total):
    return ok / total if total else float("nan")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--detector", default=None, choices=["model", "regex"])
    args = ap.parse_args()

    cfg = load_config(args.config)
    backend = args.detector or cfg.get("detector", "model")
    out = results_dir(cfg, "roundtrip")
    rc = cfg["roundtrip"]
    rng = random.Random(cfg.get("seed", 7))

    from hide_seek.seek import StreamRestorer, restore

    pipe = NewPipeline(backend, cfg.get("sensitivity", 0.5), None)
    detection = read_jsonl(data_path(cfg, "detection"))
    prompts = read_jsonl(data_path(cfg, "prompts"))
    items = detection + prompts

    failures = []
    stats = defaultdict(int)

    tv = TempVault()

    # --- 1, 2, 5: per-prompt checks ------------------------------------------
    for item in items:
        text = item["text"]
        session = tv.session()
        masked, findings = pipe.hider.hide(text, session)

        if any(f.get("action") == "BLOCK" for f in findings):
            stats["blocked"] += 1
            continue

        changed = masked != text
        stats["prompts"] += 1
        stats["masked_prompts"] += changed

        restored, _ = restore(masked, session)
        ok = restored == text
        stats["roundtrip_ok"] += ok
        stats["roundtrip_ok_masked_only"] += ok and changed

        if not ok:
            failures.append(dict(check="roundtrip", id=item["id"], **diff_window(text, restored)))

        # streaming with random chunk boundaries
        for _ in range(rc["stream_trials"]):
            restorer = StreamRestorer(session)
            pieces, pos = [], 0
            while pos < len(masked):
                step = rng.randint(1, rc["max_chunk"])
                pieces.append(restorer.feed(masked[pos:pos + step]))
                pos += step
            pieces.append(restorer.flush())
            streamed = "".join(pieces)
            stats["stream_trials"] += 1
            if streamed == text:
                stats["stream_ok"] += 1
            else:
                failures.append(dict(check="stream", id=item["id"], chunk_max=rc["max_chunk"],
                                     **diff_window(text, streamed)))

        # Hiding the same text again in the same chat. The output may differ
        # only because session memory now catches a value the detector
        # missed the first time; anything else would be instability.
        masked2, _ = pipe.hider.hide(text, session)
        stats["repeat_trials"] += 1
        if masked2 == masked:
            stats["repeat_identical"] += 1
        else:
            before = sum(value_leaked(e["value"], masked, e["type"]) for e in item["entities"])
            after = sum(value_leaked(e["value"], masked2, e["type"]) for e in item["entities"])
            if after < before:
                stats["repeat_session_memory_catch"] += 1
            else:
                stats["repeat_unstable"] += 1
                failures.append(dict(check="repeat_unstable", id=item["id"],
                                     **diff_window(masked, masked2)))

    # --- 3: multi-turn consistency -------------------------------------------
    conversations = defaultdict(list)
    for p in prompts:
        if p["conversation"]:
            conversations[p["conversation"]].append(p)

    for conv, turns in conversations.items():
        turns.sort(key=lambda p: p["turn"])
        session = tv.session(f"conv-{conv}")
        known = {}                    # (type, value) -> surrogate after masking
        for t in turns:
            masked, _ = pipe.hider.hide(t["text"], session)
            stats["turns"] += 1
            stats["turn_roundtrip_ok"] += restore(masked, session)[0] == t["text"]

            for e in t["entities"]:
                fake = session.lookup(e["value"])
                if fake is not None:
                    known[(e["type"], e["value"])] = fake

        # Probe: say every masked value again, in a later message. Each must
        # come out as the same fake, and none may appear in clear.
        values = list(known)
        probe = "Reminder of the details so far: " + "; ".join(v for _, v in values) + "."
        masked, _ = pipe.hider.hide(probe, session)

        for (etype, value), fake in known.items():
            stats["probe_values"] += 1
            consistent = fake in masked and value not in masked
            stats["probe_consistent"] += consistent
            if not consistent:
                failures.append({"check": "multi_turn_probe", "conversation": conv,
                                 "type": etype, "value": value, "expected_fake": fake,
                                 "masked_probe": masked[:300]})

        stats["probe_roundtrip_ok"] += restore(masked, session)[0] == probe
        stats["probes"] += 1

    # --- 4: isolation and at-rest -------------------------------------------
    sample = [i for i in items if i["entities"]][:150]
    sess_a, sess_b = tv.session("iso-A"), tv.session("iso-B")
    originals, fakes = set(), set()

    for item in sample:
        masked, _ = pipe.hider.hide(item["text"], sess_a)
        cross, _ = restore(masked, sess_b)
        stats["isolation_trials"] += 1
        # B knows nothing of A's fakes, so nothing must come back.
        stats["isolation_ok"] += cross == masked
        for e in item["entities"]:
            fake = sess_a.lookup(e["value"])
            if fake:
                originals.add(e["value"])
                fakes.add(fake)

    tv.vault._db.execute("PRAGMA wal_checkpoint(FULL)")
    blob = b""
    for name in os.listdir(tv.dir):
        if name.startswith("vault.sqlite3"):
            with open(os.path.join(tv.dir, name), "rb") as handle:
                blob += handle.read()

    plain = [v for v in originals | fakes if len(v) >= 6 and v.encode() in blob]
    stats["at_rest_values_checked"] = len(originals | fakes)
    stats["at_rest_plaintext_found"] = len(plain)
    if plain:
        failures.append({"check": "at_rest", "found_in_db": plain[:20]})

    tv.close()

    summary = {
        "backend": backend,
        "prompts_checked": stats["prompts"],
        "prompts_blocked": stats["blocked"],
        "prompts_actually_masked": stats["masked_prompts"],
        "roundtrip_exact_rate": rate(stats["roundtrip_ok"], stats["prompts"]),
        "roundtrip_exact_rate_masked_prompts_only": rate(stats["roundtrip_ok_masked_only"], stats["masked_prompts"]),
        "streaming_exact_rate": rate(stats["stream_ok"], stats["stream_trials"]),
        "streaming_trials": stats["stream_trials"],
        "repeat_identical_rate": rate(stats["repeat_identical"], stats["repeat_trials"]),
        "repeat_session_memory_catches": stats["repeat_session_memory_catch"],
        "repeat_unstable": stats["repeat_unstable"],
        "multi_turn_turns": stats["turns"],
        "multi_turn_roundtrip_rate": rate(stats["turn_roundtrip_ok"], stats["turns"]),
        "multi_turn_probe_values": stats["probe_values"],
        "multi_turn_probe_consistency": rate(stats["probe_consistent"], stats["probe_values"]),
        "multi_turn_probe_roundtrip_rate": rate(stats["probe_roundtrip_ok"], stats["probes"]),
        "cross_chat_isolation_rate": rate(stats["isolation_ok"], stats["isolation_trials"]),
        "at_rest_values_checked": stats["at_rest_values_checked"],
        "at_rest_plaintext_found": stats["at_rest_plaintext_found"],
        "failures": len(failures),
    }

    write_json(os.path.join(out, "summary.json"), summary)
    write_jsonl(os.path.join(out, "failures.jsonl"), failures)

    for k, v in summary.items():
        print(f"{k:48s} {v:.4f}" if isinstance(v, float) else f"{k:48s} {v}")
    print(f"\nresults written to {out}")


if __name__ == "__main__":
    main()
