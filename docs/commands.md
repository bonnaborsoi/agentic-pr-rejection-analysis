# Commands

The order to reproduce the study. Run **Part 1** first to confirm the classifier
agrees with the human labels (accuracy and Cohen's Kappa); only then run
**Part 2** on the actual data.

## Prerequisites

```bash
pip install -r requirements.txt

# GitHub token (collection and evidence steps)
set GITHUB_TOKEN=ghp_...        # Windows
export GITHUB_TOKEN=ghp_...     # Linux/macOS

# Anthropic key (classification step)
set ANTHROPIC_API_KEY=sk-ant-...        # Windows
export ANTHROPIC_API_KEY=sk-ant-...     # Linux/macOS
```

---

## Part 1 — Validation run (check the classifier against the ground truth)

This measures how well the LLM classifier reproduces the human labels. It uses
the human-labeled set `reject_apr_rq2_ground_truth.csv`. The classifier never
sees the labels during classification — they are only read afterwards, to
compute the metrics.

**Step 1. Collect the evidence for the ground-truth PRs** (text only, no labels):

```bash
python collect_evidence.py --input reject_apr_rq2_ground_truth.csv --output evidence_ground_truth.jsonl
```

**Step 2. Classify and evaluate** (prints accuracy, Cohen's Kappa and macro metrics):

```bash
python classify.py \
  --evidence-input evidence_ground_truth.jsonl \
  --classifications-output classifications_ground_truth.csv \
  --ground-truth reject_apr_rq2_ground_truth.csv \
  --eval-output evaluation_results.csv
```

---

## Part 2 — Full dataset (the two periods)

Once the classifier is validated, apply it to the real data. This part includes
the collection step and has **no ground truth** — the classifier runs blind and
we only look at the distribution of categories.

**Step 1. Collect all rejected Claude Code PRs** (closed, not merged):

```bash
# optional: size the dataset first (raw count, does not save anything)
python collect_agentic_prs.py --count-only

# full collection
python collect_agentic_prs.py --only-closed --only-rejected --output all_rejected.csv
```

**Step 2. Slice into the two periods:**

```bash
python slice_periods.py all_rejected.csv
# -> initial_period_may_jun_2025.csv  and  final_period_jul_aug_2026.csv
```

**Step 3. Collect the evidence for each period** (text only):

```bash
python collect_evidence.py --input initial_period_may_jun_2025.csv --output evidence_initial.jsonl
python collect_evidence.py --input final_period_jul_aug_2026.csv   --output evidence_final.jsonl
```

**Step 4. Classify each period** (no ground truth — only the category distribution):

```bash
python classify.py --evidence-input evidence_initial.jsonl \
  --classifications-output classifications_initial.csv --no-ground-truth

python classify.py --evidence-input evidence_final.jsonl \
  --classifications-output classifications_final.csv --no-ground-truth
```

**Step 5. Structural signals for the silent (Unknown) PRs:**

```bash
# adjust to the structural-signals script name/flags
python extract_signals.py --input classifications_initial.csv --output structural_initial.csv
python extract_signals.py --input classifications_final.csv   --output structural_final.csv
```

---

### Notes
- `collect_agentic_prs.py` and `collect_evidence.py` need `GITHUB_TOKEN`;
  `classify.py` needs `ANTHROPIC_API_KEY`.
- Collection is resumable: both collection scripts keep a checkpoint, so if a run
  stops midway, running the same command again continues from where it left off.
