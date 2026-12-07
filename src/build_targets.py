#!/usr/bin/env python3
"""決勝（S級・A級、ガールズ除く、全グレード）の対象レース一覧を既存データから構築する。

定義:
- race_type に「決勝」を含み、「準決勝」「準々決勝」を含まない
- チャレンジ決勝は対象外（A級チャレンジは別区分として既定除外）
- L級・ガールズは除外（級班は race_type、無ければ entries の級班コードで判定）

入力データの場所は環境変数で指定する（既定はこのリポジトリの親に keirin-audit がある構成）:
  DATA_F1_DIR   … data_f1（年/ s_class_f1_all_parts / 四半期 / races.csv）
  DATA_A12_DIR  … data_a12（期間 / races.csv）
  G3_DIR        … g3_YYYY.sqlite が並ぶディレクトリ
  G1G2_DIR      … g1g2_YYYY.zip が並ぶディレクトリ（G3_DIR と同じでよい）
  DATA2026_DIR  … f1_2026.sqlite / f2_2026.sqlite のディレクトリ
  RINPO_CSV     … （任意）輪報ウィンドウの races.csv。あれば取得済み分も対象に入れる

出力: targets.csv (race_key, race_id, date, venue, race_no, class, grade, odds_url, source)
"""
import csv
import glob
import io
import json
import os
import re
import sqlite3
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.environ.get("KEIRIN_AUDIT_DIR", os.path.join(BASE, "..", ".."))
DATA_F1 = os.environ.get("DATA_F1_DIR", os.path.join(AUDIT, "data_f1"))
DATA_A12 = os.environ.get("DATA_A12_DIR", os.path.join(AUDIT, "data_a12"))
G3_DIR = os.environ.get("G3_DIR", os.path.join(AUDIT, "analysis_v8_preclose", "g3data"))
DATA2026 = os.environ.get("DATA2026_DIR", os.path.join(AUDIT, "analysis_v6_live", "data2026"))
RINPO_CSV = os.environ.get("RINPO_CSV", os.path.join(AUDIT, "analysis_v4_rinpo", "out", "rinpo_races.csv"))
PHASE8_DIR = os.environ.get("PHASE8_DIR", os.path.join(AUDIT, "analysis_v6_live", "out"))

targets = {}
excluded_challenge = 0
excluded_unknown_class = []


def venue_of(track):
    return track.replace("競輪", "").strip() if track else track


def is_final(race_type):
    return ("決勝" in race_type and "準決勝" not in race_type and "準々決勝" not in race_type)


def class_of(race_type):
    if race_type.startswith("Ｓ級"):
        return "S"
    if race_type.startswith("Ａ級"):
        return "A"
    if race_type.startswith("Ｌ級") or "ガールズ" in race_type:
        return "L"
    return None


def odds_url(source_url):
    if not source_url:
        return None
    return re.sub(r"pageType=\w+", "pageType=odds", source_url)


def key_of(date, venue, race_no):
    return f"{date}|{venue}|{int(race_no)}"


def add(rec):
    targets.setdefault(rec["race_key"], rec)


def scan_csv_races(path, source, grade_override=None, entry_class_map=None):
    global excluded_challenge
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            rt = row.get("race_type", "")
            if not is_final(rt):
                continue
            if "チャレンジ" in rt:
                excluded_challenge += 1
                continue
            cls = class_of(rt)
            if cls is None and entry_class_map:
                cls = entry_class_map.get(row.get("race_id"))
            if cls not in ("S", "A"):
                if cls is None:
                    excluded_unknown_class.append((source, row.get("race_id"), rt))
                continue
            venue = venue_of(row["track"])
            add({"race_key": key_of(row["race_date"], venue, row["race_no"]),
                 "race_id": row.get("race_id", ""), "date": row["race_date"],
                 "venue": venue, "race_no": int(row["race_no"]), "class": cls,
                 "grade": grade_override or row.get("meeting_grade", ""),
                 "odds_url": odds_url(row.get("source_url", "")), "source": source})


def scan_sqlite_races(path, source, grade_override=None):
    global excluded_challenge
    if not os.path.exists(path):
        return
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    cols = [r[1] for r in con.execute("PRAGMA table_info(races)")]
    entry_class = {}
    tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
    if "entries" in tables:
        try:
            for rid, cls in con.execute("select race_id, class from entries group by race_id"):
                if cls:
                    entry_class[rid] = {"S": "S", "A": "A", "L": "L"}.get(str(cls)[0])
        except sqlite3.Error:
            pass
    for row in con.execute("select * from races"):
        rt = row["race_type"] or ""
        if not is_final(rt):
            continue
        if "チャレンジ" in rt:
            excluded_challenge += 1
            continue
        cls = class_of(rt) or entry_class.get(row["race_id"])
        if cls not in ("S", "A"):
            if cls is None:
                excluded_unknown_class.append((source, row["race_id"], rt))
            continue
        venue = venue_of(row["track"])
        add({"race_key": key_of(row["race_date"], venue, row["race_no"]),
             "race_id": row["race_id"], "date": row["race_date"],
             "venue": venue, "race_no": int(row["race_no"]), "class": cls,
             "grade": grade_override or row["meeting_grade"] or "",
             "odds_url": odds_url(row["source_url"] if "source_url" in cols else ""),
             "source": source})
    con.close()


def main():
    for path in sorted(glob.glob(os.path.join(DATA_F1, "*", "s_class_f1_all_parts", "*", "races.csv"))):
        scan_csv_races(path, "data_f1")
    for path in sorted(glob.glob(os.path.join(DATA_A12, "*", "races.csv"))):
        scan_csv_races(path, "data_a12")
    for y in (2023, 2024, 2025, 2026):
        scan_sqlite_races(os.path.join(G3_DIR, f"g3_{y}.sqlite"), f"g3_{y}", grade_override="G3")
    for y in (2023, 2024, 2025):
        zp = os.path.join(G3_DIR, f"g1g2_{y}.zip")
        if not os.path.exists(zp):
            continue
        emap = {}
        with zipfile.ZipFile(zp) as z:
            races_bytes = z.read("races.csv")
            for er in csv.DictReader(io.TextIOWrapper(io.BytesIO(z.read("entries.csv")), encoding="utf-8-sig")):
                rid = er.get("race_id")
                if rid not in emap and er.get("class"):
                    emap[rid] = {"S": "S", "A": "A", "L": "L"}.get(str(er["class"])[0])
        tmp = os.path.join(BASE, f"_g1g2_{y}_races.csv")
        with open(tmp, "wb") as f:
            f.write(races_bytes)
        scan_csv_races(tmp, f"g1g2_{y}", entry_class_map=emap)
        os.remove(tmp)
    scan_sqlite_races(os.path.join(DATA2026, "f1_2026.sqlite"), "f1_2026")
    scan_sqlite_races(os.path.join(DATA2026, "f2_2026.sqlite"), "f2_2026")
    # 直近の確定分（第8段階のライブパイプライン出力があれば取り込む）
    for fn in sorted(glob.glob(os.path.join(PHASE8_DIR, "2026-*.json"))):
        try:
            d = json.load(open(fn, encoding="utf-8"))
        except Exception:
            continue
        for r in d.get("races", []):
            cls = {"S": "S", "A": "A"}.get(r.get("class"))
            if cls not in ("S", "A") or r.get("date", "") >= "2026-12-07":
                continue
            venue = venue_of(r.get("venue", ""))
            add({"race_key": key_of(r["date"], venue, r["race_no"]),
                 "race_id": str(r.get("race_id", "")), "date": r["date"],
                 "venue": venue, "race_no": int(r["race_no"]), "class": cls,
                 "grade": r.get("grade", ""), "odds_url": r.get("url"),
                 "source": "phase8_live"})
    # 輪報ウィンドウ（取得済み分）
    if os.path.exists(RINPO_CSV):
        with open(RINPO_CSV, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row["race_type"] != "決勝":
                    continue
                cls = {"S級": "S", "A級": "A"}.get(row["class"])
                if cls not in ("S", "A"):
                    continue
                add({"race_key": key_of(row["date"], row["venue"], row["race"]),
                     "race_id": "", "date": row["date"], "venue": row["venue"],
                     "race_no": int(row["race"]), "class": cls,
                     "grade": row.get("grade", ""), "odds_url": None,
                     "source": "rinpo_window"})

    rows = sorted(targets.values(), key=lambda r: (r["date"], r["venue"], r["race_no"]))
    out = os.path.join(BASE, "..", "data", "targets.csv")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["race_key", "race_id", "date", "venue", "race_no",
                                          "class", "grade", "odds_url", "source"])
        w.writeheader()
        w.writerows(rows)
    print(f"targets: {len(rows)} -> {out}")
    print(f"excluded challenge finals: {excluded_challenge}")
    print(f"excluded unknown class: {len(excluded_unknown_class)}")


if __name__ == "__main__":
    main()
