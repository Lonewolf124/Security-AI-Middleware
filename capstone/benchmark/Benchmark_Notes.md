# Benchmark A – AI Prompt DLP Evaluation

## 1. Overview

Benchmark A evaluates the AI Prompt DLP system, which detects sensitive information in user prompts and protects it through reversible masking.

It evaluates three areas:

| Benchmark | Purpose |
|---|---|
| Detection | Measures how accurately sensitive information is identified and masked. |
| Roundtrip | Tests whether original values are correctly restored after masking. |
| Performance | Measures execution time and resource usage. |

Benchmark A uses the local detection pipeline. It does not require an external LLM API.

## 2. Project Structure

```text
benchmark/
├── bench_detection.py
├── bench_roundtrip.py
├── bench_perf.py
├── common.py
├── config.yaml
├── requirements.txt
├── datasets/
│   ├── generate.py
│   └── values.py
└── results/
    └── detection/
        ├── summary.csv
        ├── summary.json
        ├── sweep.csv
        ├── profiles.csv
        ├── per_type_hide_seek.csv
        └── per_type_old.csv
```

Generated datasets and temporary files are not included in the repository. They can be recreated locally.

## 3. Detection Benchmark Results

### 3.1 Evaluation setup

The detection evaluation used:

- Detection backend: ONNX model (`model`)
- Total prompts: 548
- Labelled sensitive values: 949
- Clean prompts: 104
- Default sensitivity: 0.5
- Comparison: New reversible masking system vs. old one-way redaction system.

The evaluation measures detection quality, missed sensitive values, and unnecessary replacements.

### 3.2 Overall results

| Metric | New reversible masking | Old redaction |
|---|---:|---:|
| Precision | 58.65% | 47.49% |
| Recall | 85.77% | 78.71% |
| F1-score | 69.66% | 59.24% |
| Strict precision | 54.68% | 40.05% |
| Strict recall | 79.98% | 66.39% |
| Strict F1-score | 64.96% | 49.96% |
| Coverage recall | 98.63% | 90.41% |
| Values leaked | 8 | 48 |
| Leak rate | 0.84% | 5.06% |
| Extra false-positive spans | 574 | 826 |
| Clean prompts altered | 43 / 104 | 44 / 104 |
| False-alarm rate | 41.35% | 42.31% |

**Key observations**

- The new system achieved higher precision, recall and F1-score than the old system.
- The number of leaked sensitive values decreased from 48 to 8.
- The measured leak rate decreased from 5.06% to 0.84%.
- The new system also produced fewer extra false-positive spans.
- False alarms remain an area requiring improvement.

### 3.3 Results by prompt category

| Category | New leak rate | Old leak rate |
|---|---:|---:|
| Typed | 1.71% | 1.71% |
| Mixed | 0.68% | 0.34% |
| Long | 0% | 34.45% |
| Late entities | 0% | 60.61% |
| Task prompts | 0.66% | 0.66% |

The largest differences were observed in long prompts and prompts containing sensitive entities later in the text.

### 3.4 Sensitivity analysis

Sensitivity controls how readily the detector accepts uncertain candidate entities.

A higher sensitivity can detect more uncertain values, but it can also increase false positives.

| Sensitivity | Precision | Recall | F1-score | Leak rate | Values leaked | Clean prompts altered |
|---|---:|---:|---:|---:|---:|---:|
| 0.30 | 62.06% | 85.67% | 71.98% | 1.37% | 13 | 42 |
| 0.50 | 58.65% | 85.77% | 69.66% | 0.84% | 8 | 43 |
| 0.70 | 48.45% | 85.67% | 61.90% | 0.84% | 8 | 47 |
| 0.85 | 38.28% | 85.67% | 52.91% | 0.74% | 7 | 53 |

**Observation:** Increasing sensitivity reduced leakage slightly, but also reduced precision and increased unnecessary alterations. A sensitivity of 0.5 provided a balance between detection quality and false alarms in this evaluation.

### 3.5 Results by detection profile

| Profile | Precision | Recall | F1-score | Leak rate |
|---|---:|---:|---:|---:|
| All | 58.65% | 85.77% | 69.66% | 0.84% |
| Credentials | 48.01% | 94.01% | 63.56% | 2.40% |
| Financial | 56.79% | 86.79% | 68.66% | 13.21% |
| Government ID | 54.38% | 65.92% | 59.60% | 20.11% |
| Contact | 60.97% | 95.38% | 74.39% | 3.96% |
| Identity | 67.39% | 83.04% | 74.40% | 16.96% |

The contact and credential profiles achieved high recall. Government ID and identity values remain more challenging detection categories.

## 4. Understanding the Metrics

| Metric | Meaning |
|---|---|
| Precision | How many detected values were actually sensitive. |
| Recall | How many actual sensitive values were detected. |
| F1-score | Combined measure of precision and recall. |
| Strict precision/recall/F1 | Metrics calculated using the benchmark's stricter span-matching criteria. |
| Coverage recall | Measures coverage of labelled sensitive values under the benchmark's coverage-matching rule. |
| Leak rate | Proportion of labelled sensitive values that remained unmasked. |
| False-alarm rate | Proportion of clean prompts that were unnecessarily altered. |

A high recall does not automatically mean that the system has low false alarms. Both missed values and unnecessary replacements must be considered.

## 5. Installation and Usage

### Step 1: Clone the repository

```bash
git clone https://github.com/Lonewolf124/Security-AI-Middleware.git
cd Security-AI-Middleware
```

### Step 2: Install dependencies

```bash
pip install -r capstone/benchmark/requirements.txt
```

Install the main project dependencies required by the DLP pipeline as well.

### Step 3: Obtain the ONNX model

The benchmark uses the model backend. Make sure the required quantized ONNX model is available in:

```text
capstone/onnx_quantized_all17/
```

Follow the project's model setup instructions to obtain the model file. The model binary is not stored in the Git repository.

### Step 4: Generate the datasets

Navigate to the benchmark directory:

```bash
cd capstone/benchmark
```

Generate the datasets using the default seed:

```bash
python datasets/generate.py --seed 7
```

The generator creates:

- `datasets/detection.jsonl`
- `datasets/prompts_100.jsonl`

Both are generated locally. Benchmark A uses `detection.jsonl`; `prompts_100.jsonl` belongs to the separate Benchmark B evaluation.

### Step 5: Run detection evaluation

```bash
python bench_detection.py
```

For a quicker test:

```bash
python bench_detection.py --quick
```

This evaluates detection quality and produces metrics, including precision, recall, F1-score, leak rate, false alarms, sensitivity analysis and profile-level results.

### Step 6: Run roundtrip evaluation

```bash
python bench_roundtrip.py
```

This tests:

- Exact restoration of original values.
- Masking and restoration across streaming chunks.
- Consistency across multiple turns.
- Isolation between separate sessions.
- Protection of stored mappings.

### Step 7: Run performance evaluation

```bash
python bench_perf.py
```

For a quicker test:

```bash
python bench_perf.py --quick
```

This measures processing latency, execution stages, memory usage and performance under different workloads.

## 6. Results Location

Benchmark outputs are saved under:

```text
benchmark/results/
```

Detection results include:

| File | Contents |
|---|---|
| `summary.json` | Consolidated evaluation metrics |
| `summary.csv` | Overall comparison |
| `sweep.csv` | Sensitivity comparison |
| `profiles.csv` | Profile-level metrics |
| `per_type_hide_seek.csv` | Entity-level results for the new system |
| `per_type_old.csv` | Entity-level results for the old system |

## 7. Limitations

- Detection performance depends on the trained model and its ability to recognize different sensitive-value formats.
- False positives can cause ordinary text to be unnecessarily replaced.
- Detection quality varies between entity categories.
- The reported results apply to the evaluated synthetic benchmark data and configuration; they do not guarantee the same performance on all real-world prompts.
- Roundtrip correctness and detection accuracy are separate properties. Correct restoration of detected values does not mean every sensitive value was detected.

## 8. Scope

Benchmark A evaluates the local DLP pipeline through detection, reversible restoration and performance tests.

It does not evaluate the quality of AI-generated responses or compare responses with and without masking. That is outside the scope of this benchmark.
