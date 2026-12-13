"""
Randomly samples N PRs from a collection CSV (e.g. all_rejected.csv) and formats
them in the layout expected by the RQ2 pipeline (owner, repo_name, pull_number, url).

"""

import sys
import pandas as pd

input_file = sys.argv[1] if len(sys.argv) > 1 else "all_rejected.csv"
output_file = sys.argv[2] if len(sys.argv) > 2 else "sample_100.csv"
n = int(sys.argv[3]) if len(sys.argv) > 3 else 100
seed = int(sys.argv[4]) if len(sys.argv) > 4 else 42  # fixed, for reproducibility

df = pd.read_csv(input_file)
print(f"Total PRs in {input_file}: {len(df)}")

if "state" in df.columns:
    state_counts = df["state"].value_counts()
    print(f"'state' distribution in the input: {dict(state_counts)}")

sample = df.sample(n=min(n, len(df)), random_state=seed)

sample_formatted = sample[["owner", "repo_name", "pull_number", "url"]]
sample_formatted.to_csv(output_file, index=False)

print(f"\nSample of {len(sample_formatted)} PRs saved to {output_file} (seed={seed}, reproducible)")
