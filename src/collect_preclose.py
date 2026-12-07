#!/usr/bin/env python3
"""締切前オッズ収集。

その日の決勝（設定で範囲変更可。既定: S級・A級、ガールズ除く、全グレード）
について、Kドリームスのレース詳細ページ（1レース1リクエスト）から
3連単オッズ全グリッドを取得時刻つきで保存する。

スナップショット窓（発走基準）:
  - morning_base: その日そのレースの最初の取得で、T-60 窓より前なら基準値として1回
  - T-60 / T-30 / T-10 / T-5: 発走 offset 分前に到達した最初の実行で各1回
冪等: state/<date>.json に取得済み (race_id, window) を記録し、再実行で重複取得しない。
レート規律: リクエスト間1.0秒、429で停止（終了コード2）。

使い方:
  python src/collect_preclose.py [--date YYYY-MM-DD] [--dry-run]
保存先: staging/<date>/<race_id>_<window>.json （pack_day.py で保管場所へ圧縮）
定期実行は .github/workflows/preclose.yml を参照（5分間隔で起動し、本スクリプトが
JSTの現在時刻と窓を見て取るべきものだけ取る）。
"""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).parent
sys.path.insert(0, str(BASE))
from kdreams import http_get, list_day, parse_entries, parse_trifecta_grid, RateLimited  # noqa: E402

JST = timezone(timedelta(hours=9))
CONFIG = json.loads((BASE.parent / "config.json").read_text(encoding="utf-8"))
WORK = Path(__file__).resolve().parent.parent / "work_preclose"
STAGING = WORK / "staging"
STATE_DIR = WORK / "state"
STAGING.mkdir(parents=True, exist_ok=True)
STATE_DIR.mkdir(parents=True, exist_ok=True)


def is_final_candidate(race_type):
    if race_type is None:
        return False
    t = str(race_type).replace(" ", "").replace("　", "")
    if "決勝" not in t or "準決勝" in t or "準々決勝" in t:
        return False
    return True


def class_from_type(race_type):
    t = str(race_type or "").replace(" ", "").replace("　", "")
    if t.startswith("Ｓ級"):
        return "S"
    if t.startswith("Ａ級"):
        return "A"
    return None


def odds_basis(fetched_at, page_text):
    """算出基準の区別。9:30前（モーニングは8:00前）は自社プールのみの参考値。
    ページ内の注意書きの有無も併せて記録し、時刻だけでは断定しない。"""
    hhmm = fetched_at.strftime("%H:%M")
    note_found = bool(re.search(r"参考(値|オッズ)", page_text or ""))
    if hhmm < "08:00":
        basis = "kdreams_pool_reference"
    elif hhmm < "09:30":
        basis = "kdreams_pool_reference_if_morning_else_full_pool"
    else:
        basis = "full_pool"
    return basis, note_found


def due_windows(now, start_dt, deadline_dt, taken):
    out = []
    mins_before = (start_dt - now).total_seconds() / 60.0
    if now >= deadline_dt:
        return out
    offsets = CONFIG["snapshots"]["windows_minutes_before_start"]

    def threshold(o):
        return o + 1.5 if o == min(offsets) else o

    reached = [o for o in offsets if mins_before <= threshold(o)]
    if reached:
        label = f"T-{min(reached)}"
        if label not in taken:
            out.append(label)
    elif CONFIG["snapshots"].get("morning_base") and "morning_base" not in taken:
        out.append("morning_base")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now(JST).strftime("%Y-%m-%d"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    date_str = args.date
    now = datetime.now(JST)
    today = now.strftime("%Y-%m-%d")
    if date_str != today:
        print(f"注意: 対象日 {date_str} は当日 ({today}) ではありません。"
              "締切前オッズは当日しか取得できないため、対象特定のみ行います。")

    state_path = STATE_DIR / f"{date_str}.json"
    state = {}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))

    try:
        races = list_day(date_str)
    except RateLimited:
        print("429: 一覧取得で停止しました")
        return 2
    finals = [r for r in races if is_final_candidate(r.get("race_type"))]
    print(f"{date_str}: 全{len(races)}レース中、決勝候補 {len(finals)}件")

    if date_str != today or args.dry_run:
        print("（当日ではない/ドライランのため取得は行いません）")
        return 0

    day_dir = STAGING / date_str
    day_dir.mkdir(exist_ok=True)
    taken_count = 0
    for r in finals:
        rid = str(r["race_id"])
        start_dt = datetime.strptime(f"{date_str} {r['start_time']}", "%Y-%m-%d %H:%M").replace(tzinfo=JST)
        deadline_dt = datetime.strptime(f"{date_str} {r['deadline']}", "%Y-%m-%d %H:%M").replace(tzinfo=JST)
        if state.get(rid, {}).get("excluded"):
            continue
        if "チャレンジ" in str(r["race_type"]) and not CONFIG["scope"].get("include_challenge", False):
            state[rid] = {"excluded": "チャレンジ決勝は既定の対象外（config.scope.include_challenge で変更可）",
                          "venue": r["venue"], "race_no": r["race_no"],
                          "race_type": r["race_type"], "grade": r["grade"]}
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            continue
        taken = set(state.get(rid, {}).get("windows", []))
        due = due_windows(now, start_dt, deadline_dt, taken)
        if not due:
            continue
        url = r["url"] + "?pageType=odds"
        try:
            html = http_get(url)
        except RateLimited:
            print("429: 停止しました（再実行で再開できます）")
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            return 2
        fetched_at = datetime.now(JST)
        entries = parse_entries(html)
        classes = {str(e.get("class", ""))[:1] for e in entries}
        cls = class_from_type(r["race_type"])
        if cls is None:
            if classes == {"S"}:
                cls = "S"
            elif classes == {"A"}:
                cls = "A"
        scope = CONFIG["scope"]
        if scope["exclude_girls"] and classes == {"L"}:
            continue
        if cls not in scope["classes"]:
            continue
        if scope.get("grades") and r["grade"] not in scope["grades"]:
            continue
        grid = parse_trifecta_grid(html)
        if not grid:
            print(f"  警告 {r['venue']} {r['race_no']}R: オッズグリッドが空です")
            continue
        basis, note_found = odds_basis(fetched_at, html)
        mins_before = (start_dt - fetched_at).total_seconds() / 60.0
        for label in due:
            snap = {
                "race_id": r["race_id"], "date": date_str, "venue": r["venue"],
                "grade": r["grade"], "race_no": r["race_no"],
                "race_type": r["race_type"], "class": cls,
                "start_time": r["start_time"], "deadline": r["deadline"],
                "window": label,
                "fetched_at_jst": fetched_at.isoformat(),
                "minutes_before_start": round(mins_before, 1),
                "odds_basis": basis,
                "odds_basis_note_in_page": note_found,
                "n_riders": len(entries),
                "n_combos": len(grid),
                "grid": {f"{a}-{b}-{c}": v for (a, b, c), v in sorted(grid.items())},
                "source_url": url,
            }
            fp = day_dir / f"{rid}_{label}.json"
            fp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            taken.add(label)
            taken_count += 1
            print(f"  取得 {r['venue']} {r['race_no']}R [{label}] "
                  f"発走{mins_before:.0f}分前 combos={len(grid)} basis={basis} -> {fp.name}")
        state[rid] = {"windows": sorted(taken),
                      "venue": r["venue"], "race_no": r["race_no"],
                      "race_type": r["race_type"], "grade": r["grade"],
                      "start_time": r["start_time"], "deadline": r["deadline"]}
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"今回の取得: {taken_count}件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
