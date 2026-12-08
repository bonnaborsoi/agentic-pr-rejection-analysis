"""
Script 1/2: Evidence Collection
Goal: collect, via the GitHub API, all the text a human would read to decide
      why a PR was rejected -- title, description, conversation comments,
      inline comments and reviews.

IMPORTANT (methodological separation): this script ONLY READS the columns
owner/repo_name/pull_number/url of the ground truth. The `final_label` column
(the true label defined by the 3 researchers) is deliberately ignored here --
it is only used later, in script 2, when COMPARING the result, never
to influence the collection or the classification.

Output: one JSON object per line, without any label.
  - validation run (default): evidence_ground_truth.jsonl
  - new-data runs (pass --input and --output): e.g. evidence_initial.jsonl,
    evidence_final.jsonl -- these have no ground truth at all.

Requirements:
  pip install requests pandas

Configuration:
  set GITHUB_TOKEN=ghp_...      (Windows)
  export GITHUB_TOKEN=ghp_...   (Linux/macOS)
"""

import os
import json
import time
import argparse
from datetime import datetime, timezone

import requests
import pandas as pd

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
if not GITHUB_TOKEN:
    raise SystemExit("GITHUB_TOKEN not found. Set it with: set GITHUB_TOKEN=ghp_...")

GH_HEADERS = {
    "Authorization": f"token {GITHUB_TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
GH_BASE = "https://api.github.com"

GROUND_TRUTH_CSV = "reject_apr_rq2_ground_truth.csv"
EVIDENCE_JSONL = "evidence_ground_truth.jsonl"


def check_rate_limit(response):
    remaining = response.headers.get("X-RateLimit-Remaining")
    reset_ts = response.headers.get("X-RateLimit-Reset")
    if remaining is None or reset_ts is None:
        return
    if int(remaining) <= 5:
        reset_time = datetime.fromtimestamp(int(reset_ts), tz=timezone.utc)
        wait_s = max(0, (reset_time - datetime.now(timezone.utc)).total_seconds()) + 5
        print(f"  ⏳ Rate limit almost exhausted. Waiting {wait_s/60:.1f} min...")
        time.sleep(wait_s)


def gh_get(url, params=None):
    r = requests.get(url, headers=GH_HEADERS, params=params)
    check_rate_limit(r)
    r.raise_for_status()
    return r


def collect_evidence(owner, repo, pr_number):
    """
    Gathers everything a human would read to decide the reason for the rejection.
    Note: NOTHING here comes from the ground truth -- it is 100% raw GitHub API data.
    """
    pr = gh_get(f"{GH_BASE}/repos/{owner}/{repo}/pulls/{pr_number}").json()

    conv_comments = gh_get(
        f"{GH_BASE}/repos/{owner}/{repo}/issues/{pr_number}/comments",
        params={"per_page": 100}
    ).json()

    inline_comments = gh_get(
        f"{GH_BASE}/repos/{owner}/{repo}/pulls/{pr_number}/comments",
        params={"per_page": 100}
    ).json()

    reviews = gh_get(
        f"{GH_BASE}/repos/{owner}/{repo}/pulls/{pr_number}/reviews",
        params={"per_page": 100}
    ).json()

    return {
        "owner": owner,
        "repo": repo,
        "pr_number": pr_number,
        "title": pr.get("title", ""),
        "body": pr.get("body") or "",
        "state": pr.get("state", ""),
        "merged": bool(pr.get("merged_at")),
        "closed_at": pr.get("closed_at", ""),
        "conv_comments": [
            {
                "author": c.get("user", {}).get("login", "?"),
                "author_type": c.get("user", {}).get("type", "User"),  # "Bot" or "User"
                "body": c.get("body", ""),
            }
            for c in conv_comments
        ],
        "inline_comments": [
            {
                "author": c.get("user", {}).get("login", "?"),
                "author_type": c.get("user", {}).get("type", "User"),
                "body": c.get("body", ""),
                "path": c.get("path", ""),
            }
            for c in inline_comments
        ],
        "reviews": [
            {
                "author": r.get("user", {}).get("login", "?"),
                "author_type": r.get("user", {}).get("type", "User"),
                "state": r.get("state", ""),
                "body": r.get("body", ""),
            }
            for r in reviews
        ],
    }


def load_already_collected(evidence_file):
    collected = set()
    if os.path.exists(evidence_file):
        with open(evidence_file, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                    collected.add((obj["owner"], obj["repo"], obj["pr_number"]))
                except (json.JSONDecodeError, KeyError):
                    continue
    return collected


def main():
    parser = argparse.ArgumentParser(description="Collects textual evidence for a list of PRs (without accessing the true label, if any).")
    parser.add_argument("--limit", type=int, default=None, help="Collect only N new PRs in this run.")
    parser.add_argument("--input", type=str, default=GROUND_TRUTH_CSV,
                         help=f"Input CSV with columns owner/repo_name/pull_number/url (default: {GROUND_TRUTH_CSV})")
    parser.add_argument("--output", type=str, default=EVIDENCE_JSONL,
                         help=f"Output JSONL file (default: {EVIDENCE_JSONL})")
    args = parser.parse_args()

    # Note: we only read owner/repo_name/pull_number/url -- a possible final_label is not accessed.
    gt = pd.read_csv(args.input, usecols=["owner", "repo_name", "pull_number", "url"])
    print(f"PRs in the input list ({args.input}): {len(gt)}")

    already_collected = load_already_collected(args.output)
    print(f"Already collected (resuming): {len(already_collected)}")

    n_this_run = 0

    with open(args.output, "a", encoding="utf-8") as ev_file:
        for i, row in gt.iterrows():
            owner, repo, pr_number = row["owner"], row["repo_name"], int(row["pull_number"])
            key = (owner, repo, pr_number)
            if key in already_collected:
                continue
            if args.limit is not None and n_this_run >= args.limit:
                print(f"\nLimit of {args.limit} reached in this run.")
                break

            print(f"[{i+1}/{len(gt)}] {owner}/{repo}#{pr_number}...", end=" ")
            try:
                ev = collect_evidence(owner, repo, pr_number)
                ev_file.write(json.dumps(ev, ensure_ascii=False) + "\n")
                ev_file.flush()
                print(f"OK ({len(ev['conv_comments'])} conversation comments, "
                      f"{len(ev['inline_comments'])} inline, {len(ev['reviews'])} reviews)")
            except requests.HTTPError as e:
                status = e.response.status_code if e.response is not None else "?"
                print(f"❌ GitHub HTTP error {status}")
            except Exception as e:
                print(f"❌ error: {e}")

            n_this_run += 1
            time.sleep(0.3)

    total = len(load_already_collected(args.output))
    print(f"\nTotal collected so far: {total}/{len(gt)}")
    if total >= len(gt):
        print(f"Collection complete! Now run: python classify.py --evidence-input {args.output} --no-ground-truth")


if __name__ == "__main__":
    main()
