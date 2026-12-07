#!/usr/bin/env python3
"""一括取得の生CSVを「オッズだけのデータセット」（odds_store）に整形する。

出力（--store-dir 配下）:
  odds_YYYY.csv.gz : その年の全行（date, venue, race_no, class, grade, c1, c2, c3, odds）
  races.csv        : レース索引（1行=1レース: date, venue, race_no, class, grade,
                     n_riders, n_combos, status, source）
  catalog.csv      : 年別ファイルの目録（file, year, n_races, n_rows, sha256）
  README.md        : スキーマ説明（既存があれば上書きしない）

使い方:
  python src/build_store.py --raw out/backfill/raw_odds.csv \
      --log out/backfill/fetch_log.json --store-dir data/odds_store
"""
import argparse
import csv
import gzip
import hashlib
import json
import os
from collections import defaultdict

GRADE_NORM = {"ＦⅠ": "F1", "ＦⅡ": "F2", "Ｆ１": "F1", "Ｆ２": "F2",
              "ＧⅠ": "G1", "ＧⅡ": "G2", "ＧⅢ": "G3", "Ｇ１": "G1",
              "Ｇ２": "G2", "Ｇ３": "G3", "GP": "GP", "ＧＰ": "GP"}


def norm_grade(g):
    return GRADE_NORM.get((g or "").strip(), (g or "").strip())


def n_riders_from(n_combos):
    for n in range(5, 10):
        if n * (n - 1) * (n - 2) == n_combos:
            return n
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--store-dir", required=True)
    args = ap.parse_args()
    os.makedirs(args.store_dir, exist_ok=True)

    log = json.load(open(args.log, encoding="utf-8"))
    status = {e["race_key"]: e for e in log}

    by_year = defaultdict(list)
    race_rows = {}
    with open(args.raw, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            row["grade"] = norm_grade(row["grade"])
            by_year[row["date"][:4]].append(row)
            key = f"{row['date']}|{row['venue']}|{int(row['race_no'])}"
            race_rows.setdefault(key, []).append(row)

    catalog = []
    for year, rows in sorted(by_year.items()):
        fn = f"odds_{year}.csv.gz"
        path = os.path.join(args.store_dir, fn)
        with gzip.open(path, "wt", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "venue", "race_no", "class", "grade", "c1", "c2", "c3", "odds"])
            for r in sorted(rows, key=lambda r: (r["date"], r["venue"], int(r["race_no"]),
                                                 int(r["c1"]), int(r["c2"]), int(r["c3"]))):
                w.writerow([r["date"], r["venue"], r["race_no"], r["class"], r["grade"],
                            r["c1"], r["c2"], r["c3"], r["odds"]])
        sha = hashlib.sha256(open(path, "rb").read()).hexdigest()
        n_races = len({f"{r['date']}|{r['venue']}|{r['race_no']}" for r in rows})
        catalog.append({"file": fn, "year": year, "n_races": n_races,
                        "n_rows": len(rows), "sha256": sha})
        print(f"{fn}: races={n_races} rows={len(rows)}")

    with open(os.path.join(args.store_dir, "catalog.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["file", "year", "n_races", "n_rows", "sha256"])
        w.writeheader()
        w.writerows(catalog)

    with open(os.path.join(args.store_dir, "races.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "venue", "race_no", "class", "grade", "n_riders",
                    "n_combos", "status", "source"])
        all_keys = sorted(set(race_rows) | set(status))
        for key in all_keys:
            rows = race_rows.get(key, [])
            e = status.get(key, {})
            if rows:
                r0 = rows[0]
                w.writerow([r0["date"], r0["venue"], r0["race_no"], r0["class"], r0["grade"],
                            n_riders_from(len(rows)) or "", len(rows),
                            e.get("status", ""), e.get("source", "")])
            else:
                w.writerow([e.get("date", ""), e.get("venue", ""), e.get("race_no", ""),
                            e.get("class", ""), norm_grade(e.get("grade", "")), "", 0,
                            e.get("status", ""), e.get("source", "")])
    print(f"races.csv: {len(all_keys)} races")


if __name__ == "__main__":
    main()
