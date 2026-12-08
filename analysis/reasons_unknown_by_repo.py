"""
Repository-weighted distribution of the structural categories (RQ2).

For each category:
  1. compute, inside each repository, the fraction of its silent PRs in that category;
  2. sum these fractions over all repositories;
  3. divide by the number of repositories.

"""

import sys
import pandas as pd

input_csv = sys.argv[1] if len(sys.argv) > 1 else "ci_signals_initial_period.csv"

df = pd.read_csv(input_csv)
# In the signals CSV, "repo" is already "owner/repo" and the category is "categoria".
category_col = "categoria" if "categoria" in df.columns else "category"

BLOCKERS = ["FAILED_CI", "MERGE_CONFLICT", "POLICY", "STALE", "GATE_BLOCKED"]

counts = pd.crosstab(df["repo"], df[category_col])
fractions = counts.div(counts.sum(axis=1), axis=0)

n_repos = len(fractions)
n_prs = len(df)

# Shown per category
summary = pd.DataFrame({
    "prs": counts.sum(),                                      # PRs in the category
    "per_pr_%": (counts.sum() / n_prs * 100).round(1),        # original (per-PR) share
    "repos_all": (fractions == 1).sum(),                      # repos where ALL PRs are in the category
    "repos_some": ((fractions > 0) & (fractions < 1)).sum(),  # repos where SOME PRs are
    "repos_none": (fractions == 0).sum(),                     # repos where NO PR is
    "sum_fractions": fractions.sum().round(3),                # step 2
    "per_repo_%": (fractions.sum() / n_repos * 100).round(1), # step 3
}).sort_values("per_repo_%", ascending=False)

pd.set_option("display.width", 200)
pd.set_option("display.max_colwidth", 55)

print(f"File: {input_csv}")
print(f"PRs: {n_prs} | Repositories: {n_repos}")
print("per_repo_% = sum_fractions / number of repositories * 100\n")
print(summary.to_string())
print(f"\nTotal per_pr_%: {summary['per_pr_%'].sum():.1f} | Total per_repo_%: {summary['per_repo_%'].sum():.1f}")

# Identifiable blocker = sum of the five blocker categories
present = [c for c in BLOCKERS if c in fractions.columns]
blocker_per_pr = df[category_col].isin(BLOCKERS).mean() * 100
blocker_per_repo = fractions[present].sum(axis=1).mean() * 100
print(f"\nIdentifiable blocker: per_pr_% = {blocker_per_pr:.1f} | per_repo_% = {blocker_per_repo:.1f}")

# Optional: show the repositories behind one category (the ones with a partial fraction)
category = "CI_UNAVAILABLE"
if category in fractions.columns:
    partial = fractions[(fractions[category] > 0) & (fractions[category] < 1)]
    print(f"\nRepositories with a partial fraction for '{category}':")
    for repo in partial.index:
        print(f"  {repo}: {int(counts.loc[repo, category])} of {int(counts.loc[repo].sum())} PRs "
              f"= {partial.loc[repo, category]:.3f}")
