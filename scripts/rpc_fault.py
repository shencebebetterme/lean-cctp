"""Reproduce the accounting fault of attaching sorted transfer locations by row number."""
import argparse
import json
from pathlib import Path
from from_logs import read


def positional(journal):
    by_order = sorted(journal, key=lambda row: row["posting"]["order"])
    locations = sorted((row["key"] for row in journal),
                       key=lambda key: (key["blockNumber"], key["transactionIndex"], key["logIndex"]))
    return [dict(posting=row["posting"], key=k) for row, k in zip(by_order, locations, strict=True)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    args = parser.parse_args()
    print(json.dumps(positional(read(args.journal)), indent=2))
