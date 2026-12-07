#!/usr/bin/env python3
"""過去分の一括取得: 決勝（S/A、ガールズ除く、全グレード）の
3連単確定オッズ全グリッドを Kドリームスから取得する。

- 対象: targets.csv（build_targets.py の出力。列: race_key, race_id, date, venue,
  race_no, class, grade, odds_url, source）
- source=rinpo_window のレースは、既取得CSV（--rinpo-odds で指定）があれば取り込む
- レート規律: リクエスト間 sleep 1.0s、429で全体を停止（終了コード2）
- 再開可能: fetch_log.json に記録済みのレースはスキップ（--retry で失敗分を再試行）
- 出力（--out-dir 配下）: raw_odds.csv / fetch_log.json

使い方:
  python src/fetch_bulk.py --targets data/targets.csv --out-dir out/backfill
"""
import argparse
import csv
import json
import os
import sys
import time
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kdreams import http_get, parse_trifecta_grid, RateLimited  # noqa: E402

VALID_COUNTS = {60, 120, 210, 336, 504}  # P(n,3) for n=5..9
YEAR_PRIORITY = {"2025": 0, "2026": 1, "2024": 2, "2023": 3}
TERMINAL = {"ok", "ok_imported", "no_grid", "http_404"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--rinpo-odds", default=None,
                    help="第5段階b等で取得済みの rinpo ウィンドウ分CSV (date,venue,race,c1,c2,c3,odds)")
    ap.add_argument("--years", default=None, help="対象年の絞り込み（例: 2025,2026）")
    ap.add_argument("--retry", action="store_true")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    raw_csv = os.path.join(args.out_dir, "raw_odds.csv")
    log_json = os.path.join(args.out_dir, "fetch_log.json")

    with open(args.targets, encoding="utf-8") as f:
        targets = list(csv.DictReader(f))
    if args.years:
        ys = set(args.years.split(","))
        targets = [t for t in targets if t["date"][:4] in ys]
    targets.sort(key=lambda r: (YEAR_PRIORITY.get(r["date"][:4], 9), r["date"],
                                r["venue"], int(r["race_no"])))

    log = []
    if os.path.exists(log_json):
        log = json.load(open(log_json, encoding="utf-8"))
    logged = {e["race_key"]: e["status"] for e in log}

    new_file = not os.path.exists(raw_csv)
    fout = open(raw_csv, "a", encoding="utf-8", newline="")
    w = csv.writer(fout)
    if new_file:
        w.writerow(["date", "venue", "race_no", "class", "grade", "c1", "c2", "c3", "odds"])

    def save_log():
        with open(log_json, "w", encoding="utf-8") as f:
            json.dump(log, f, ensure_ascii=False, indent=1)

    rinpo = {}
    if args.rinpo_odds and os.path.exists(args.rinpo_odds):
        want = {t["race_key"] for t in targets if t["source"] == "rinpo_window"}
        with open(args.rinpo_odds, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                key = f"{row['date']}|{row['venue']}|{int(row['race'])}"
                if key in want:
                    rinpo.setdefault(key, []).append(
                        (int(row["c1"]), int(row["c2"]), int(row["c3"]), float(row["odds"])))

    t0 = time.time()
    n_req = 0
    for t in targets:
        key = t["race_key"]
        st = logged.get(key)
        if st in TERMINAL or (st and not args.retry):
            continue
        entry = {"race_key": key, "date": t["date"], "venue": t["venue"],
                 "race_no": int(t["race_no"]), "class": t["class"], "grade": t["grade"],
                 "source": t["source"]}
        if t["source"] == "rinpo_window":
            combos = rinpo.get(key, [])
            if combos:
                for c1, c2, c3, odds in sorted(combos):
                    w.writerow([t["date"], t["venue"], int(t["race_no"]),
                                t["class"], t["grade"], c1, c2, c3, odds])
                fout.flush()
                entry.update({"status": "ok_imported", "n_combos": len(combos)})
            else:
                entry.update({"status": "import_missing"})
            log.append(entry); logged[key] = entry["status"]
            continue
        try:
            html = http_get(t["odds_url"])
            n_req += 1
        except RateLimited:
            save_log(); fout.close()
            print("STOP: 429 received", flush=True)
            sys.exit(2)
        except urllib.error.HTTPError as e:
            n_req += 1
            entry.update({"status": f"http_{e.code}"})
            log.append(entry); logged[key] = entry["status"]
            print(f"FAIL {key}: HTTP {e.code}", flush=True)
            continue
        except Exception as e:
            n_req += 1
            entry.update({"status": f"err:{type(e).__name__}"})
            log.append(entry); logged[key] = entry["status"]
            print(f"FAIL {key}: {e}", flush=True)
            continue
        combos = parse_trifecta_grid(html)
        if not combos:
            entry.update({"status": "no_grid"})
            log.append(entry); logged[key] = entry["status"]
            print(f"NOGRID {key}", flush=True)
            continue
        for (c1, c2, c3), odds in sorted(combos.items()):
            w.writerow([t["date"], t["venue"], int(t["race_no"]),
                        t["class"], t["grade"], c1, c2, c3, odds])
        fout.flush()
        entry.update({"status": "ok", "n_combos": len(combos),
                      "grid_valid": len(combos) in VALID_COUNTS})
        log.append(entry); logged[key] = entry["status"]
        if n_req % 100 == 0:
            print(f"progress: requests={n_req}, logged={len(log)}, "
                  f"elapsed={time.time() - t0:.0f}s", flush=True)
            save_log()
    save_log()
    fout.close()
    from collections import Counter
    print("DONE", Counter(e["status"] for e in log), flush=True)


if __name__ == "__main__":
    main()
