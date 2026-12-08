"""
Script: Collection of Agentic-PRs (Claude Code) via the GitHub GraphQL API
Replicates the methodology of Section 3 (Data Collection) of:
  Watanabe et al., "On the Use of Agentic Coding: An Empirical Study of
  Pull Requests on GitHub" (TOSEM 2026)
  Replication repository: https://github.com/mmikuu/OnTheUseOfAgenticCoding
  (based on APR/main1_get_data.py, adapted with a prior count and automatic
  period splitting)

Searches for PRs whose description contains "🤖 Generated with Claude Code"
(the string the tool itself inserts automatically), in repositories with at
least MIN_STARS stars, within a configurable period.

IMPORTANT -- API limit: the GitHub search (Search API / GraphQL search)
returns AT MOST 1000 results per query, even with pagination. This script
works around that by automatically splitting the period into smaller
sub-intervals (bisection by date) whenever a query reports >= 1000 results,
until each slice falls below the limit -- making sure no PR is lost because
of this ceiling.

Usage modes:
  python collect_agentic_prs.py --count-only
      Only COUNTS how many results exist in the period (fast, saves
      nothing) -- run this first to size the dataset.

  python collect_agentic_prs.py
      Full collection, saved to CSV.

  python collect_agentic_prs.py --start 2025-05-01 --end 2026-08-01
      Custom period (this is also the default).

Requirements:
  pip install requests

Configuration:
  set GITHUB_TOKEN=ghp_...      (Windows)
  export GITHUB_TOKEN=ghp_...   (Linux/macOS)
"""

import os
import time
import csv
import argparse
from datetime import date, timedelta
from collections import Counter

import requests

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
if not GITHUB_TOKEN:
    raise SystemExit("GITHUB_TOKEN not found. Set it with: set GITHUB_TOKEN=ghp_...")

HEADERS = {
    "Authorization": f"bearer {GITHUB_TOKEN}",
    "Content-Type": "application/json",
}

GRAPHQL_ENDPOINT = "https://api.github.com/graphql"
BASE_SEARCH_QUERY = '"🤖 Generated with Claude Code" is:pr in:body'
MIN_STARS = 10
RESULTS_PER_PAGE = 20  # reduced from 50 -- smaller pages seem to help against 502/504
MAX_PER_QUERY = 1000  # fixed GitHub Search API limit, not configurable
ONLY_REJECTED = False  # controlled via --only-rejected; set in main()

GRAPHQL_QUERY = """
query SearchPRs($searchQuery: String!, $first: Int!, $after: String) {
  search(query: $searchQuery, type: ISSUE, first: $first, after: $after) {
    issueCount
    pageInfo { endCursor hasNextPage }
    edges {
      node {
        ... on PullRequest {
          number
          url
          additions
          deletions
          changedFiles
          createdAt
          closedAt
          mergedAt
          author { login }
          repository {
            name
            owner { login }
            stargazerCount
          }
          baseRefOid
          headRefOid
          commits { totalCount }
          mergeCommit { oid }
        }
      }
    }
  }
}
"""

CSV_COLUMNS = [
    "owner", "repo_name", "url", "pull_number", "stars", "state",
    "author", "created_at", "closed_at", "merged_at",
    "total_commits", "changed_files", "added_lines", "deleted_lines",
    "merge_commit_sha", "base_commit_sha", "pr_final_head_sha",
]


# ─── API CALL ──────────────────────────────────────────────────────────────

def graphql_request(search_query, first=50, after=None, max_retries=3):
    variables = {"searchQuery": search_query, "first": first, "after": after}
    for attempt in range(max_retries):
        try:
            r = requests.post(
                GRAPHQL_ENDPOINT, headers=HEADERS,
                json={"query": GRAPHQL_QUERY, "variables": variables}, timeout=30
            )
            if r.status_code == 401:
                raise SystemExit("Invalid token (401). Check GITHUB_TOKEN.")
            r.raise_for_status()
            data = r.json()
            if "errors" in data:
                print(f"  GraphQL error: {data['errors']}")
                return None
            return data["data"]["search"]
        except requests.exceptions.RequestException as e:
            print(f"  Attempt {attempt + 1}/{max_retries} failed: {e}")
            time.sleep(2 ** (attempt + 1))
    return None


def count(search_query):
    """A light call (first=1) just to read issueCount, without paging everything."""
    result = graphql_request(search_query, first=1)
    return None if result is None else result["issueCount"]


# ─── AUTOMATIC PERIOD SPLITTING (to respect the 1000 limit) ───────────────

def split_period(start, end):
    days = (end - start).days
    if days < 1:
        return None  # already a single day, cannot split further
    mid = start + timedelta(days=days // 2)
    return (start, mid), (mid + timedelta(days=1), end)




# ─── LAZY-SPLIT COLLECTION (only splits when it actually needs to) ─────────
#
# Important change from the first version: the raw search count
# (count_recursive) includes ANY repository that matches the text, even with
# 0 stars -- and the vast majority of results tend to come from those
# small/irrelevant repositories, which will be discarded anyway by the
# MIN_STARS filter. Bisecting based on that raw count wastes many API calls
# splitting down to the day level because of noise that would never enter the
# final dataset.
#
# The strategy now is "lazy": it tries to collect the whole interval at once
# (paging up to the ceiling of 1000 RAW items from the API). It only splits
# the interval into two halves if it actually hits that ceiling without
# finishing pagination -- a real sign of data-loss risk, not an estimate.

def collect_period(status_filter, start, end):
    """
    Collects the PRs in [start, end], paging up to the ceiling of 1000 RAW
    items from the API (or until pagination ends, whichever comes first).
    Returns (data_filtered_by_stars, hit_cap, failed_completely).

    failed_completely=True means a page could not be fetched even after
    several attempts -- the returned data may be incomplete and the call
    should be retried later.
    """
    query = f"{BASE_SEARCH_QUERY} {status_filter} created:{start}..{end}"
    results = []
    cursor = None
    raw_total = 0
    page_info = {"hasNextPage": False}  # safe value in case the 1st page fails

    while True:
        result = None
        for extra_attempt in range(3):  # extra layer, beyond the 3 retries in graphql_request()
            result = graphql_request(query, first=RESULTS_PER_PAGE, after=cursor)
            if result is not None:
                break
            print(f"    Page failed completely (extra attempt {extra_attempt + 1}/3), "
                  f"waiting 15s before trying again...")
            time.sleep(15)

        if result is None:
            print(f"    ⚠️  Giving up on this page after several attempts -- "
                  f"the data for [{start} to {end}] may be INCOMPLETE.")
            return results, False, True  # failed_completely=True

        for edge in result["edges"]:
            raw_total += 1
            node = edge.get("node")
            if not node or "repository" not in node:
                continue
            repo = node["repository"]
            stars = repo.get("stargazerCount", 0)
            if stars < MIN_STARS:
                continue

            merge_commit = node.get("mergeCommit")
            merge_sha = merge_commit["oid"] if merge_commit else "N/A"
            merged_at = node.get("mergedAt")
            if merged_at:
                state = "merged"
            elif node.get("closedAt"):
                state = "closed_not_merged"
            else:
                state = "open"

            if ONLY_REJECTED and state == "merged":
                continue  # drop merged PRs -- only closed_not_merged (and open, if collected) matter

            results.append({
                "owner": repo["owner"]["login"],
                "repo_name": repo["name"],
                "url": node["url"],
                "pull_number": node["number"],
                "stars": stars,
                "state": state,
                "author": (node.get("author") or {}).get("login", "N/A"),
                "created_at": node.get("createdAt", "N/A"),
                "closed_at": node.get("closedAt", "N/A"),
                "merged_at": merged_at or "N/A",
                "total_commits": node.get("commits", {}).get("totalCount", 0),
                "changed_files": node.get("changedFiles", 0),
                "added_lines": node.get("additions", 0),
                "deleted_lines": node.get("deletions", 0),
                "merge_commit_sha": merge_sha,
                "base_commit_sha": node.get("baseRefOid", "N/A"),
                "pr_final_head_sha": node.get("headRefOid", "N/A"),
            })

        page_info = result["pageInfo"]
        if page_info["hasNextPage"] and raw_total < MAX_PER_QUERY:
            cursor = page_info["endCursor"]
            time.sleep(0.3)
        else:
            break

    hit_cap = raw_total >= MAX_PER_QUERY and page_info.get("hasNextPage", False)
    return results, hit_cap, False


def collect_period_adaptive(status_filter, start, end, depth=0):
    """
    Tries to collect the whole interval. If it hits the ceiling of 1000 raw
    items (real risk of data loss), it splits into two halves and tries each
    separately -- only in that case, not as a pre-estimate.
    """
    prefix = "  " * depth
    data, hit_cap, failed = collect_period(status_filter, start, end)

    if failed:
        print(f"{prefix}[{start} to {end}] {status_filter}: "
              f"⚠️  FAILED (persistent API instability) -- incomplete data for this interval.")
        return data

    print(f"{prefix}[{start} to {end}] {status_filter}: "
          f"{len(data)} PR(s) after the {MIN_STARS}+ stars filter"
          + (" -- hit the 1000-raw ceiling, splitting..." if hit_cap else ""))

    if not hit_cap:
        return data

    split = split_period(start, end)
    if split is None:
        print(f"{prefix}  ⚠️  Even a single day hits the ceiling of {MAX_PER_QUERY} raw results -- "
              f"that specific day may be incomplete (GitHub API limit).")
        return data

    (s1, e1), (s2, e2) = split
    return (collect_period_adaptive(status_filter, s1, e1, depth + 1)
            + collect_period_adaptive(status_filter, s2, e2, depth + 1))


def save_csv(filename, data):
    if not data:
        print(f"(nothing to save in {filename})")
        return
    directory = os.path.dirname(filename)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(data)
    print(f"Saved: {filename} ({len(data)} rows)")


# ─── MONTHLY WINDOWS + INCREMENTAL CHECKPOINT ─────────────────────────────
#
# Requesting the whole period (15 months) in a single query overloads
# GitHub's search backend (causing 502/504) even without hitting the 1000
# ceiling -- the query never even returns the first page. The fix is to
# start ALREADY divided into smaller (monthly) windows, which serve as a
# tractable base; the adaptive split (collect_period_adaptive) still works
# as a second layer, in case some specific month is still too large.
#
# In addition, each completed window is saved incrementally (checkpoint), so
# a crash midway does not lose what was already collected -- running the
# script again skips straight to the windows that are still missing.

def generate_windows(start, end, days):
    """Splits [start, end] into fixed-size windows (in days)."""
    windows = []
    current = start
    while current <= end:
        window_end = min(current + timedelta(days=days - 1), end)
        windows.append((current, window_end))
        current = window_end + timedelta(days=1)
    return windows


def load_checkpoint(checkpoint_file):
    completed = set()
    if os.path.exists(checkpoint_file):
        with open(checkpoint_file, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.strip().split(",")
                if len(parts) == 3:
                    completed.add(tuple(parts))
    return completed


def mark_checkpoint(checkpoint_file, status_filter, ws, we):
    with open(checkpoint_file, "a", encoding="utf-8") as f:
        f.write(f"{status_filter},{ws},{we}\n")


def append_csv(filename, data, write_header):
    if not data:
        return
    with open(filename, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerows(data)


# ─── MAIN PIPELINE ─────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Collects Agentic-PRs (Claude Code) via the GitHub GraphQL API, replicating Watanabe et al."
    )
    parser.add_argument("--start", type=str, default="2025-05-01", help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end", type=str, default="2026-08-01", help="End date (YYYY-MM-DD)")
    parser.add_argument("--count-only", action="store_true",
                         help="Only estimates the RAW volume (without the stars filter) for the whole period -- "
                              "fast, but does NOT reflect the real size of the final dataset.")
    parser.add_argument("--output", type=str, default="agentic_prs_claude_code.csv", help="Output file")
    parser.add_argument("--window-days", type=int, default=7,
                         help="Size of each collection window, in days (default: 7 -- lower it if there are "
                              "still many 502/504 errors, e.g.: --window-days 3 or --window-days 1)")
    parser.add_argument("--only-closed", action="store_true",
                         help="Collects only closed PRs (is:closed) -- skips 'is:open', which is not relevant "
                              "for rejection analyses (an open PR has not reached an outcome yet).")
    parser.add_argument("--only-rejected", action="store_true",
                         help="Drops merged PRs from the final result -- only saves closed_not_merged "
                              "(and open, if --only-closed is not used). It still needs to query each PR to "
                              "learn its state, so it does not reduce API calls, only the final CSV.")
    args = parser.parse_args()

    global ONLY_REJECTED
    ONLY_REJECTED = args.only_rejected

    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    checkpoint_file = args.output + ".checkpoint"

    status_filters = [("is:closed", "closed")]
    if not args.only_closed:
        status_filters.append(("is:open -is:draft", "open_nodraft"))

    print(f"Period: {start} to {end}  |  Minimum stars: {MIN_STARS}  |  Window: {args.window_days} day(s)")
    print(f"Base query: {BASE_SEARCH_QUERY}")
    print(f"Collected statuses: {[name for _, name in status_filters]}"
          + ("  |  dropping merged PRs" if args.only_rejected else ""))

    if args.count_only:
        for status_filter, name in status_filters:
            n = count(f"{BASE_SEARCH_QUERY} {status_filter} created:{start}..{end}")
            print(f"\n'{name}': ~{n} RAW result(s) in the whole period "
                  f"(includes repositories with ANY number of stars -- "
                  f"the final dataset, after filtering {MIN_STARS}+, will be much smaller).")
        print("\n(--count-only: nothing was collected. Run without this flag to actually collect.)")
        return

    windows = generate_windows(start, end, args.window_days)
    completed = load_checkpoint(checkpoint_file)
    file_exists = os.path.exists(args.output)

    print(f"\nPeriod divided into {len(windows)} window(s) of {args.window_days} day(s).")
    print(f"Already completed (resuming): {len(completed)}")

    grand_total = 0
    for status_filter, name in status_filters:
        print(f"\n{'=' * 70}\nCollecting: {name}\n{'=' * 70}")
        for (ws, we) in windows:
            key = (status_filter, str(ws), str(we))
            if key in completed:
                print(f"  [{ws} to {we}] already completed, skipping.")
                continue

            data = collect_period_adaptive(status_filter, ws, we)
            append_csv(args.output, data, write_header=not file_exists)
            file_exists = True
            mark_checkpoint(checkpoint_file, status_filter, ws, we)
            completed.add(key)
            grand_total += len(data)
            print(f"  [{ws} to {we}] -> {len(data)} PRs saved (running total: {grand_total})")

    print(f"\n{'=' * 70}\nSUMMARY\n{'=' * 70}")
    if os.path.exists(args.output):
        with open(args.output, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            state_counts = Counter(row["state"] for row in reader)
        for state, n in state_counts.items():
            print(f"  {state}: {n}")
        print(f"  TOTAL: {sum(state_counts.values())}")
    print(f"\nFinal file: {args.output}")
    print("Collection complete! To run again from scratch, delete the CSV and the .checkpoint file first.")


if __name__ == "__main__":
    main()
