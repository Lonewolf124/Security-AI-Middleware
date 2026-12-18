# Architecture

How the prompt DLP proxy is built, and why it is built this way.

Written for someone joining the project. Read
`capstone/hide_seek/README.md` for how to run it and what its current
limitations are; this document covers structure and reasoning. The decision
log in section 10 is the part that explains *why*, and it records the
alternatives that were rejected so they are not relitigated by accident.

Status date: 2026-12-01.

---

## 1. The problem

People paste private data into AI chat assistants. Once a prompt reaches the
provider, it is stored, and anything in it is out of the organisation's
control.

A one-way redactor solves the privacy half and breaks the usefulness half: if
the provider receives `[PERSON_NAME_REDACTED]`, the answer is about a
placeholder. The user then either works around the tool or stops using it.

So the system has two requirements that pull against each other:

1. The provider must never receive a real private value.
2. The user must receive an answer that is as useful as the unmasked one.

Everything below follows from trying to satisfy both at once.

---

## 2. Two pipelines, one current

The repository contains two generations. Knowing which is which avoids a lot
of confusion.

| | `dlp_engine` + `mitm_dlp.py` | `hide_seek` + `mitm_has.py` |
|---|---|---|
| Generation | first (v1) | current |
| Masking | one-way tags, `[TYPE_REDACTED]` | reversible realistic surrogates |
| Reply | shows the tag | real values restored |
| Providers | ChatGPT, Claude (pre-October 2026 interface) | claude.ai (current interface) |
| Status | superseded on claude.ai — it matches the old address and therefore masks nothing there | in use |

`dlp_engine` is **not dead code**: `hide_seek` reuses its regex detectors and
its ONNX model wrapper. What is superseded is the one-way masking policy and
the provider addresses, not the detection layer.

Any document in this project dated before November 2026 — the Phase 1 report,
the slide deck, the flowcharts — describes the v1 architecture only.

---

## 3. The request path (Hide)

```
user types a prompt
        |
        v
  mitmproxy  ──────────────────  capstone/mitm_has.py
        |                        loads the addon
        v
  HideSeekAddon.request          hide_seek/proxy.py
        |
        +-- which provider and which request role?
        |     hide_seek/providers/claude_rpc.py   (protobuf over Connect RPC)
        |     hide_seek/providers/claude_web.py   (earlier JSON interface)
        |
        +-- not a conversation request  ->  pass through untouched
        |
        v
  Hider.hide(text, session)      hide_seek/hide.py
        |
        +-- 1. format rules        dlp_engine/detectors.py
        +-- 2. ONNX model          hide_seek/detector.py
        +-- 3. span cleanup        hide_seek/spans.py
        +-- 4. session memory      hide_seek/matching.py
        +-- 5. overlap resolution  hide_seek/hide.py
        |
        v
  surrogate per span             hide_seek/surrogates.py
  recorded in the vault          hide_seek/vault.py
        |
        v
  decision: ALLOW / MASK / BLOCK
        |
        v
  rewritten request body  ->  provider
```

### The three detection sources

They are combined by **union** — a value found by any one of them is masked.
Recall is what matters (section 10, D4), so nothing vetoes anything else.

| Source | Finds | Nature |
|---|---|---|
| Format rules (`dlp_engine/detectors.py`) | AWS and GitHub keys, whole PEM private-key blocks, Aadhaar and card numbers that pass their checksum | deterministic |
| ONNX token classifier (`hide_seek/detector.py`) | the trained entity types, scanned in overlapping windows | probabilistic |
| Session memory (`hide_seek/matching.py`) | any value already masked in this conversation, wherever it reappears | exact, from the vault |

Order matters. `dlp_engine/engine.py` runs the regex pass first, carves out the
regions it has already replaced, and runs the model **only on untouched text**
— so the model never re-analyses a placeholder, and a deterministic type is
never left to a probabilistic decision.

### Session memory is what makes the first mention the only risk

Once a value has been masked in a conversation, `matching.py` recognises it
everywhere it reappears — tolerant of case, whitespace and, for IDs and phone
numbers, separators (`[\s\-.]{0,2}` between characters). It also handles
Markdown escaping of `_` and `*`, because providers escape those in output.

The consequence is worth stating plainly: **only the first mention of a value
depends on the model.** If the model misses it there, it leaks; every
subsequent mention is caught. This is why detector recall is the dominant
quality metric, and why the first-mention case is measured separately.

### Span cleanup

Raw model output is not usable as-is. `spans.py` repairs three failure modes
before anything is masked:

- A detection covering only part of a value is widened to the whole value —
  but widening crosses only `.@-_+`, never `:` or `=`, so the key in
  `password=hunter2` is never swallowed along with its value.
- Two detections separated by a single character from `-_.@:/+!#$%&*=` are
  one value the model split in two (`Str0ngPass` + `!` + `99`).
- Detections are trimmed to whole tokens, and spans below `MIN_VALUE_LEN` or
  covering less than `MIN_TOKEN_COVERAGE` of a token are dropped.

Overlaps are then resolved by `Span.priority`, with the longer span winning a
tie.

### The decision rule

`HideSeekAddon._decide` in `proxy.py`:

| Findings | Decision | Effect |
|---|---|---|
| none | `ALLOW` | body forwarded unchanged — not even re-serialised |
| any finding whose action is `BLOCK` (today: a private-key block) | `BLOCK` | HTTP 403, no upstream connection opened |
| otherwise | `MASK` | rewritten body forwarded |

**Inspection failure is a block, not a pass.** Any exception inside the hide
path returns HTTP 502 and the turn never leaves the machine
(`proxy.py`, `_inspection_failed`). A request that cannot be inspected is
refused.

---

## 4. The response path (Seek)

Restoration happens in three places because text comes back in three shapes.

```
provider reply
      |
      +-- streamed, uncompressed        responseheaders -> SSERestorer
      |     (text/event-stream)          hide_seek/seek.py
      |
      +-- streamed, protobuf frames     responseheaders -> TimelineRestorer
      |     (application/connect+proto)  providers/claude_rpc.py
      |
      +-- buffered JSON                 response -> restore_json
            (history, titles, lists)     hide_seek/seek.py
      |
      v
real values on screen; the provider's copy still holds only surrogates
```

Streaming restoration cannot work chunk by chunk naively, because a surrogate
can be split across chunk boundaries. `StreamRestorer` keeps a tail buffer:
`feed()` returns everything that is safe to emit, `flush()` releases the
remainder at end of stream. `restore()` is `feed` + `flush` for the buffered
case.

Compressed streams are not rewritten frame by frame. For the JSON interface
the request asks for `accept-encoding: identity` so the stream arrives
uncompressed; where that is not possible the whole response is handled in
`response()` instead.

Two surfaces beyond the live reply are also restored, because otherwise the
user sees surrogates in their own history: conversation titles and sidebar
listings (`_restore_conversation_list`), and loaded conversation timelines.

---

## 5. The vault

`hide_seek/vault.py`. SQLite plus Fernet, at `hide_seek/data/` by default
(git-ignored).

```sql
sessions (provider, org_id, conversation_id)  UNIQUE together
mappings (session_id, entity_type, idx, value_hmac, value_enc, surrogate_enc)
         UNIQUE (session_id, entity_type, idx)
         UNIQUE (session_id, value_hmac)
```

Design points that are not obvious from the schema:

- **Values and surrogates are encrypted at rest** (`value_enc`,
  `surrogate_enc`). Lookup happens through `value_hmac`, a keyed HMAC of the
  Unicode-normalised value — so the database can be searched by value without
  storing any value in plaintext.
- `UNIQUE (session_id, value_hmac)` is what makes masking **consistent within a
  conversation**: the same value always gets the same surrogate.
- `UNIQUE (session_id, entity_type, idx)` gives each masked value a stable
  index, which is what the `[ADDRESS_1]` fallback placeholders are numbered
  from.
- Surrogate collisions are retried up to `SURROGATE_ATTEMPTS` (20) so two
  different values never share a fake inside one conversation.
- Sessions idle longer than `HAS_SESSION_TTL_DAYS` (default 30) are purged at
  start-up.

**Anyone holding both `vault.sqlite3` and `vault.key` can read every masked
value.** That is the security boundary; it is stated here and in the module
README rather than implied.

Scope is currently **per conversation**: the same real value gets a different
surrogate in a different chat. Section 10, D11 records why that is changing.

---

## 6. Surrogates

`hide_seek/surrogates.py`. For a detected value, produce a random fake of the
same kind and shape. No model, no network, `secrets.SystemRandom` for
randomness.

The shape requirement is the whole point: a masked phone number must still
look like a phone number, or the provider's answer degrades in a different
way than a tag would. Where a type has no generator, `generate()` returns
`None` and the vault falls back to an indexed placeholder such as
`[ADDRESS_1]` — honest degradation rather than a wrong-shaped fake.

The cost of realistic fakes is inherent and cannot be engineered away:
anything the AI *derives* from a fake is wrong in a way restoration does not
repair — last four digits, initials, whether an ID validates, arithmetic on a
masked amount. The text comes back correct and the conclusion stays wrong.

---

## 7. The detector model

`capstone/onnx_quantized_all17/`, wrapped by `hide_seek/detector.py`.

| | |
|---|---|
| Base | `google/muril-base-cased` (Apache-2.0), chosen for Indian languages **including transliterated text** — the Hinglish case the proxy sees constantly |
| Task | BIO token classification, `O` + 2 per entity type |
| Current deployment | 17 entity types, 35 output classes, INT8 ONNX |
| Sequence length | 512, overlapping windows for longer text |
| Runtime | onnxruntime, CPU only |
| Vocabulary | 197,285 tokens |
| Embedding parameters | 151.5M of ~236M — **64% of the model is a vocabulary table** |
| Quantised model on disk | 238 MB |

### The sensitivity dial

`PIIModel.detect` takes the most likely label per token. `Detector` reads the
same per-token probabilities and lets one number decide how readily a doubtful
token counts as private:

- `0.5` — the model's own choice, identical to argmax
- above `0.5` — also flag tokens the model was unsure about: fewer misses,
  more ordinary words masked
- below `0.5` — only what the model is confident about

Bounded by `MAX_NOTHING_CUTOFF` (0.98) and `MAX_LABEL_FLOOR` (0.90) so the
extremes stay sane. Exposed as `HAS_SENSITIVITY`; default 0.5, for the reason
in D8.

### Masking profiles

`config.mask_types()` reads `HAS_PROFILE` (`credentials`, `financial`,
`government_id`, `contact`, `identity`, joined with `+`, or `all`) or an
explicit `HAS_MASK_TYPES` list. Values already masked in a conversation stay
masked whatever the current setting — otherwise the same value would go out
both ways within one chat.

---

## 8. Measured behaviour

From 300 synthetic grading prompts in three sets, one empty conversation per
prompt so session memory cannot hide a missed first mention. Sensitivity 0.5,
all types masked. Full tables in `capstone/hide_seek/README.md`.

| | Primary | Holdout | Multilingual |
|---|---|---|---|
| Sensitive values still readable after masking | 5.3–6.0% | 5.4% | 5.7% |
| Same, for v1 one-way redaction | 2.1% | 9.2% | 9.3% |
| Clean prompts altered (nothing private, something masked anyway) | 7 of 19 | 8 of 19 | 6 of 21 |
| Restored reply identical to the original | 100% | 100% | 100% |

Masking costs 60–69 ms per prompt at the 95th percentile on CPU.

Two things are **not** measured yet, and are not claimed:

- Answer quality with fakes compared with tags. This is the headline premise of
  the whole design and it has no number behind it. It cannot be measured
  through the proxy (D9).
- History correctness — consistency across turns and across conversations.

---

## 9. Deployment shape

Today: an intercepting proxy. mitmproxy sits in the browser's path, the
mitmproxy CA must be trusted, and traffic for the provider's hosts is directed
to `127.0.0.1:8888`.

This depends on undocumented provider formats. claude.ai changed its interface
between October and November 2026 — messages moved to protobuf over
`/claudeai-rpc/` — and the v1 proxy silently stopped masking anything, with no
error. That incident is the reason for several otherwise paranoid-looking
choices in this architecture: failing closed, and the planned conformance
self-test in D16.

The planned second shape is a **gateway**: applications call our endpoint and
we call the provider. It only covers software whose base URL can be
reconfigured, but it uses documented APIs, needs no certificate trust, and is
immune to interface drift. See D15.

---

## 10. Decision log

Each entry records what was decided, what was rejected, and what evidence
supports it. Status distinguishes what is built from what is only agreed.

### D1 — Reversible surrogates instead of one-way tags
**2026-11 · Implemented**
Rejected: one-way `[TYPE_REDACTED]` masking (v1, still in `mitm_dlp.py`).
A tag protects the value and destroys the answer; the user routes around the
tool. A realistic fake preserves the shape the model reasons about, and the
real value is restored on the way back, so the user never sees the fake.
Cost accepted: anything derived from a fake is unrecoverable (section 6), and
a false positive is no longer visible to the user — which is a feature for
usability and a hazard for trust.

### D2 — Fail closed on inspection error
**2026-11 · Implemented** (`proxy.py`, `_inspection_failed`)
Rejected: forwarding a request that could not be inspected.
A DLP component that fails open is worse than none, because it reports success.
The October-to-November silent failure is the concrete case: masking stopped
and nothing said so.

### D3 — Rules first, model only on untouched text
**2026-10 · Implemented** (`dlp_engine/engine.py`)
Rejected: running both over the whole text and merging.
Deterministic types (checksummed IDs, vendor key prefixes) should never be
left to a probabilistic decision, and the model must not re-analyse text the
regex pass has already replaced.

### D4 — Recall weighted above precision
**2026-11 · Implemented** (`detector.py`; the v2 notebook selects checkpoints
on recall, not F1)
Because masking is reversible, a wrongly masked word is restored in the reply
and costs only answer quality. A missed value is a leak — and because fakes
look real, an invisible one. Optimising F1 lets a precision gain hide a recall
loss; optimising recall directly does not.

### D5 — Per-conversation vault, encrypted, HMAC-indexed
**2026-11 · Implemented** (`vault.py`)
Rejected: in-memory mapping (lost on restart, and the provider's copy is not),
and plaintext storage (searchable, but then the database is the breach).
HMAC lookup over encrypted values gives consistency without a plaintext index.

### D6 — Surrogates generated locally, no model and no network
**2026-11 · Implemented** (`surrogates.py`)
The Hide-and-Seek paper (Chen et al., 2023) uses two fine-tuned models. Code
generators plus a lookup table give the same reversibility on CPU, with no
second model to ship and no possibility of a generator leaking a value.

### D7 — A span-cleanup layer between the model and masking
**2026-11 · Implemented** (`spans.py`)
Rejected: trusting raw BIO output.
The model splits values, covers them partially, and crosses token boundaries.
Repairing that in one place is cheaper than making every consumer defensive.
Note this layer exists *because* of the BIO output format — D14 would remove
the need for most of it.

### D8 — Sensitivity stays at 0.5 for this model
**2026-11 · Implemented**
Measured on the 300 grading prompts: raising 0.5 → 0.85 cut leaked values from
24 to 19, but clean prompts altered rose from 21 to 40 of 59, extra values
masked rose from 68 to 205, and exact round trips fell below 100% on the
multilingual set. The dial is expected to pay off on a retrained detector; on
this one it trades badly.

### D9 — Answer-quality grading runs against the API, never through the proxy
**2026-10 · Implemented in the harness**
It compares the answer to the original prompt with the answer to the masked
prompt. The proxy exists to stop the original prompt reaching the model, so the
baseline leg is unobtainable through it. This is the proxy working as designed,
not a tooling limitation.

### D10 — Eight entity types move out of the model into rules and gazetteers
**2026-12-01 · Decided, not yet built**
IFSC, Aadhaar, credit card, PAN, GSTIN, voter ID, vehicle registration and
UPI ID are decidable deterministically — closed published sets, checksums, or
fixed formats with published prefix tables. Every valid IFSC code is public
(RBI NEFT/RTGS lists). Training a probabilistic model on them spends capacity
on the wrong problem, and the model will never match a lookup's precision.
Consequence: the model's real job is the context-dependent labels — person,
organisation, address, date of birth, username, password, secret, bank
account. Bank account becomes the hardest label in the set, because it has no
checksum and no closed set and its length collides with phone, Aadhaar, SSN
and card numbers.

### D11 — Surrogate scope widens from per-conversation to per project or user
**2026-12-01 · Decided, not yet built**
Rejected: keeping per-conversation scope, which has better privacy properties.
Per-conversation scope gives the same real value a *different* surrogate in
every chat. When a user asks the assistant to recall several past
conversations, it sees one person as several and answers confidently wrong —
and restoration cannot repair reasoning that already happened. Correctness wins.
The cost is explicit and must not be hidden: consistent surrogates let the
provider link a user's conversations by the fake values. Per-conversation stays
available as a hardening mode for anyone who prefers the trade.
Also required: restoration currently resolves only the current conversation's
session, so surrogates recalled from other chats resolve to nothing and would
be shown as if real. A cross-session reverse index is part of this change.

### D12 — Per-type thresholds replace the single global dial
**2026-12-01 · Decided, not yet built**
One dial moves every type at once, which is why D8's measurement trades badly.
`PASSWORD` and `SECRET` should fire on weak evidence — a miss is a leak, a
false positive is restored. `ORG_NAME` and `PERSON_NAME` should demand more,
because they drive the false-alarm rate on clean prompts. `HAS_SENSITIVITY`
stays as the user-facing control, as a multiplier over a per-type vector.
Caveat recorded with the decision: the current validation split has five
instances for several labels, which is not enough to fit a threshold. A
calibration split is a prerequisite.

### D13 — Keep MuRIL; prune the vocabulary
**2026-12-01 · Decided, not yet built**
Rejected: switching to mDeBERTa-v3 or XLM-R. Both are stronger general
multilingual encoders, neither has transliteration-specific pretraining, and
Hinglish is a primary case. Keeping the backbone also means any measured gain
is attributable to data rather than architecture.
64% of the model is a vocabulary table covering 17 Indian languages; the
product supports Latin and Devanagari. Pruning to the reachable subword set
cuts roughly 236M parameters to ~125M with no accuracy loss on supported
scripts, verifiable by a token-identity test. Distillation and quantisation
come after, measured per type — aggregate-only measurement is how a credential
label silently dies.

### D14 — Publish a type-confusion cost matrix, not a type-accuracy number
**2026-12-01 · Decided, not yet built**
"Distinguishes every PII type perfectly" is not a reachable claim. Measured on
the v2 training corpus, 73.8% of numeric spans share a digit-count signature
with another label: a 12-digit number is a phone, an Aadhaar or a bank account;
16 digits is a card or a bank account; 9 digits is an SSN or a bank account.
A human with only the string cannot always decide either.
But confusion cost is not uniform. Two types that are both masked and both
restored cost nothing measurable; cost appears only when the confusion changes
the surrogate's *shape* or the *policy*. So the model is split into a
span-and-coarse head held to a high gate and a fine head allowed to err inside
its group, and the published figure is the cost distribution rather than an
accuracy percentage. The coarse classes are grouped by surrogate format and
policy, not by semantics — because the dominant collisions above cross
semantic boundaries.

### D15 — Providers become data, not code
**2026-12-01 · Decided, not yet built**
Today a provider is a Python module. At dozens of providers that does not
scale, and every adapter is a place where masking can stop working silently.
Target: a small closed set of transport handlers (JSON+SSE and protobuf exist;
WebSocket, form-encoded RPC and multipart are needed) plus a declarative
descriptor per product giving hosts, path roles, and locators for the prompt,
the conversation id and the reply. Proof obligation: port `claude_web` and
`claude_rpc` to descriptors — if the schema cannot express the provider we
already support, it is wrong.

### D16 — Conformance self-test per provider, with automatic degradation
**2026-12-01 · Decided, not yet built**
The engineering answer to the silent-failure incident in section 9. Each
provider gets a daily synthetic check: send a known fake value through the
real product, assert it was masked and restored. A failing provider is marked
degraded and its policy drops automatically to block or notify. Never fail
open.

---

## 11. Where to look next

| Question | File |
|---|---|
| How do I run it? | `capstone/hide_seek/README.md` |
| What is currently broken or unsupported? | same, "Known limitations" |
| What was masked in a conversation? | `python -m hide_seek.audit` |
| How are decisions logged at runtime? | `hide_seek/proxy.py`, `_decide` |
| What does the regex layer catch? | `capstone/dlp_engine/detectors.py` |
| What do the tests cover? | `capstone/test_hide_seek.py`, `test_claude_rpc.py` |

Tests: `python -m unittest test_hide_seek test_claude_rpc` from `capstone/`.
Tests needing the ONNX model skip if it is absent.
