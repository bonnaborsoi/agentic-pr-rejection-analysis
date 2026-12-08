"""
Do PRs that received a real rejection reason (NOT Unknown) also contain comments
from automation accounts that GitHub did not mark as "Bot"?

For each non-Unknown PR, it collects the logins the classifier treated as human
(author_type != "Bot") and flags those that are actually automation registered as
regular users (same filter used for the Unknown inspection). It then reports how
many non-Unknown PRs contain at least one such automation comment, a per-label
breakdown, and the list of PRs with the automation accounts (and the real human
reviewers) found, so you can check them by hand.

The report is printed and also written to a .txt file (named after the input CSV,
or passed as a third argument), so it can be committed to the repository.

Usage:
  python inspect_nonunknown_automation.py classificacoes_inicial_232.csv evidencias_inicial_232.jsonl
  python inspect_nonunknown_automation.py classificacoes_final_222.csv  evidencias_final_222.jsonl
  python inspect_nonunknown_automation.py <cls.csv> <ev.jsonl> <output.txt>
"""

import sys
import os
import re
import json
import pandas as pd

cls_csv = sys.argv[1] if len(sys.argv) > 1 else "classificacoes_inicial_232.csv"
ev_jsonl = sys.argv[2] if len(sys.argv) > 2 else "evidencias_inicial_232.jsonl"
base = os.path.splitext(os.path.basename(cls_csv))[0]
out_txt = sys.argv[3] if len(sys.argv) > 3 else f"nonunknown_automation_{base}.txt"

UNKNOWN = "Unknown (No feedback provided)"

# --- collect output lines so we can print and also write them to a file ---
_lines = []
def emit(s=""):
    print(s)
    _lines.append(s)

# --- same filter as the Unknown inspection; keep them in sync ---
AUTO_PATTERN = re.compile(
    r'(bot$|\[bot\]|assistant$|-ci$|ci-robot|-robot$|teamcity|git-bot|commenter$|dependabot|renovate|^cla)',
    re.I,
)
KNOWN_AUTOMATION = {
    "claassistant", "mcpclaude", "pulumi-bot", "owidbot", "cockroach-teamcity",
    "openshift-bot", "openshift-ci-robot", "openshift-merge-robot",
    "weaviate-git-bot", "codecov-commenter",
}

def is_automation(login):
    return login.lower() in KNOWN_AUTOMATION or bool(AUTO_PATTERN.search(login))

# --- map (owner, repo, pr_number) -> label, for NON-Unknown PRs only ---
c = pd.read_csv(cls_csv)
label_col = "predicted_label" if "predicted_label" in c.columns else "label_previsto"
label_by_key = {
    (r.owner, r.repo, r.pr_number): getattr(r, label_col)
    for r in c[c[label_col] != UNKNOWN].itertuples()
}

with_auto = []        # (url, label, [automation], [non_auto humans], [external])
without_auto = 0
per_label_total = {}
per_label_auto = {}

with open(ev_jsonl, encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        ev = json.loads(line)
        key = (ev["owner"], ev["repo"], ev["pr_number"])
        if key not in label_by_key:
            continue
        label = label_by_key[key]
        per_label_total[label] = per_label_total.get(label, 0) + 1

        humans = set()
        for section in ("conv_comments", "inline_comments", "reviews"):
            for cm in ev.get(section, []):
                body = (cm.get("body") or "").strip()
                # a review with an empty body still counts as review activity
                if cm.get("author_type") != "Bot" and (body or section == "reviews"):
                    humans.add(cm.get("author", "?"))

        owner = ev["owner"].lower()
        automation = sorted(h for h in humans if is_automation(h))
        non_auto = sorted(h for h in humans if not is_automation(h))
        external = [h for h in non_auto if h.lower() != owner]
        url = f"https://github.com/{ev['owner']}/{ev['repo']}/pull/{ev['pr_number']}"
        if automation:
            with_auto.append((url, label, automation, non_auto, external))
            per_label_auto[label] = per_label_auto.get(label, 0) + 1
        else:
            without_auto += 1

total = len(with_auto) + without_auto
emit(f"Files: {cls_csv} + {ev_jsonl}")
emit(f"Non-Unknown PRs with evidence: {total}\n")
emit(f"  with at least one automation comment : {len(with_auto)}")
emit(f"  without any automation comment        : {without_auto}\n")

emit("By label (automation / total):")
for label in sorted(per_label_total):
    emit(f"  {per_label_auto.get(label, 0):>3} / {per_label_total[label]:<3}  {label}")

emit("\n=== NON-UNKNOWN PRs WITH AUTOMATION COMMENTS (check by hand) ===")
only_auto = 0
for url, label, automation, non_auto, external in with_auto:
    if not non_auto:
        only_auto += 1
    emit(f"  {url}   [{label}]")
    emit(f"      automation : {automation}")
    emit(f"      humans     : {non_auto or '(none!)'}   external: {external or '(none)'}")

emit(f"\nOf these {len(with_auto)} PRs, {only_auto} have NO non-automation human,")
emit("so their label came from something other than a human comment (PR body, commits, etc.).")

with open(out_txt, "w", encoding="utf-8") as fo:
    fo.write("\n".join(_lines) + "\n")
print(f"\n[report written to {out_txt}]")