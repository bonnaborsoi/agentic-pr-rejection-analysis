"""
Repository-weighted distribution of rejection reasons.

For each category:
  1. compute, inside each repository, the fraction of its PRs in that category;
  2. sum these fractions over all repositories;
  3. divide by the number of repositories.

"""

import sys
import pandas as pd

input_csv = sys.argv[1] if len(sys.argv) > 1 else "classificacoes_final_222.csv"

df = pd.read_csv(input_csv)
label_col = "predicted_label" if "predicted_label" in df.columns else "label_previsto"
df["repo_full"] = df["owner"] + "/" + df["repo"]

counts = pd.crosstab(df["repo_full"], df[label_col])
fractions = counts.div(counts.sum(axis=1), axis=0)

n_repos = len(fractions)
n_prs = len(df)

# Shown per category
summary = pd.DataFrame({
    "prs": counts.sum(),                                   # PRs in the category
    "per_pr_%": (counts.sum() / n_prs * 100).round(1),     # original (per-PR) share
    "repos_all": (fractions == 1).sum(),                   # repos where ALL PRs are in the category
    "repos_some": ((fractions > 0) & (fractions < 1)).sum(),  # repos where SOME PRs are
    "repos_none": (fractions == 0).sum(),                  # repos where NO PR is
    "sum_fractions": fractions.sum().round(3),
    "per_repo_%": (fractions.sum() / n_repos * 100).round(1),
}).sort_values("per_repo_%", ascending=False)

pd.set_option("display.width", 200)
pd.set_option("display.max_colwidth", 55)

print(f"File: {input_csv}")
print(f"PRs: {n_prs} | Repositories: {n_repos}")
print("per_repo_% = sum_fractions / number of repositories * 100\n")
print(summary.to_string())
print(f"\nTotal per_pr_%: {summary['per_pr_%'].sum():.1f} | Total per_repo_%: {summary['per_repo_%'].sum():.1f}")

# Optional: show the repositories behind one category (the ones with a partial fraction)
category = "Unknown (No feedback provided)"
if category in fractions.columns:
    partial = fractions[(fractions[category] > 0) & (fractions[category] < 1)]
    print(f"\nRepositories with a partial fraction for '{category}':")
    for repo in partial.index:
        print(f"  {repo}: {int(counts.loc[repo, category])} of {int(counts.loc[repo].sum())} PRs "
              f"= {partial.loc[repo, category]:.3f}")
