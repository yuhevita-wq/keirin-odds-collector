#!/usr/bin/env python3
"""輪報（rinpo.net）アーカイブ取得・パース共通モジュール。

輪報は締切前オッズを5分ごとに追跡して作るAI予想紙で、発行済み号が
日付別ページ（https://rinpo.net/{YYYYMMDD}/）に無料アーカイブされている。
アーカイブの実範囲は sitemap.xml と /archive が一致して示す 123 発行日
（2026-08-04 〜、開始前と欠落日は 404）。

各号ページのレース記事に含まれるもの:
  - 級班・レース種別・距離・発走時刻・締切時刻
  - 並び予想（ライン構成・役割・結束度）
  - 選手表: 印・車番・選手名・並び役・解析タグ・AI勝率（発走前に公開）
  - 展開コメント、買い目パターン（本線等＋確率）、AIの確信度
  - 結果（着順・3連単倍率・人気）※レース後に同じページへ追記される
  - 買い目診断シミュレータへのリンク（/sim/{date}/{rid}.json）

sim JSON の中身: wp（AI勝率, 小数）, q（確信度区分）, mrank（3連単の
市場人気順）, verd（組ごとの診断 0/1/2）。
注意（第15段階で検証済み）: mrank は確定オッズの人気順と完全一致した
（決勝8レース×210組で Spearman=1.0）。締切前の順位ではないので、
mrank を「締切前の市場情報」として使ってはいけない。発走前に固定
されるのは AI勝率（wp = 紙面の AI勝率）と紙面の内容そのもの。

レート規律: リクエスト間 sleep 1.2s（モジュール全体で共有）。
429 を受けたら RateLimited 例外で停止する。
"""
import json
import re
import time
import urllib.request
import urllib.error

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) keirin-odds-collector/1.0 (rinpo archive)"}
SLEEP = 1.2
BASE = "https://rinpo.net"
_last = [0.0]


class RateLimited(Exception):
    pass


def http_get(url):
    wait = SLEEP - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimited(f"429 at {url}")
        raise
    finally:
        _last[0] = time.time()
    return body


def list_issue_dates():
    """sitemap.xml から発行日の一覧（YYYY-MM-DD 文字列, 昇順）を返す。"""
    body = http_get(f"{BASE}/sitemap.xml")
    dates = sorted(set(re.findall(r"rinpo\.net/(\d{8})/", body)))
    return [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in dates]


def issue_url(date_str):
    return f"{BASE}/{date_str.replace('-', '')}/"


# ---- 紙面パース（第5段階 parse_rinpo.py の正規表現を拡張） ----

VENUE_RE = re.compile(
    r'<h2 class="venue" id="v-([^"]+)">[^<]*<span class="badge">([^<]+)</span>')
ARTICLE_RE = re.compile(r'<article class="race" id="r-([^-"]+)-(\d+)">(.*?)</article>',
                        re.S)
INFO_RE = re.compile(
    r'<span class="rno">(\d+)R</span><span class="info">([SALS]級)\s+(\S+)\s+'
    r'(\d+)m\(\d+周\)・(\d{1,2}:\d{2})発走\(締切(\d{1,2}:\d{2})\)')
RES_RE = re.compile(
    r'<span class="res[^"]*">結果\s+(\d)-(\d)-(\d)\s+([\d,]+\.?\d*)倍\((\d+)番人気\)')
ROW_RE = re.compile(
    r'<td class="mark">([^<]*)</td><td><span class="chip c\d+">(\d)</span></td>'
    r'<td><button class="favstar"[^>]*data-p="([^"]+)"[^>]*>☆</button>[^<]*</td>'
    r'<td>([^<]*)</td><td class="ptags">(.*?)</td>'
    r'<td class="num pbar">.*?<span class="v">([^<]+)</span>', re.S)
SIM_RE = re.compile(r'data-rid="(\d+)" data-ts="(\d+)" data-src="(/sim/[^"]+)"')
BET_RE = re.compile(
    r'<span><span class="k">([^<]+)</span><span class="pat">(.*?)</span>'
    r"<span class='sub'>([\d.]+)%</span>", re.S)
CONF_RE = re.compile(
    r'<span class="conf"><span class="k">AIの確信度</span>'
    r'<span class="conf-stars" aria-label="(\d)/3">')
TENKAI_RE = re.compile(r'<p class="tenkai">(.*?)</p>', re.S)


def _strip_tags(s):
    return re.sub(r"<[^>]+>", "", s or "").strip()


def parse_issue(html, date_str):
    """号ページ HTML → レース dict のリスト。"""
    venue_events = [(m.start(), m.group(1), m.group(2))
                    for m in VENUE_RE.finditer(html)]

    def grade_at(pos):
        g = None
        for p, _v, grade in venue_events:
            if p < pos:
                g = grade
            else:
                break
        return g

    races = []
    for m in ARTICLE_RE.finditer(html):
        venue, rno, body = m.group(1), int(m.group(2)), m.group(3)
        info = INFO_RE.search(body)
        if not info:
            races.append({"date": date_str, "venue": venue, "race_no": rno,
                          "parse_error": "no_info"})
            continue
        cls, rtype, dist, post, deadline = (info.group(2), info.group(3),
                                            int(info.group(4)), info.group(5),
                                            info.group(6))
        res = RES_RE.search(body)
        result = None
        if res:
            result = {"win1": int(res.group(1)), "win2": int(res.group(2)),
                      "win3": int(res.group(3)),
                      "trifecta_mult": float(res.group(4).replace(",", "")),
                      "trifecta_pop": int(res.group(5))}
        riders = []
        for rm in ROW_RE.finditer(body):
            v = rm.group(6).strip()
            pct = None if v in ("—", "-", "") else float(v.replace("%", ""))
            riders.append({
                "mark": rm.group(1).strip(), "car": int(rm.group(2)),
                "name": rm.group(3), "role": rm.group(4).strip(),
                "tags": re.findall(r'<span class="ptag">([^<]+)</span>', rm.group(5)),
                "ai_pct": pct})
        narabi = []
        nab = re.search(r'<div class="narabi">(.*?)</div>', body, re.S)
        if nab:
            for line_html in re.findall(r'<span class="line">(.*?)(?=<span class="line">|$)', nab.group(1), re.S):
                cars = re.findall(r'<span class="cc"><span class="chip c\d+">(\d)</span><i>([^<]*)</i></span>', line_html)
                bonds = re.findall(r'結束度(\d)', line_html)
                line = [{"car": int(c), "pos": p,
                         "bond_to_next": int(bonds[i]) if i < len(bonds) else None}
                        for i, (c, p) in enumerate(cars)]
                if line:
                    narabi.append(line)
        bets = []
        for bm in BET_RE.finditer(body):
            cars = [int(x) for x in re.findall(r'<span class="chip c\d+">(\d)</span>', bm.group(2))]
            bets.append({"kind": bm.group(1), "pattern": cars,
                         "pct": float(bm.group(3))})
        conf = CONF_RE.search(body)
        tenkai = TENKAI_RE.search(body)
        sim = SIM_RE.search(body)
        races.append({
            "date": date_str, "venue": venue, "grade": grade_at(m.start()),
            "race_no": rno, "class": cls, "race_type": rtype,
            "distance_m": dist, "post_time": post, "deadline": deadline,
            "narabi": narabi, "riders": riders,
            "tenkai": _strip_tags(tenkai.group(1)) if tenkai else None,
            "bets": bets,
            "confidence_stars": int(conf.group(1)) if conf else None,
            "result": result,
            "sim": ({"rid": sim.group(1), "ts": int(sim.group(2)),
                     "src": sim.group(3)} if sim else None),
        })
    return races


def parse_sim(body):
    """sim JSON 文字列 → dict（wp/q/mrank/verd）。"""
    return json.loads(body)
