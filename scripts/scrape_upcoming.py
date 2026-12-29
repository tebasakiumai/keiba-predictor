"""
開催予定レースの出馬表(出走馬・オッズ・レース情報)を取得し、
JSONファイルとして出力するスクリプト。

以前はSelenium(ブラウザ操作)で取得していたが、netkeiba側がブラウザの
自動操作を403で拒否するようになったため、requestsで取得する方式に変更した。

  - レース一覧: race_list_sub.html(一覧の中身だけを返すページ)
  - 出馬表    : shutuba.html(馬の行・レース情報)
  - オッズ    : api_get_jra_odds.html(単勝オッズ・人気をJSONで返すAPI)

アクセスは1〜2秒のランダム待機つき。403/429が返ったら即停止する(回避しない)。

使い方:
    python scrape_upcoming.py --date 2026-09-19
    python scrape_upcoming.py --date auto     # 直近の開催日を自動で選ぶ
"""

import argparse
import json
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

OUTPUT_PATH = Path(__file__).resolve().parent.parent / "data" / "upcoming_races.json"

HEADERS = {"User-Agent": "keiba-predictor/0.1 (personal research project)"}

REQUEST_INTERVAL_RANGE = (1.0, 2.0)  # 秒。リクエスト間のランダム待機
TIMEOUT = 30

VENUE_CODES = {
    "01": "札幌", "02": "函館", "03": "福島", "04": "新潟", "05": "東京",
    "06": "中山", "07": "中京", "08": "京都", "09": "阪神", "10": "小倉",
}


class BlockedError(Exception):
    """403/429 など、サイト側に断られたときに投げる。"""


_session = requests.Session()
_session.headers.update(HEADERS)
_last_request_at = 0.0


def _get(url: str) -> requests.Response:
    """待機を入れてGETする。403/429なら BlockedError。通信エラーは1回だけ再試行。"""
    global _last_request_at
    wait = random.uniform(*REQUEST_INTERVAL_RANGE) - (time.time() - _last_request_at)
    if wait > 0:
        time.sleep(wait)

    for attempt in (1, 2):
        try:
            res = _session.get(url, timeout=TIMEOUT)
            break
        except requests.RequestException as e:
            if attempt == 2:
                raise
            print(f"  [warn] 通信エラー({e})。少し待って再試行します")
            time.sleep(5)
    _last_request_at = time.time()

    if res.status_code in (403, 429):
        raise BlockedError(f"{res.status_code} が返りました: {url}")
    return res


def get_kaisai_dates(year: int, month: int) -> list[str]:
    """指定した年月の開催日一覧(YYYYMMDD)を取得する。"""
    url = f"https://race.netkeiba.com/top/calendar.html?year={year}&month={month}"
    res = _get(url)
    soup = BeautifulSoup(res.content, "lxml")

    dates = []
    for a_tag in soup.select(".Calendar_Table .Week > td > a"):
        href = a_tag.get("href", "")
        m = re.search(r"kaisai_date=(\d{8})", href)
        if m:
            dates.append(m.group(1))
    return sorted(set(dates))


def get_race_ids(kaisai_date: str) -> list[str]:
    """指定日(YYYYMMDD)に開催予定のJRAのレースID一覧を取得する。"""
    url = f"https://race.netkeiba.com/top/race_list_sub.html?kaisai_date={kaisai_date}"
    res = _get(url)
    soup = BeautifulSoup(res.content, "lxml")

    race_ids: list[str] = []
    for a_tag in soup.select(".RaceList_DataItem > a:first-of-type"):
        m = re.search(r"race_id=(\d{12})", a_tag.get("href", ""))
        if m:
            race_ids.append(m.group(1))

    if not race_ids:  # 構造が少し違っても拾えるように、リンク全体から探す
        race_ids = re.findall(r"race_id=(\d{12})", res.text)

    # 重複を除き、順序は保つ。JRAの場コード(01〜10)だけに絞る
    seen = set()
    result = []
    for rid in race_ids:
        if rid in seen or rid[4:6] not in VENUE_CODES:
            continue
        seen.add(rid)
        result.append(rid)
    return result


JST = timezone(timedelta(hours=9))
AUTO_MORNING_HOUR = 9   # JSTでこの時刻より前なら「今日」も候補に入れる
AUTO_LOOKAHEAD_DAYS = 4  # 何日先まで開催日を探すか


def resolve_auto_date() -> tuple[str, list[str]]:
    """直近の開催日(YYYYMMDD)とそのレースID一覧を返す。

    定期実行はGitHub側の都合で数時間〜半日遅れることがあるため、
    「実行日+1日」ではなく、JRAのレースがある最初の日を探す。
      - JSTで朝9時より前に動いたときは、今日(遅れて日付をまたいだ場合)も候補にする
      - それ以外は明日から探す
    開催日が見つからなければ、最初の候補日と空のリストを返す(後続のpredict.pyが
    0頭として警告つきでスキップする)。
    """
    now = datetime.now(JST)
    start = 0 if now.hour < AUTO_MORNING_HOUR else 1
    candidates = [
        (now + timedelta(days=d)).strftime("%Y%m%d")
        for d in range(start, start + AUTO_LOOKAHEAD_DAYS)
    ]
    for d in candidates:
        print(f"[info] 開催日を探しています: {d}")
        race_ids = get_race_ids(d)
        if race_ids:
            print(f"[info] 開催日を {d} に決定しました")
            return d, race_ids
    print("[warn] 直近に開催日が見つかりませんでした")
    return candidates[0], []


def _parse_race_info(info_text: str, race_id: str) -> dict:
    """RaceList_Item02のテキストからレース情報を抜き出す。"""

    def _find(pattern, default=None):
        m = re.search(pattern, info_text)
        return m.group(1) if m else default

    distance_m = _find(r"(\d+)m")
    course_type = "障害" if "障" in info_text else ("ダート" if "ダ" in info_text else "芝")
    direction = "右" if "右" in info_text else ("左" if "左" in info_text else None)

    # 静的HTMLでは「/ 良 /」の形(ラベルなし)。ラベルつき「馬場:良」の形も受け付ける。
    track_condition = _find(r"馬場\s*[:：]\s*(\S+)") or _find(
        r"(?:^|/)\s*(不良|稍重|重|良)\s*(?:/|$)"
    )
    # 天候は静的HTMLには載っていないことが多い(その場合は None)
    weather = _find(r"天候\s*[:：]\s*(\S+)")
    post_time = _find(r"(\d{1,2}:\d{2})発走")
    race_class = _find(r"(新馬|未勝利|1勝クラス|2勝クラス|3勝クラス|オープン|GIII|GII|GI)")

    venue = VENUE_CODES.get(race_id[4:6]) if len(race_id) == 12 else None
    race_num = int(race_id[10:12]) if len(race_id) == 12 else None

    return {
        "race_id": race_id,
        "venue": venue,
        "race_num": race_num,
        "race_class": race_class,
        "course_type": course_type,
        "distance_m": int(distance_m) if distance_m else None,
        "direction": direction,
        "weather": weather,
        "track_condition": track_condition,
        "post_time": post_time,
    }


def _to_int(s):
    try:
        return int(s)
    except (ValueError, TypeError):
        return None


def _to_float(s):
    try:
        return float(s)
    except (ValueError, TypeError):
        return None


def _parse_shutuba_table(soup: BeautifulSoup) -> list[dict]:
    """出馬表テーブルから出走馬情報を抜き出す。

    requestsで取った生のHTMLには <tbody> が無いので、
    ".ShutubaTable > tbody > tr" ではなく ".ShutubaTable tr" で行を拾う。
    """
    rows = []
    for tr in soup.select(".ShutubaTable tr"):
        cells = [td.text.strip() for td in tr.select("td")]
        if len(cells) < 11:
            continue
        umaban = _to_int(cells[1])
        if umaban is None:
            continue

        rows.append(
            {
                "waku": _to_int(cells[0]),
                "umaban": umaban,
                "horse_name": cells[3],
                "sex_age": cells[4],
                "kinryo": _to_float(cells[5]),
                "jockey": cells[6],
                "trainer": cells[7],
                "horse_weight": cells[8],
                "odds": _to_float(cells[9]),
                "popularity": _to_int(cells[10]),
            }
        )
    return rows


def get_odds(race_id: str) -> dict[int, tuple[float | None, int | None]]:
    """単勝オッズ・人気をAPIから取る。{馬番: (オッズ, 人気)}。取れなければ空の辞書。"""
    url = (
        "https://race.netkeiba.com/api/api_get_jra_odds.html"
        f"?race_id={race_id}&type=1&action=init"
    )
    res = _get(url)
    try:
        payload = res.json()
        table = payload["data"]["odds"]["1"]
    except (ValueError, KeyError, TypeError):
        return {}

    result: dict[int, tuple[float | None, int | None]] = {}
    for umaban_str, values in table.items():
        umaban = _to_int(umaban_str)
        if umaban is None or not isinstance(values, list) or len(values) < 3:
            continue
        result[umaban] = (_to_float(values[0]), _to_int(values[2]))
    return result


def get_shutuba(race_id: str):
    """1レース分の出馬表(レース情報+出走馬一覧)を取得する。"""
    url = f"https://race.netkeiba.com/race/shutuba.html?race_id={race_id}"
    res = _get(url)
    soup = BeautifulSoup(res.content, "lxml")

    info_tag = soup.select_one(".RaceList_Item02")
    if info_tag is None:
        print(f"  [warn] race_id={race_id} レース情報が見つかりません(未発表の可能性)")
        return None

    race_name = None
    if soup.title:
        m = re.match(r"^(.+?)\s*出馬表", soup.title.text)
        if m:
            race_name = m.group(1)

    race_info = _parse_race_info(info_tag.text, race_id)
    race_info["race_name"] = race_name

    horses = _parse_shutuba_table(soup)
    if not horses:
        print(f"  [warn] race_id={race_id} 出走馬が見つかりません(未確定の可能性)")
        return None

    # オッズ・人気はAPIの値で上書きする(出馬表の表には入っていない場合がある)
    odds_map = get_odds(race_id)
    for horse in horses:
        if horse["umaban"] in odds_map:
            horse["odds"], horse["popularity"] = odds_map[horse["umaban"]]

    race_info["horses"] = horses
    return race_info


def main(kaisai_date: str) -> None:
    races = []
    try:
        if kaisai_date == "auto":
            kaisai_date, race_ids = resolve_auto_date()
        else:
            print(f"[info] {kaisai_date} のレースID一覧を取得中...")
            race_ids = get_race_ids(kaisai_date)
        print(f"[info] {len(race_ids)}レース見つかりました")

        for race_id in race_ids:
            print(f"[info] race_id={race_id} を取得中...")
            race = get_shutuba(race_id)
            if race:
                races.append(race)
                n_odds = sum(1 for h in race["horses"] if h["odds"] is not None)
                print(
                    f"  [ok] {race['venue']}{race['race_num']}R "
                    f"{race['race_class']} {race['course_type']}{race['distance_m']}m "
                    f"出走{len(race['horses'])}頭 (オッズあり{n_odds}頭)"
                )
    except BlockedError as e:
        print(f"[error] サイト側に断られました。処理を中断します。{e}")
        sys.exit(1)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    output = {
        "kaisai_date": kaisai_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "races": races,
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\n[info] 完了。{len(races)}レース分を {OUTPUT_PATH} に保存しました")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="開催予定レースの出馬表を取得")
    parser.add_argument("--date", required=True, help="開催日 YYYY-MM-DD、または auto")
    args = parser.parse_args()
    main(args.date.replace("-", ""))
