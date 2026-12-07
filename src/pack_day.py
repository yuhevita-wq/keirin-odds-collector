#!/usr/bin/env python3
"""work_preclose/staging/<date>/ のスナップショットを保管場所へ圧縮し、目録を更新する。

保管場所（既定: リポジトリ直下の preclose_store/、環境変数 PRECLOSE_STORE_DIR で変更可）:
  - <date>.tar.gz : その日の全スナップショットJSON（1ファイル=1レース×1窓）
  - catalog.csv   : 全スナップショットの目録（1行=1スナップショット、sha256つき）
再実行してもよい（その日の目録行は差し替える）。

使い方: python src/pack_day.py 2026-12-07
"""
import csv
import hashlib
import json
import os
import sys
import tarfile
from pathlib import Path

BASE = Path(__file__).parent
STORE = Path(os.environ.get("PRECLOSE_STORE_DIR", BASE.parent / "preclose_store"))
STAGING = BASE.parent / "work_preclose" / "staging"
CATALOG = STORE / "catalog.csv"
FIELDS = ["date", "race_id", "venue", "race_no", "race_type", "class", "grade",
          "start_time", "deadline", "window", "fetched_at_jst",
          "minutes_before_start", "odds_basis", "n_combos",
          "archive_file", "member", "sha256"]


def main():
    date_str = sys.argv[1]
    day_dir = STAGING / date_str
    files = sorted(day_dir.glob("*.json"))
    if not files:
        print(f"{date_str}: staging にスナップショットがありません")
        return 1
    STORE.mkdir(parents=True, exist_ok=True)
    arc_name = f"{date_str}.tar.gz"
    rows = []
    with tarfile.open(STORE / arc_name, "w:gz") as tar:
        for fp in files:
            raw = fp.read_bytes()
            snap = json.loads(raw.decode("utf-8"))
            tar.add(fp, arcname=fp.name)
            rows.append({
                "date": date_str, "race_id": snap["race_id"], "venue": snap["venue"],
                "race_no": snap["race_no"], "race_type": snap["race_type"],
                "class": snap["class"], "grade": snap["grade"],
                "start_time": snap["start_time"], "deadline": snap["deadline"],
                "window": snap["window"], "fetched_at_jst": snap["fetched_at_jst"],
                "minutes_before_start": snap["minutes_before_start"],
                "odds_basis": snap["odds_basis"], "n_combos": snap["n_combos"],
                "archive_file": arc_name, "member": fp.name,
                "sha256": hashlib.sha256(raw).hexdigest(),
            })
    existing = []
    if CATALOG.exists():
        with open(CATALOG, encoding="utf-8") as f:
            existing = [r for r in csv.DictReader(f) if r["date"] != date_str]
    with open(CATALOG, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in sorted(existing + rows, key=lambda x: (x["date"], x["fetched_at_jst"])):
            w.writerow(r)
    print(f"{date_str}: {len(rows)}スナップショットを {arc_name} に格納し、目録を更新しました")
    return 0


if __name__ == "__main__":
    sys.exit(main())
