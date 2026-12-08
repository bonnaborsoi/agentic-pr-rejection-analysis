"""
Who commented on the PRs classified as Unknown?

For each Unknown PR, it looks at the comments and reviews the classifier treated
as human (author_type != "Bot") and sorts the PR into one of four buckets:

  1. no human comment at all;
  2. only automation accounts registered as regular users (the bot filter missed
     them, since it trusts GitHub's author_type field);
  3. only the repository owner (usually the PR author on their own project);
  4. at least one external human reviewer  -> worth checking by hand.

The report is printed and also written to a .txt file (named after the input CSV,
or passed as a third argument), so it can be committed to the repository.

Usage:
  python inspect_unknown_authors.py classificacoes_inicial_232.csv evidencias_inicial_232.jsonl
  python inspect_unknown_authors.py classificacoes_final_222.csv  evidencias_final_222.jsonl
  python inspect_unknown_authors.py <cls.csv> <ev.jsonl> <output.txt>
"""

import sys
import os
import re
import json
import pandas as pd

cls_csv = sys.argv[1] if len(sys.argv) > 1 else "classificacoes_inicial_232.csv"
ev_jsonl = sys.argv[2] if len(sys.argv) > 2 else "evidencias_inicial_232.jsonl"
base = os.path.splitext(os.path.basename(cls_csv))[0]
out_txt = sys.argv[3] if len(sys.argv) > 3 else f"unknown_authors_{base}.txt"

UNKNOWN = "Unknown (No feedback provided)"

# --- collect output lines so we can print and also write them to a file ---
_lines = []
def emit(s=""):
    print(s)
    _lines.append(s)

# --- which non-bot logins are actually automation (registered as regular users) ---
# Extend these two if you spot more in the output.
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

# --- load the Unknown PRs from the classification CSV ---
c = pd.read_csv(cls_csv)
label_col = "predicted_label" if "predicted_label" in c.columns else "label_previsto"
unknown_keys = set(
    (r.owner, r.repo, r.pr_number)
    for r in c[c[label_col] == UNKNOWN].itertuples()
)

buckets = {"no_human": [], "only_automation": [], "owner_only": [], "external_reviewer": []}

with open(ev_jsonl, encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        ev = json.loads(line)
        key = (ev["owner"], ev["repo"], ev["pr_number"])
        if key not in unknown_keys:
            continue

        owner = ev["owner"].lower()
        humans = set()
        for section in ("conv_comments", "inline_comments", "reviews"):
            for cm in ev.get(section, []):
                body = (cm.get("body") or "").strip()
                # a review with an empty body still counts as review activity
                if cm.get("author_type") != "Bot" and (body or section == "reviews"):
                    humans.add(cm.get("author", "?"))

        url = f"https://github.com/{ev['owner']}/{ev['repo']}/pull/{ev['pr_number']}"

        if not humans:
            buckets["no_human"].append((url, []))
            continue
        automation = sorted(h for h in humans if is_automation(h))
        non_auto = [h for h in humans if not is_automation(h)]
        external = sorted(h for h in non_auto if h.lower() != owner)

        if not non_auto:
            buckets["only_automation"].append((url, automation))
        elif not external:
            buckets["owner_only"].append((url, sorted(non_auto)))
        else:
            buckets["external_reviewer"].append((url, external))

total = sum(len(v) for v in buckets.values())
emit(f"Files: {cls_csv} + {ev_jsonl}")
emit(f"Unknown PRs: {total}\n")
emit(f"  no human comment at all            : {len(buckets['no_human'])}")
emit(f"  only automation (filter missed it) : {len(buckets['only_automation'])}")
emit(f"  only the repository owner           : {len(buckets['owner_only'])}")
emit(f"  external human reviewer             : {len(buckets['external_reviewer'])}")

def dump(title, items, show_authors=True):
    emit(f"\n=== {title} ({len(items)}) ===")
    for url, authors in items:
        emit(f"  {url}" + (f"   {authors}" if show_authors and authors else ""))

dump("ONLY AUTOMATION (author_type=User but actually a bot)", buckets["only_automation"])
dump("ONLY THE REPOSITORY OWNER (likely the PR author)", buckets["owner_only"])
dump("EXTERNAL HUMAN REVIEWER -> check these by hand", buckets["external_reviewer"])
# the 'no_human' list is usually long; uncomment to print it too:
# dump("NO HUMAN COMMENT", buckets["no_human"], show_authors=False)

with open(out_txt, "w", encoding="utf-8") as fo:
    fo.write("\n".join(_lines) + "\n")
print(f"\n[report written to {out_txt}]")