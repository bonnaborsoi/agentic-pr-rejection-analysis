"""
Script: Structural-signal collection for PRs labeled Unknown by the classifier

Requirements:
  pip install requests pandas tqdm

How to set the GitHub token:
  Linux/Mac:  export GITHUB_TOKEN="ghp_xxx..."
  Windows:    setx GITHUB_TOKEN "ghp_xxx..."
  
"""

import requests
import pandas as pd
import time
import os
import re
import json
import argparse
from datetime import datetime, timezone

# ─── CONFIGURATION ────────────────────────────────────────────────────────────

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
if not GITHUB_TOKEN:
    raise SystemExit(
        "GITHUB_TOKEN not found in the environment variables.\n"
        "Set it with: export GITHUB_TOKEN='ghp_your_token_here'\n"
        "(generate one at https://github.com/settings/tokens, minimum scope: public_repo)"
    )

HEADERS = {
    "Authorization": f"token {GITHUB_TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

BASE_URL = "https://api.github.com"

INPUT_CSV = "silent_rejected_sample.csv"
OUTPUT_CSV = "resultados_ci_signals_lote.csv"
CI_CACHE_FILE = "repo_ci_cache.json"

# Threshold to treat a merge conflict as "due to abandonment" rather than "genuine"
BITROT_THRESHOLD_DAYS = 14

# Labels that indicate rejection due to policy/governance
POLICY_LABELS = {
    "duplicate", "wontfix", "wont-fix", "invalid", "out-of-scope",
    "not-planned", "stale", "spam", "closed", "rejected", "needs-info",
    "do-not-merge", "do-not-merge/hold", "do-not-merge/work-in-progress",
    "cla-required", "cla-not-signed", "blocked",
}

STALE_BOTS = {
    "stale[bot]", "github-actions[bot]", "auto-close[bot]",
    "close-stale-issues[bot]", "kodiak[bot]",
}

FAILING_CONCLUSIONS = {"failure", "error", "action_required", "timed_out"}


# ─── RATE LIMIT ───────────────────────────────────────────────────────────────

def check_rate_limit(response):
    """
    Reads the rate-limit headers of any API response and sleeps until the reset
    if the quota is close to running out. Avoids an unnecessary fixed sleep while
    quota remains, and avoids hitting a 403 when it is almost exhausted.
    """
    remaining = response.headers.get("X-RateLimit-Remaining")
    reset_ts = response.headers.get("X-RateLimit-Reset")
    if remaining is None or reset_ts is None:
        return
    remaining = int(remaining)
    if remaining <= 5:
        reset_time = datetime.fromtimestamp(int(reset_ts), tz=timezone.utc)
        wait_s = max(0, (reset_time - datetime.now(timezone.utc)).total_seconds()) + 5
        print(f"  ⏳ Rate limit almost exhausted ({remaining} remaining). "
              f"Waiting {wait_s/60:.1f} min until reset...")
        time.sleep(wait_s)


def api_get(url, params=None, extra_headers=None):
    headers = {**HEADERS, **(extra_headers or {})}
    r = requests.get(url, headers=headers, params=params)
    check_rate_limit(r)
    r.raise_for_status()
    return r


# ─── COLLECTION FUNCTIONS ────────────────────────────────────────

def get_pr_data(owner, repo, pr_number):
    return api_get(f"{BASE_URL}/repos/{owner}/{repo}/pulls/{pr_number}").json()


def get_check_runs(owner, repo, commit_sha):
    r = api_get(f"{BASE_URL}/repos/{owner}/{repo}/commits/{commit_sha}/check-runs",
                params={"per_page": 100})
    return r.json().get("check_runs", [])


def get_commit_statuses(owner, repo, commit_sha):
    r = api_get(f"{BASE_URL}/repos/{owner}/{repo}/commits/{commit_sha}/statuses",
                params={"per_page": 100})
    return r.json()


def get_timeline(owner, repo, pr_number):
    extra = {"Accept": "application/vnd.github.mockingbird-preview+json"}
    r = api_get(f"{BASE_URL}/repos/{owner}/{repo}/issues/{pr_number}/timeline",
                params={"per_page": 100}, extra_headers=extra)
    return r.json()


# ─── "DOES THE REPOSITORY HAVE CI?" CACHE ─────────────────────────────────────

def load_ci_cache():
    if os.path.exists(CI_CACHE_FILE):
        with open(CI_CACHE_FILE, "r") as f:
            return json.load(f)
    return {}


def save_ci_cache(cache):
    with open(CI_CACHE_FILE, "w") as f:
        json.dump(cache, f, indent=2)


def get_repo_has_ci_cached(owner, repo, cache):
    """
    Same as v2, but checks the cache first. Since many silent PRs tend to come
    from the same repository, this avoids repeating up to 6 requests per PR just
    to rediscover the same information.
    """
    key = f"{owner}/{repo}"
    if key in cache:
        return cache[key]["tem_ci"], cache[key]["fonte"]

    has_ci, source = False, "No CI detected (no workflows or known CI files)"

    try:
        r = api_get(f"{BASE_URL}/repos/{owner}/{repo}/actions/workflows", params={"per_page": 5})
        data = r.json()
        total = data.get("total_count", 0)
        if total > 0:
            names = [w.get("name", "") for w in data.get("workflows", [])]
            has_ci, source = True, f"GitHub Actions ({total} workflow(s): {', '.join(names[:3])})"
    except requests.HTTPError:
        pass

    if not has_ci:
        for filename in [".travis.yml", "circle.yml", ".circleci", "Jenkinsfile", ".drone.yml"]:
            try:
                r = api_get(f"{BASE_URL}/repos/{owner}/{repo}/contents/{filename}")
                has_ci, source = True, f"CI via file: {filename}"
                break
            except requests.HTTPError:
                continue

    cache[key] = {"tem_ci": has_ci, "fonte": source}
    return has_ci, source


# ─── CLASSIFICATION ───────────────────────────────────────────────────────────

def classify(pr_data, check_runs, commit_statuses, timeline,
                 repo_has_ci, repo_ci_source, days_open):
    """Same logic as v2, with the extra `probable_bitrot` field."""
    evidence, ci_details, timeline_details = [], [], []
    category = "SILENT_TRIAGE"

    checks_failed = [c for c in check_runs if c.get("conclusion") in FAILING_CONCLUSIONS]
    checks_success = [c for c in check_runs if c.get("conclusion") == "success"]
    for c in checks_failed:
        app = c.get("app", {}).get("slug", "?")
        ci_details.append(f"[check-run] {c['name']} [{app}] FAILED")
        evidence.append(f"Check run failed: '{c['name']}'")
    for c in checks_success:
        ci_details.append(f"[check-run] {c['name']} OK")
    if checks_failed:
        category = "FAILED_CI"

    statuses_failed = [s for s in commit_statuses if s.get("state") in ("failure", "error")]
    seen_ctx = set()
    statuses_failed_dedup = []
    for s in statuses_failed:
        ctx = s.get("context", "?")
        if ctx not in seen_ctx:
            seen_ctx.add(ctx)
            statuses_failed_dedup.append(s)
    for s in statuses_failed_dedup:
        ci_details.append(f"[status] {s.get('context','?')} FAILED — {s.get('description','')}")
        evidence.append(f"Status check failed: '{s.get('context','?')}'")
    if statuses_failed_dedup and category != "FAILED_CI":
        category = "FAILED_CI"

    mergeable_state = pr_data.get("mergeable_state", "unknown")
    probable_bitrot = False
    if mergeable_state == "dirty" and category != "FAILED_CI":
        category = "MERGE_CONFLICT"
        probable_bitrot = days_open is not None and days_open > BITROT_THRESHOLD_DAYS
        bitrot_note = " (probable abandonment/bitrot, not an immediate conflict)" if probable_bitrot else ""
        evidence.append(f"Merge conflict detected (mergeable_state=dirty){bitrot_note}")
        timeline_details.append(f"mergeable_state=dirty | days_open={days_open}")

    applied_labels, n_pushes = [], 0
    for event in timeline:
        etype = event.get("event", "")
        if etype == "labeled":
            label = event.get("label", {}).get("name", "").lower()
            applied_labels.append(label)
            timeline_details.append(f"Label '{label}'")
            if label in POLICY_LABELS and category not in ("FAILED_CI", "MERGE_CONFLICT"):
                category = "POLICY"
                evidence.append(f"Policy label: '{label}'")
        elif etype == "closed":
            actor = event.get("actor", {}).get("login", "?").lower()
            timeline_details.append(f"Closed by: @{actor}")
            if any(bot in actor for bot in STALE_BOTS) and category not in ("FAILED_CI", "MERGE_CONFLICT", "POLICY"):
                category = "STALE"
                evidence.append(f"Closed automatically by bot: @{actor}")
        elif etype in ("synchronize", "head_ref_force_pushed"):
            n_pushes += 1

    if n_pushes > 0:
        evidence.append(f"Author updated the PR {n_pushes} time(s)")

    total_checks = len(check_runs) + len(set(s.get("context") for s in commit_statuses))

    # ── mergeable_state == "blocked" with no other cause already identified ──
    # GitHub blocks the merge because of a branch protection rule (required review
    # and/or required status check not satisfied). It is not possible to know WHICH
    # rule exactly without admin access to the repository (the branch protection
    # endpoint requires it), but the "blocked" state itself is already a strong
    # structural signal -- especially because the PR is silent (never received a
    # review), which is consistent with "required review never satisfied".
    if mergeable_state == "blocked" and category == "SILENT_TRIAGE":
        category = "GATE_BLOCKED"
        evidence.append(
            "mergeable_state=blocked -- PR blocked from merging by a branch protection "
            "rule (probably a required review that was not obtained, since the PR "
            "received no comment/review; GitHub does not expose the exact rule "
            "without admin access to the repository)"
        )

    if total_checks == 0 and category == "SILENT_TRIAGE":
        if not repo_has_ci:
            category = "NO_CI"
            evidence.append("Repository has no CI configured")
        else:
            # The repository HAS CI today, but there are no retrievable checks for this
            # PR's commit (could be retention, pending approval, a workflow that does not
            # run on pull_request, or CI that did not exist yet at the time).
            # This is a data limitation.
            category = "CI_UNAVAILABLE"
            evidence.append(f"Repository HAS CI ({repo_ci_source}) but 0 checks for this commit")

    # Residual: none of the categories above applied AND checks are available.
    # (Renamed from SILENT_TRIAGE: the old name suggested a maintainer decision
    # that the data does not demonstrate.)
    if category == "SILENT_TRIAGE":
        category = "NO_SIGNAL"

    if not evidence:
        evidence.append("No structural signal found (checks were available, with no failure, conflict, label, or bot)")

    return {
        "category": category, "evidence": evidence,
        "ci_details": ci_details, "timeline_details": timeline_details,
        "n_checks_failed": len(checks_failed), "n_checks_total": len(check_runs),
        "n_statuses_failed": len(statuses_failed_dedup),
        "n_statuses_total": len(set(s.get("context") for s in commit_statuses)),
        "n_author_pushes": n_pushes, "applied_labels": applied_labels,
        "mergeable_state": mergeable_state,
        "repo_has_ci": repo_has_ci, "repo_ci_source": repo_ci_source,
        "probable_bitrot": probable_bitrot,
    }


# ─── PER-PR PIPELINE ──────────────────────────────────────────────────────────

def analyze_pr(owner, repo, pr_number, predicted_label, ci_cache):
    try:
        pr = get_pr_data(owner, repo, pr_number)
        if pr.get("merged_at") or pr.get("state") != "closed":
            return None  # not a valid closed rejection

        commit_sha = pr["head"]["sha"]
        created_at, closed_at = pr.get("created_at", ""), pr.get("closed_at", "")
        days_open = None
        try:
            dt_c = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            dt_cl = datetime.fromisoformat(closed_at.replace("Z", "+00:00"))
            days_open = round((dt_cl - dt_c).total_seconds() / 86400, 2)
        except Exception:
            pass

        check_runs = get_check_runs(owner, repo, commit_sha)
        commit_statuses = get_commit_statuses(owner, repo, commit_sha)
        repo_has_ci, repo_ci_source = get_repo_has_ci_cached(owner, repo, ci_cache)
        timeline = get_timeline(owner, repo, pr_number)

        res = classify(pr, check_runs, commit_statuses, timeline,
                           repo_has_ci, repo_ci_source, days_open)

        return {
            "repo": f"{owner}/{repo}", "pr_number": pr_number,
            "url": f"https://github.com/{owner}/{repo}/pull/{pr_number}",
            "title": pr["title"][:80],
            "predicted_label": predicted_label,
            "created_at": created_at, "closed_at": closed_at, "dias_aberto": days_open,
            "mergeable_state": res["mergeable_state"],
            "repo_tem_ci": res["repo_has_ci"], "repo_ci_fonte": res["repo_ci_source"],
            "categoria": res["category"], "provavel_bitrot": res["probable_bitrot"],
            "evidencias": "; ".join(res["evidence"]),
            "n_check_runs_total": res["n_checks_total"], "n_check_runs_failed": res["n_checks_failed"],
            "n_statuses_total": res["n_statuses_total"], "n_statuses_failed": res["n_statuses_failed"],
            "n_author_pushes": res["n_author_pushes"],
            "applied_labels": ", ".join(res["applied_labels"]),
        }
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else "?"
        print(f"  ❌ {owner}/{repo}#{pr_number}: HTTP error {status}")
        return None
    except Exception as e:
        print(f"  ❌ {owner}/{repo}#{pr_number}: unexpected error ({e})")
        return None


# ─── BATCH PIPELINE WITH CHECKPOINT ───────────────────────────────────────────

def load_already_processed(output_csv):
    if os.path.exists(output_csv):
        df = pd.read_csv(output_csv)
        return set(zip(df["repo"], df["pr_number"]))
    return set()


def main():
    parser = argparse.ArgumentParser(
        description="Collects CI and other structural signals for PRs classified as Unknown."
    )
    parser.add_argument(
        "--limit", type=int, default=None,
        help="Process only the first N PRs not yet processed (useful for testing before running everything)."
    )
    parser.add_argument(
        "--input", type=str, default=INPUT_CSV,
        help=f"Path to the input CSV (default: {INPUT_CSV})"
    )
    parser.add_argument(
        "--output", type=str, default=OUTPUT_CSV,
        help=f"Path to the output/checkpoint CSV (default: {OUTPUT_CSV})"
    )
    args = parser.parse_args()

    input_csv = args.input
    output_csv = args.output

    print("=" * 65)
    print("  SIGNAL COLLECTION — PRs CLASSIFIED AS UNKNOWN")
    print(f"  Input   : {input_csv}")
    print(f"  Output  : {output_csv}  (incremental checkpoint)")
    if args.limit:
        print(f"  Limit   : {args.limit} PR(s) in this run")
    print("=" * 65)

    sample = pd.read_csv(input_csv)

    # The new dataset already has owner, repo and pr_number.
    # In this step we analyze ONLY the PRs that the original classifier
    # labeled as "Unknown (No feedback provided)".
    required_columns = [
        "owner",
        "repo",
        "pr_number",
        "predicted_label",
    ]

    missing = [c for c in required_columns if c not in sample.columns]
    if missing:
        raise ValueError(
            f"Required columns missing from the CSV: {missing}"
        )

    sample = sample[
        sample["predicted_label"] == "Unknown (No feedback provided)"
    ].copy()

    print(f"  PRs labeled Unknown to analyze: {len(sample)}")

    ci_cache = load_ci_cache()
    already_processed = load_already_processed(output_csv)
    print(f"  Total in sample: {len(sample)} | Already processed (resuming): {len(already_processed)}")

    header_written = os.path.exists(output_csv)
    processed_this_run = 0

    for i, row in sample.iterrows():
        owner = row["owner"]
        repo = row["repo"]
        pr_number = int(row["pr_number"])
        predicted_label = row["predicted_label"]

        pr_key = (f"{owner}/{repo}", pr_number)
        if pr_key in already_processed:
            continue

        if args.limit is not None and processed_this_run >= args.limit:
            print(f"\n  Limit of {args.limit} PR(s) reached in this run. Stop here and check the results.")
            print(f"  To continue where it stopped, run again (with or without --limit).")
            break

        print(f"[{i+1}/{len(sample)}] {owner}/{repo}#{pr_number}...", end=" ")
        result = analyze_pr(
            owner,
            repo,
            pr_number,
            predicted_label,
            ci_cache,
        )

        if result:
            pd.DataFrame([result]).to_csv(
                output_csv, mode="a", index=False, header=not header_written
            )
            header_written = True
            print(f"→ {result['categoria']}")
        else:
            print("→ skipped")

        processed_this_run += 1

        if i % 20 == 0:
            save_ci_cache(ci_cache)

        time.sleep(0.3) 

    save_ci_cache(ci_cache)

    if os.path.exists(output_csv):
        df = pd.read_csv(output_csv)
        print("\n" + "=" * 65)
        print("  FINAL SUMMARY (accumulated across all runs so far)")
        print("=" * 65)
        print(f"  PRs processed: {len(df)}")
        print("\n  Category distribution:")
        print(df["categoria"].value_counts())
        print(f"\n  Distinct repositories in the CI cache: {len(ci_cache)}")


if __name__ == "__main__":
    main()
