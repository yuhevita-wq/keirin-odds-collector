#!/usr/bin/env python3
"""輪報（rinpo.net）アーカイブ全件の取得。

発行日ページ（/YYYYMMDD/）と、各レースの sim JSON（/sim/{date}/{rid}.json）
を取得し、生データとパース済みCSVを保存する。

- 対象の指定: --from/--to（日付範囲）、--dates（カンマ区切り）、
  --all（sitemap の全発行日）のいずれか。GitHub では日付範囲で
  バッチ分割して実行する前提（推奨単位は10発行日/回）。
- 再開可能: fetch_log.json に ok と記録された日はスキップする
  （--refresh で再取得。当日・前日の号は結果追記で内容が変わるため、
  直近分は --refresh で取り直す運用）。
- レート規律: リクエスト間1.2秒、429で全体を停止（終了コード2）。
- 出力（--out-dir 配下）:
    html/{date}.html          号ページの生HTML
    sim/{date}/{rid}.json     sim JSON の生データ
    parsed/rinpo_races.csv    レース単位（結果・確信度・sim有無つき）
    parsed/rinpo_riders.csv   選手単位（印・役割・タグ・AI勝率）
    parsed/rinpo_bets.csv     買い目パターン
    parsed/rinpo_sim_riders.csv  sim の wp（AI勝率・小数）と q
    parsed/rinpo_sim_ranks.csv   sim の mrank / verd（組単位）
    fetch_log.json            日単位の取得記録
  parsed CSV はバッチごとに追記される（既存行は race キーで重複排除）。

使い方:
  python src/fetch_rinpo_archive.py --from 2026-08-04 --to 2026-08-13 \
      --out-dir out/rinpo_archive
"""
import argparse
import csv
import json
import os
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rinpo  # noqa: E402

RACE_FIELDS = ["date", "venue", "grade", "race_no", "class", "race_type",
               "distance_m", "post_time", "deadline", "n_riders",
               "prob_sum_pct", "has_locked", "confidence_stars",
               "win1", "win2", "win3", "trifecta_mult", "trifecta_pop",
               "has_result", "has_sim", "sim_rid", "sim_ts"]
RIDER_FIELDS = ["date", "venue", "grade", "race_no", "class", "car",
                "name", "mark", "role", "tags", "ai_pct"]
BET_FIELDS = ["date", "venue", "race_no", "kind", "pattern", "pct"]
SIM_RIDER_FIELDS = ["date", "venue", "race_no", "sim_rid", "car", "wp", "q"]
SIM_RANK_FIELDS = ["date", "venue", "race_no", "sim_rid", "combo",
                   "mrank", "verd"]


def race_key(d):
    return (d["date"], d["venue"], int(d["race_no"]))


def load_csv_keys(path, fields):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return {(r["date"], r["venue"], int(r["race_no"])): r
                for r in csv.DictReader(f)}


def write_csv(path, rows, fields):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in fields})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="date_from", default=None)
    ap.add_argument("--to", dest="date_to", default=None)
    ap.add_argument("--dates", default=None, help="カンマ区切り YYYY-MM-DD")
    ap.add_argument("--all", action="store_true", help="sitemap の全発行日")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--no-sim", action="store_true", help="sim JSON を取らない")
    ap.add_argument("--refresh", action="store_true", help="取得済みの日も再取得")
    args = ap.parse_args()

    out = args.out_dir
    html_dir = os.path.join(out, "html")
    sim_dir = os.path.join(out, "sim")
    parsed_dir = os.path.join(out, "parsed")
    for d in (html_dir, sim_dir, parsed_dir):
        os.makedirs(d, exist_ok=True)
    log_path = os.path.join(out, "fetch_log.json")
    log = {}
    if os.path.exists(log_path):
        log = json.load(open(log_path, encoding="utf-8"))

    def save_log():
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(log, f, ensure_ascii=False, indent=1)

    # 対象日の決定
    if args.dates:
        targets = sorted(x.strip() for x in args.dates.split(",") if x.strip())
    else:
        try:
            all_dates = rinpo.list_issue_dates()
        except rinpo.RateLimited:
            print("STOP: 429 at sitemap", flush=True)
            return 2
        if args.all:
            targets = all_dates
        else:
            targets = [d for d in all_dates
                       if (not args.date_from or d >= args.date_from)
                       and (not args.date_to or d <= args.date_to)]
    print(f"対象: {len(targets)} 発行日", flush=True)

    # 既存パース結果（バッチをまたいで重複排除するため全件読み直す）
    races = load_csv_keys(os.path.join(parsed_dir, "rinpo_races.csv"), RACE_FIELDS)
    riders = {}
    for name, fields in [("rinpo_riders.csv", RIDER_FIELDS),
                         ("rinpo_bets.csv", BET_FIELDS),
                         ("rinpo_sim_riders.csv", SIM_RIDER_FIELDS),
                         ("rinpo_sim_ranks.csv", SIM_RANK_FIELDS)]:
        p = os.path.join(parsed_dir, name)
        rows = []
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
        riders[name] = rows

    def flush_parsed():
        write_csv(os.path.join(parsed_dir, "rinpo_races.csv"),
                  [races[k] for k in sorted(races)], RACE_FIELDS)
        write_csv(os.path.join(parsed_dir, "rinpo_riders.csv"),
                  riders["rinpo_riders.csv"], RIDER_FIELDS)
        write_csv(os.path.join(parsed_dir, "rinpo_bets.csv"),
                  riders["rinpo_bets.csv"], BET_FIELDS)
        write_csv(os.path.join(parsed_dir, "rinpo_sim_riders.csv"),
                  riders["rinpo_sim_riders.csv"], SIM_RIDER_FIELDS)
        write_csv(os.path.join(parsed_dir, "rinpo_sim_ranks.csv"),
                  riders["rinpo_sim_ranks.csv"], SIM_RANK_FIELDS)

    for date_str in targets:
        ds = date_str.replace("-", "")
        if log.get(ds, {}).get("status") == "ok" and not args.refresh:
            print(f"skip {date_str} (logged ok)", flush=True)
            continue
        html_path = os.path.join(html_dir, f"{date_str}.html")
        try:
            if os.path.exists(html_path) and not args.refresh:
                html = open(html_path, encoding="utf-8").read()
                print(f"{date_str}: cached html", flush=True)
            else:
                html = rinpo.http_get(rinpo.issue_url(date_str))
                with open(html_path, "w", encoding="utf-8") as f:
                    f.write(html)
        except rinpo.RateLimited:
            save_log()
            print("STOP: 429 received", flush=True)
            return 2
        except urllib.error.HTTPError as e:
            log[ds] = {"status": f"http_{e.code}", "date": date_str}
            save_log()
            print(f"{date_str}: HTTP {e.code}", flush=True)
            continue
        day_races = rinpo.parse_issue(html, date_str)
        n_sim = 0
        n_sim_err = 0
        # この日の既存パース行を取り除いてから入れ直す（refresh 対応）
        day_keys = {race_key(r) for r in day_races if "parse_error" not in r}
        for name in riders:
            riders[name] = [r for r in riders[name]
                            if (r["date"], r["venue"], int(r["race_no"])) not in day_keys]
        for r in day_races:
            if "parse_error" in r:
                continue
            k = race_key(r)
            pcts = [x["ai_pct"] for x in r["riders"] if x["ai_pct"] is not None]
            res = r["result"] or {}
            races[k] = {
                "date": r["date"], "venue": r["venue"], "grade": r["grade"],
                "race_no": r["race_no"], "class": r["class"],
                "race_type": r["race_type"], "distance_m": r["distance_m"],
                "post_time": r["post_time"], "deadline": r["deadline"],
                "n_riders": len(r["riders"]),
                "prob_sum_pct": round(sum(pcts), 2) if pcts else None,
                "has_locked": any(x["ai_pct"] is None for x in r["riders"]),
                "confidence_stars": r["confidence_stars"],
                "win1": res.get("win1"), "win2": res.get("win2"),
                "win3": res.get("win3"),
                "trifecta_mult": res.get("trifecta_mult"),
                "trifecta_pop": res.get("trifecta_pop"),
                "has_result": r["result"] is not None,
                "has_sim": r["sim"] is not None,
                "sim_rid": r["sim"]["rid"] if r["sim"] else None,
                "sim_ts": r["sim"]["ts"] if r["sim"] else None,
            }
            for x in r["riders"]:
                riders["rinpo_riders.csv"].append({
                    "date": r["date"], "venue": r["venue"], "grade": r["grade"],
                    "race_no": r["race_no"], "class": r["class"],
                    "car": x["car"], "name": x["name"], "mark": x["mark"],
                    "role": x["role"], "tags": "|".join(x["tags"]),
                    "ai_pct": x["ai_pct"]})
            for b in r["bets"]:
                riders["rinpo_bets.csv"].append({
                    "date": r["date"], "venue": r["venue"],
                    "race_no": r["race_no"], "kind": b["kind"],
                    "pattern": "-".join(str(c) for c in b["pattern"]),
                    "pct": b["pct"]})
            if r["sim"] and not args.no_sim:
                rid = r["sim"]["rid"]
                sim_path = os.path.join(sim_dir, date_str, f"{rid}.json")
                os.makedirs(os.path.dirname(sim_path), exist_ok=True)
                try:
                    if os.path.exists(sim_path) and not args.refresh:
                        body = open(sim_path, encoding="utf-8").read()
                    else:
                        body = rinpo.http_get(rinpo.BASE + r["sim"]["src"])
                        with open(sim_path, "w", encoding="utf-8") as f:
                            f.write(body)
                    sim = rinpo.parse_sim(body)
                    n_sim += 1
                except rinpo.RateLimited:
                    save_log()
                    flush_parsed()
                    print("STOP: 429 received (sim)", flush=True)
                    return 2
                except Exception as e:
                    n_sim_err += 1
                    print(f"  sim fail {date_str} {r['venue']} {r['race_no']}R: {e}",
                          flush=True)
                    continue
                for car, wp in sorted(sim.get("wp", {}).items(),
                                      key=lambda kv: int(kv[0])):
                    riders["rinpo_sim_riders.csv"].append({
                        "date": r["date"], "venue": r["venue"],
                        "race_no": r["race_no"], "sim_rid": rid,
                        "car": int(car), "wp": wp, "q": sim.get("q")})
                verd = sim.get("verd", {})
                for combo, rank in sim.get("mrank", {}).items():
                    riders["rinpo_sim_ranks.csv"].append({
                        "date": r["date"], "venue": r["venue"],
                        "race_no": r["race_no"], "sim_rid": rid,
                        "combo": combo, "mrank": rank,
                        "verd": verd.get(combo)})
        log[ds] = {"status": "ok", "date": date_str,
                   "n_races": len(day_keys), "n_sim": n_sim,
                   "n_sim_err": n_sim_err}
        save_log()
        flush_parsed()
        print(f"{date_str}: races={len(day_keys)} sim={n_sim} sim_err={n_sim_err}",
              flush=True)
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
