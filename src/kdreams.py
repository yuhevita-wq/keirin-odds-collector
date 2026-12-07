#!/usr/bin/env python3
"""Kドリームス（楽天競輪）取得・パース共通モジュール。

- 低頻度アクセス: リクエスト間 sleep 1.0s（モジュール全体で共有）。
  429 を受けたら RateLimited 例外で停止する（リトライストームにしない）。
- 日次オッズ一覧ページ → (場, レース番号) -> racedetail URL。
- レース詳細ページ（?pageType=odds）: 出走表・並び・3連単オッズ全グリッドが1ページにある。
"""
import re
import time
import urllib.request
import urllib.error

from bs4 import BeautifulSoup

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 keirin-odds-collector/1.0"}
SLEEP = 1.0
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


def parse_index(html):
    """日次オッズ一覧 → {(場名, レース番号): racedetail URL}"""
    soup = BeautifulSoup(html, "html.parser")
    mapping = {}
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if not tds:
            continue
        venue = tds[0].get_text(strip=True)
        if not venue:
            continue
        for a in tr.find_all("a", href=re.compile("racedetail")):
            label = a.get_text(strip=True)
            m = re.match(r"(\d+)R", label)
            if m:
                mapping[(venue, int(m.group(1)))] = a.get("href")
    return mapping


def index_url(date_str):
    y, m, d = date_str.split("-")
    return f"https://keirin.kdreams.jp/odds/{y}/{m}/{d}/"


def racecard_url(detail_url):
    m = re.match(r"(https://keirin\.kdreams\.jp/[^/]+/)racedetail/(\d{12})\d{4}/", detail_url)
    if not m:
        return None
    return f"{m.group(1)}racecard/{m.group(2)}00/"


def detail_url_base(detail_url):
    return detail_url.split("?")[0]


def parse_racecard(html):
    """出走表一覧 → (開催グレード, [{race_no, race_type, url, start_time, deadline}])"""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text() if soup.title else ""
    grade = None
    m = re.search(r"\|\s*([ＦＧFＧG][１２３123ＰP])\s*\|", title)
    if m:
        grade = m.group(1).translate(str.maketrans("ＦＧ１２３", "FG123"))
    races = []
    for li in soup.select("ul.racecard_list > li"):
        a = li.find("a", href=re.compile("racedetail"))
        if a is None:
            continue
        num = a.find("span", class_="num")
        name = a.find("span", class_="name")
        if num is None or name is None:
            continue
        m2 = re.match(r"(\d+)R", num.get_text(strip=True))
        if not m2:
            continue
        dl = {}
        status = li.find("div", class_="status")
        if status is not None:
            for dt in status.find_all("dt"):
                dd = dt.find_next_sibling("dd")
                if dd is not None:
                    dl[dt.get_text(strip=True)] = dd.get_text(strip=True)
        races.append({"race_no": int(m2.group(1)),
                      "race_type": name.get_text(strip=True),
                      "url": a.get("href"),
                      "start_time": dl.get("発走"),
                      "deadline": dl.get("締切")})
    return grade, races


def list_day(date_str):
    """その日の全レース一覧: [{venue, grade, race_no, race_type, url, race_id, start_time, deadline}]"""
    mapping = parse_index(http_get(index_url(date_str)))
    by_venue = {}
    for (venue, rno), url in mapping.items():
        by_venue.setdefault(venue, []).append((rno, url))
    out = []
    for venue, lst in sorted(by_venue.items()):
        rc_url = racecard_url(lst[0][1])
        grade, races = (None, [])
        if rc_url:
            try:
                grade, races = parse_racecard(http_get(rc_url))
            except Exception as e:
                print(f"racecard fail {venue} {date_str}: {e}")
        rc_map = {r["race_no"]: r for r in races}
        for rno, url in sorted(lst):
            m = re.search(r"/racedetail/(\d+)/", url)
            rid = int(m.group(1)) if m else None
            rc = rc_map.get(rno, {})
            out.append({"venue": venue, "grade": grade, "race_no": rno,
                        "race_type": rc.get("race_type"),
                        "url": detail_url_base(url), "race_id": rid,
                        "start_time": rc.get("start_time"),
                        "deadline": rc.get("deadline")})
    return out


def _parse_grid_div(soup, div_id):
    div = soup.find("div", id=div_id)
    if div is None:
        return {}
    combos = {}
    for t in div.find_all("table", class_="odds_table"):
        rows = t.find_all("tr")
        if len(rows) < 4:
            continue
        span = rows[0].find("span", class_="number")
        if span is None:
            continue
        first = int(span.get_text(strip=True))
        header = [int(th.get_text(strip=True)) for th in rows[1].find_all("th")
                  if th.get_text(strip=True).isdigit()]
        for tr in rows[3:]:
            th = tr.find("th")
            if th is None:
                continue
            txt = th.get_text(strip=True)
            if not txt.isdigit():
                continue
            third = int(txt)
            vals = [td.get_text(strip=True) for td in tr.find_all("td")]
            if len(vals) != len(header):
                continue
            for second, v in zip(header, vals):
                if v:
                    try:
                        combos[(first, second, third)] = float(v)
                    except ValueError:
                        pass
    return combos


def parse_trifecta_grid(html):
    """レース詳細ページ → 3連単グリッド {(1着, 2着, 3着): オッズ}"""
    soup = BeautifulSoup(html, "html.parser")
    return _parse_grid_div(soup, "JS_ODDSCONTENTS_3rentan")


PREFECTURES = ["北海道", "青森", "岩手", "宮城", "秋田", "山形", "福島", "茨城",
               "栃木", "群馬", "埼玉", "千葉", "東京", "神奈川", "新潟", "富山",
               "石川", "福井", "山梨", "長野", "岐阜", "静岡", "愛知", "三重",
               "滋賀", "京都", "大阪", "兵庫", "奈良", "和歌山", "鳥取", "島根",
               "岡山", "広島", "山口", "徳島", "香川", "愛媛", "高知", "福岡",
               "佐賀", "長崎", "熊本", "大分", "宮崎", "鹿児島", "沖縄"]


def _num(x, cast=float):
    try:
        return cast(str(x).replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def split_name_pref(head):
    toks = head.split()
    if len(toks) >= 3 and "".join(toks[-2:]) in PREFECTURES:
        return " ".join(toks[:-2]), "".join(toks[-2:])
    if len(toks) >= 2 and toks[-1] in PREFECTURES:
        return " ".join(toks[:-1]), toks[-1]
    return head, ""


def parse_entries(html):
    """出走表 → [{car_no, player_name, class, ...}]（締切前収集の級班判定に使用）"""
    soup = BeautifulSoup(html, "html.parser")
    t = soup.find("table", class_="racecard_table")
    if t is None:
        return []
    out = []
    prof_re = re.compile(r"^(.*)/(\d+)/(\d+)\s*$")
    for tr in t.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
        pi = None
        for i, c in enumerate(cells):
            if prof_re.match(c):
                pi = i
                break
        if pi is None or pi < 1 or len(cells) < pi + 18:
            continue
        m = prof_re.match(cells[pi])
        head, age, term = m.group(1), int(m.group(2)), m.group(3)
        name, pref = split_name_pref(head)
        v = cells[pi + 1:pi + 18]
        out.append({
            "car_no": int(cells[pi - 1]),
            "player_name": name,
            "player_key": re.sub(r"\s+", "", name),
            "prefecture": pref,
            "age": age,
            "term": f"{int(term)}期",
            "class": v[0],
            "style": v[1],
            "gear": _num(v[2]),
            "score": _num(v[3]),
        })
    return out
