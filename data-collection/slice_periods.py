import sys
import pandas as pd

input_file = sys.argv[1] if len(sys.argv) > 1 else "all_rejected.csv"

INITIAL_PERIOD = ("2025-05-01", "2025-06-30", "initial_period_may_jun_2025.csv")
FINAL_PERIOD = ("2026-07-01", "2026-08-31", "final_period_jul_aug_2026.csv")

df = pd.read_csv(input_file)
print(f"Total PRs in {input_file}: {len(df)}")

df["created_at"] = pd.to_datetime(df["created_at"])

if "state" in df.columns:
    print(f"'state' distribution: {dict(df['state'].value_counts())}")

for start, end, output in [INITIAL_PERIOD, FINAL_PERIOD]:
    mask = (df["created_at"] >= start) & (df["created_at"] <= f"{end} 23:59:59")
    subset = df[mask].copy()

    subset_formatted = subset[["owner", "repo_name", "pull_number", "url"]]
    subset_formatted.to_csv(output, index=False)

    print(f"\n[{start} to {end}] -> {len(subset)} PRs saved to {output}")
    if len(subset) > 0:
        print(f"  Distinct repositories: {subset['repo_name'].nunique()}")
        print(f"  Earliest date: {subset['created_at'].min()} | Latest date: {subset['created_at'].max()}")
