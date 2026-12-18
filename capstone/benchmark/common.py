"""
Shared helpers for every benchmark script.

The benchmark folder lives inside `capstone/` so that hide_seek, dlp_engine
and onnx_quantized_all17 import exactly as they do in the project.
"""

import json
import os
import re
import shutil
import statistics
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CAPSTONE = os.path.dirname(HERE)

for path in (CAPSTONE, HERE, os.path.join(HERE, "datasets")):
    if path not in sys.path:
        sys.path.insert(0, path)

import yaml  # noqa: E402


# ------------------------------------------------------------------ config

def load_config(path=None):
    path = path or os.path.join(HERE, "config.yaml")
    with open(path, encoding="utf-8") as handle:
        cfg = yaml.safe_load(handle)
    cfg["_path"] = path
    return cfg


def results_dir(cfg, *parts):
    base = cfg.get("results_dir", "results")
    if not os.path.isabs(base):
        base = os.path.join(HERE, base)
    path = os.path.join(base, *parts)
    os.makedirs(path, exist_ok=True)
    return path


def data_path(cfg, key):
    p = cfg["datasets"][key]
    return p if os.path.isabs(p) else os.path.join(HERE, p)


def read_jsonl(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(obj, handle, indent=2, ensure_ascii=False)


def percentile(values, q):
    if not values:
        return float("nan")
    values = sorted(values)
    k = (len(values) - 1) * q / 100
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def summarize_times(values_s):
    ms = [v * 1000 for v in values_s]
    return {
        "n": len(ms),
        "mean_ms": statistics.fmean(ms) if ms else float("nan"),
        "p50_ms": percentile(ms, 50),
        "p95_ms": percentile(ms, 95),
        "p99_ms": percentile(ms, 99),
        "max_ms": max(ms) if ms else float("nan"),
    }


def norm_value(s):
    """Letters and digits only, case-folded: how values are compared."""
    return re.sub(r"[\W_]+", "", s, flags=re.UNICODE).casefold()


# ------------------------------------------------- stand-in detector (smoke)

_PATTERNS = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("PHONE", re.compile(r"(?<![\w.])(?:\+91[ -]?)?[6-9]\d{4}[ -]?\d{5}(?!\w)")),
    ("PAN_CARD", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("IP_ADDRESS", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("PASSPORT", re.compile(r"(?<=[Pp]assport )(?:no\. |number is |: )?[A-Z]\d{7}|(?<=: )[A-Z]\d{7}\b")),
    ("VEHICLE_REG", re.compile(r"\b[A-Z]{2}[ -]?\d{2}[ -]?[A-Z]{2}[ -]?\d{4}\b")),
    ("DRIVER_LICENSE", re.compile(r"\b[A-Z]{2}[ -]?\d{2}[ -]?\d{4}[ -]?\d{7}\b")),
    ("UPI_ID", re.compile(r"[\w.]+@(?:okaxis|ybl|paytm|oksbi|okhdfcbank)\b")),
    ("DATE_OF_BIRTH", re.compile(
        r"\b\d{2}/\d{2}/\d{4}\b|\b\d{4}-\d{2}-\d{2}\b(?<!2026-\d{2}-\d{2})|"
        r"\b\d{1,2} [A-Z][a-z]+ \d{4}\b|\b[A-Z][a-z]+ \d{1,2}, \d{4}\b")),
    ("API_KEY", re.compile(r"\b(?:sk_live_|key_|tok_|pk_prod_|api-)[A-Za-z0-9]{20,}")),
    ("PASSWORD", re.compile(r"(?<=password: )\S+|(?<=password is )[^\s,]+|(?<=_PASSWORD=)\S+|(?<=pwd )\S+|(?<=pass - )\S+|(?<=DB_PASSWD=)\S+")),
    ("ADDRESS", re.compile(r"(?:Flat \d+|House No\. \d+|\d+)(?:, [A-Z][\w ]+)+,? [A-Z][a-z]+ \d{6}")),
]


def _standin_detect_factory():
    from values import FIRST, LAST

    name = re.compile(r"\b(?:%s) (?:%s)\b" % ("|".join(FIRST), "|".join(LAST)))
    user = re.compile(r"(?<=username: )\S+|(?<=user=)[\w.]+(?=;|\s|$)|(?<=Login as )\w[\w.]*|(?<=account )\w+_\d+|(?<=user )\w[\w.]+(?= from)")

    def detect(text):
        found = []
        for entity_type, pattern in _PATTERNS:
            for m in pattern.finditer(text):
                found.append({"start": m.start(), "end": m.end(), "type": entity_type})
        for m in name.finditer(text):
            found.append({"start": m.start(), "end": m.end(), "type": "PERSON_NAME"})
        for m in user.finditer(text):
            found.append({"start": m.start(), "end": m.end(), "type": "USERNAME"})
        return found

    return detect


# --------------------------------------------------------- pipelines

class NewPipeline:
    """hide_seek with a detector backend, plus the helpers the benchmarks need."""

    def __init__(self, backend="model", sensitivity=0.5, types=None):
        from hide_seek.hide import Hider

        self.backend = backend
        self.sensitivity = sensitivity

        if backend == "model":
            self.hider = Hider.default(sensitivity=sensitivity, types=types)
        elif backend == "regex":
            from dlp_engine.detectors import PATTERNS

            self.hider = Hider(
                _standin_detect_factory(), None,
                [(r["type"], r["pattern"]) for r in PATTERNS if r["type"] != "PRIVATE_KEY"],
                types,
            )
        else:
            raise ValueError(f"unknown detector backend {backend!r}")

    def spans(self, text):
        """
        The spans Hide would mask in a fresh chat: format rules + detector,
        type filter, overlap resolution. It mirrors Hider.hide() without the
        session memory, so it measures the detector, not the vault. It uses
        Hider internals; if the project renames them this raises, and the
        leak numbers (which use only the public hide()) still work.
        """

        from hide_seek.hide import resolve_overlaps

        h = self.hider
        spans = h._format_spans(text)
        spans += h._detect_spans(text)

        if h._types is not None:
            spans = [s for s in spans if s.type in h._types]

        return [(s.start, s.end, s.type) for s in resolve_overlaps(spans)]


class OldPipeline:
    """The original one-way redaction (dlp_engine): tags, no fakes."""

    def __init__(self, backend="model"):
        self.backend = backend
        from dlp_engine.detectors import PATTERNS, detect_and_redact

        self._patterns = PATTERNS
        self._regex_redact = detect_and_redact

        if backend == "model":
            from dlp_engine import engine

            self._inspect = engine.inspect
            self._pii = engine.pii_model
        else:
            self._inspect = None
            self._detect = _standin_detect_factory()

    def redact(self, text):
        """Return the text as the old proxy would have forwarded it."""

        if self._inspect is not None:
            return self._inspect(text)[0]

        redacted, _ = self._regex_redact(text)
        out, last = [], 0
        for e in sorted(self._detect(redacted), key=lambda e: e["start"]):
            if e["start"] < last:
                continue
            out.append(redacted[last:e["start"]])
            out.append(f"[{e['type']}_REDACTED]")
            last = e["end"]
        out.append(redacted[last:])
        return "".join(out)

    def spans(self, text):
        """Approximate spans: regex rules plus the raw model detections."""

        spans = []
        for rule in self._patterns:
            for m in rule["pattern"].finditer(text):
                spans.append((m.start(), m.end(), rule["type"]))

        raw = self._pii.detect(text) if self._inspect is not None else self._detect(text)

        for e in raw:
            if not any(e["start"] < s[1] and s[0] < e["end"] for s in spans):
                spans.append((e["start"], e["end"], e["type"]))

        return sorted(spans)


# ------------------------------------------------------------------ vault

class TempVault:
    """A throw-away vault in a temp folder (or a persistent one)."""

    def __init__(self, directory=None, fresh=False):
        from hide_seek.vault import Vault

        self.persistent = directory is not None
        self.dir = directory or tempfile.mkdtemp(prefix="hs_bench_")

        if fresh and os.path.isdir(self.dir):
            shutil.rmtree(self.dir)

        os.makedirs(self.dir, exist_ok=True)

        self.vault = Vault(
            os.path.join(self.dir, "vault.sqlite3"),
            os.path.join(self.dir, "vault.key"),
        )
        self._n = 0

    def session(self, conversation_id=None):
        if conversation_id is None:
            self._n += 1
            conversation_id = f"bench-{self._n}"
        return self.vault.session("bench", "", conversation_id)

    def close(self):
        self.vault.close()
        if not self.persistent:
            shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def hide_fresh(pipeline, tv, text):
    """Hide one prompt in an empty chat; returns (masked, findings, session)."""

    session = tv.session()
    masked, findings = pipeline.hider.hide(text, session)
    return masked, findings, session


# Types the provider may see re-spaced or re-punctuated ("9876 5432 1011"),
# so a leak is also looked for on letters and digits only.
_SEPARABLE = {"AADHAAR", "CREDIT_CARD", "PHONE", "SSN", "PAN_CARD", "PASSPORT",
              "DRIVER_LICENSE", "VEHICLE_REG"}


def value_leaked(value, masked_text, entity_type=None):
    """
    Is this private value still readable in the masked text? Exact match
    always counts; for ID-like types a re-spaced copy counts too. Names and
    other free text are matched exactly, so a name that survives inside an
    email address the profile chose not to mask is not charged to the name.
    """

    if value in masked_text:
        return True

    if entity_type in _SEPARABLE:
        key = norm_value(value)
        return len(key) >= 6 and key in norm_value(masked_text)

    return False


def timer():
    return time.perf_counter()
