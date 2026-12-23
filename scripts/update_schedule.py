#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FC町田ゼルビア 試合日程・結果 自動更新スクリプト
================================================
公式サイト（zelvia.co.jp）の「試合日程・結果」ページを取得し、
J1リーグ / ルヴァンカップ の日程を schedule.json に反映する。
天皇杯・ACL2 の日程は自動更新の対象外で、既存データをそのまま保持する
（スコアのみ下記の戦績表から反映する）。

さらに、Jリーグ公式サイト（jleague.jp）のクラブページにある「戦績」表から
消化済み試合のスコアを取得し、日付が一致する試合（J1に限らず、天皇杯・
ルヴァンカップ・ACL2など schedule.json に載っている大会すべて）に
played / scoreZelvia / scoreOpp を書き込む。

- ACL2（AFCチャンピオンズリーグ2）の個別マッチデー日程は、公式ページの
  「試合日程一覧」にはまだ載らないことが多いため、このスクリプトでは
  既存の schedule.json 内の ACL2 エントリーをそのまま保持する（上書きしない）。
  AFC/クラブから正式な日程が出たら、schedule.json を手動で編集するか、
  このスクリプトに ACL2 用パーサーを追加してください。

- 【手動追記データの保護ルール】J1/YBC は毎回公式サイトから作り直すが、
  公式サイトに存在しない情報は消さずに引き継ぐ:
    * PK戦のスコア (pkZelvia / pkOpp)
    * "manual": true が付いた試合の日付・時刻・会場・注記（クラブ公式が更新される前に、
      Jリーグ発表や公式フライヤーで手動確定したもの）。クラブ公式で日付・キックオフ時刻とも
      1つに確定した時点で公式側を優先し、manual の印は外れる
    * 確定済みのキックオフ時刻・会場（Jリーグ発表が先でクラブ公式がまだ「未定」の場合。
      同じ試合で日付が変わっていないときだけ引き継ぐ）
    * "keepNote": true の注記（公式が確定した後も残す）
    * 公式サイト未掲載の試合そのもの（例: 日付だけ決まったルヴァン準々決勝）
  新しい手動追記項目を増やすときは、必ずここの引き継ぎ処理も合わせて対応すること。

- 日程パースは、生HTMLのタグ構造（改行の位置など）にできるだけ依存しないよう、
  「節・日付」「チーム画像(alt/src)」「スタジアム名/HOME・AWAY」を抽出し、
  節と画像はページ上の位置で対応づける方式にしている（出現順で組み合わせると、
  1試合読めないだけで以降が全部ずれるため）。

- サイト構造が変わるとパースに失敗することがある。日程パースが失敗した場合は
  既存の schedule.json を壊さないよう、変更を書き込まずに終了する
  （GitHub Actions 側は差分が無ければ何もコミットしない）。
  スコア取得の失敗は致命的ではないため、失敗しても日程データだけは更新する。

使い方:
    python3 scripts/update_schedule.py
"""

import json
import re
import sys
import unicodedata
from pathlib import Path
from urllib.request import Request, urlopen

SCHEDULE_URL = "https://www.zelvia.co.jp/match/game/series/2026-27/"
RESULTS_URL = "https://www.jleague.jp/club/machida/"
LOGO_BASE = "https://www.zelvia.co.jp/wp-content/themes/zelvia/assets/img/team_logo/"
ROOT = Path(__file__).resolve().parent.parent
SCHEDULE_JSON = ROOT / "schedule.json"

# 全角数字/全角記号を半角に正規化するためのヘルパ
def z2h(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def fetch_html(url: str) -> str:
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    })
    with urlopen(req, timeout=30) as res:
        return res.read().decode("utf-8", errors="replace")


# 曜日文字 -> (sort用の分類, 表示ラベル)
DOW_CLASS = {
    "月": "wk", "火": "wk", "水": "wk", "木": "wk", "金": "wk",
    "土": "sat", "日": "sun",
}

# 2026/27シーズン期間中の国民の祝日・休日（曜日表示に「・祝」を付けるため）
JP_HOLIDAYS = {
    "2026-09-21", "2026-09-22", "2026-09-23", "2026-10-12", "2026-11-03", "2026-11-23",
    "2027-01-01", "2027-01-11", "2027-02-11", "2027-02-23", "2027-03-21", "2027-03-22",
    "2027-04-29", "2027-05-03", "2027-05-04", "2027-05-05",
}


def dow_label(dow: str, iso_date: str) -> str:
    return f"{dow}・祝" if iso_date in JP_HOLIDAYS else dow


MONTH_TO_SEASON_YEAR = {
    # 2026/27シーズン: 8月開幕、翌年6月終了という想定でシーズンをまたぐ年を判定
    8: 2026, 9: 2026, 10: 2026, 11: 2026, 12: 2026,
    1: 2027, 2: 2027, 3: 2027, 4: 2027, 5: 2027, 6: 2027, 7: 2027,
}

# 公式サイト側の表記ゆれ（略称・誤記）を正式名称に統一するための処理。
# 例:「Gスタ」は本来「町田GIONスタジアム」の略だが、公式サイト側で
#    まれに略称のまま掲載されてしまうことがある。前後に余計な文字が
#    付いているケースにも対応できるよう、完全一致ではなく
#    「Gスタ」という文字列を含むかどうかで判定する。
def normalize_stadium(name: str) -> str:
    if not name:
        return name
    # 全角/半角ゆれ・大文字小文字ゆれを吸収したうえで判定する
    check = z2h(name).replace(" ", "").replace("　", "")
    check_upper = check.upper()
    # 「Gスタ」は文字列の先頭にある場合だけ略称とみなす（"MUFGスタジアム"のような
    # 別の正式名称の中に偶然「Gスタ」が現れるケースを誤検知しないようにするため）
    if re.match(r"^[Gg]スタ", check):
        return "町田GIONスタジアム"
    if "GION" in check_upper:
        return "町田GIONスタジアム"

    # 公式サイト側が「◯◯スタジアム」を「◯◯ス」のように省略してしまう既知のケース。
    # 新しいパターンが見つかったら、ここに追加していく。
    KNOWN_ABBREVIATIONS = {
        "豊田ス": "豊田スタジアム",
    }
    if check in KNOWN_ABBREVIATIONS:
        return KNOWN_ABBREVIATIONS[check]

    return name


def find_sections_raw(html: str):
    """
    生HTMLの中から、大会ごとの見出し（例:「2026/27明治安田J1リーグ」）を
    直接テキスト検索し、その見出しから次の見出しまでの生HTMLをスライスして返す。
    「### 」への変換（Markdown化）に依存しないので、見出しタグの実際の形が
    <h3> だろうと <div class="heading"> だろうと影響を受けない。
    """
    # 「試合日程一覧」以降だけを対象にする（直近の試合情報セクションとの重複を避ける）
    idx = html.find("試合日程一覧")
    search_area = html[idx:] if idx != -1 else html

    headings = [
        ("J1", ["明治安田J1リーグ", "明治安田Ｊ１リーグ"]),
        ("YBC", ["ヤマザキビスケットルヴァンカップ", "ルヴァンカップ"]),
        ("EMP", ["天皇杯"]),
        # ACL2自体は自動パース対象外だが、YBCセクションの終端を正しく区切るために見出しだけ認識する
        ("ACL2", ["AFCチャンピオンズリーグ", "ACL Two", "ACL2"]),
    ]

    # 各大会の見出しがテキスト中に最初に現れる位置を探す
    positions = []  # (start_index, comp_key)
    for comp_key, needles in headings:
        for needle in needles:
            pos = search_area.find(needle)
            if pos != -1:
                positions.append((pos, comp_key))
                break

    positions.sort(key=lambda x: x[0])

    sections = {}
    for i, (pos, comp_key) in enumerate(positions):
        end = positions[i + 1][0] if i + 1 < len(positions) else len(search_area)
        sections[comp_key] = search_area[pos:end]
    return sections


def strip_tags(html_fragment: str) -> str:
    """HTMLタグをすべて除去してプレーンテキストにする（改行の有無には依存しない設計にする）。"""
    text = re.sub(r"<[^>]+>", " ", html_fragment)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"[ \t\r\n]+", " ", text)
    return text


def extract_round_date_blocks(plain_text: str):
    """
    「【第9節】10月10日（土）or 10月11日（日）未定〜」のような
    「節・日付・時刻」のブロックを、出現順にすべて抽出する。
    タグを含まない自己完結した文字列なので、tag stripping後のテキストに対して
    そのまま安定して使える。
    """
    pattern = re.compile(
        r"【(?P<round>[^】]+)】\s*"
        r"(?P<m1>\d{1,2})月(?P<d1>\d{1,2})日（(?P<dow1>[月火水木金土日])）"
        r"(?:or\s*(?P<m2>\d{1,2})月(?P<d2>\d{1,2})日（(?P<dow2>[月火水木金土日])）)?"
        # 時刻は「19:00」「未定」に加えて「14:00 or 16:00」のような候補2つの表記にも対応
        r"\s*(?P<time>未定|\d{1,2}:\d{2}(?:\s*or\s*\d{1,2}:\d{2})?)\s*[〜~]"
    )
    return list(pattern.finditer(plain_text))


def extract_team_logo_images(html_fragment: str):
    """
    <img ... alt="チーム名" ... src="...team_logo/xxx.png" ...> のパターンを、
    alt/src の順序に関わらず出現順にすべて抽出する。
    src に "team_logo" を含むものだけを対象にし、パートナー企業ロゴ等の
    無関係な画像を自動的に除外する。
    """
    pattern = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
    results = []
    for m in pattern.finditer(html_fragment):
        tag = m.group(0)
        if "team_logo" not in tag and "/wp-content/uploads/" not in tag:
            continue
        alt_m = re.search(r'alt="([^"]*)"', tag)
        src_m = re.search(r'src="([^"]+)"', tag)
        if not src_m:
            continue
        alt = z2h(alt_m.group(1)).strip() if alt_m else ""
        src = src_m.group(1)
        results.append({"alt": alt, "src": src, "pos": m.start()})
    return results


def extract_stadium_ha_blocks(plain_text: str):
    """
    「スタジアム名/HOME」「スタジアム名/AWAY」のパターンを出現順にすべて抽出する。
    スタジアム名に "/" は含まれない前提（今のところ実データで例外なし）。
    """
    pattern = re.compile(r"([^\s/][^/]{0,58}?)\s*/\s*(HOME|AWAY)")
    return list(pattern.finditer(plain_text))


def parse_section(comp_key, section_html):
    """
    1つの大会セクションの生HTML（またはそれに準ずる断片）から、
    「節・日付」「チーム画像（alt=対戦相手名, src=ロゴURL）」「スタジアム/HOME|AWAY」を
    それぞれ独立に抽出し、出現順にzipして1試合ずつのエントリーに組み立てる。

    改行やタグの入れ子構造に依存しないため、サイトのマークアップが多少変わっても
    崩れにくい。スタジアム名は「各試合のチーム画像タグの位置」を基準に検索範囲を
    1試合分だけに絞り込むことで、見出しや前の試合のテキストを巻き込まないようにしている。
    3つのリストの件数が一致しない場合は、その大会のパースを諦めて空リストを返す
    （呼び出し側で件数チェックにより安全側に倒れる）。
    """
    plain = strip_tags(section_html)
    round_blocks = extract_round_date_blocks(plain)
    img_blocks = extract_team_logo_images(section_html)

    n = len(round_blocks)
    if n == 0 or not img_blocks:
        return []

    # 「節・日付」と「チーム画像」を出現順の番号で組み合わせると、どこか1試合の
    # 読み取りに失敗しただけで以降がすべて1つずつずれてしまう
    # （例: 第36節の時刻「14:00 or 16:00」が読めず、第37節に岡山が入った）。
    # そこで各「【第◯節】」の生HTML上の位置を探し、その節から次の節までの間にある
    # 最初のチーム画像だけをその試合の画像として使う。読み取れない節は飛ばす
    # （飛ばした試合は既存データ側の保持ルールで残る）。
    round_pos = []
    search_from = 0
    for rb in round_blocks:
        label = "【" + rb.group("round") + "】"
        pos = section_html.find(label, search_from)
        if pos == -1:
            round_pos = None
            break
        round_pos.append(pos)
        search_from = pos + len(label)
    if round_pos is None:
        # 位置が特定できない場合は、件数が完全に一致するときだけ従来の順番方式を使う
        if len(img_blocks) != n:
            print(f"[DEBUG] {comp_key}: 節({n})と画像({len(img_blocks)})の対応が取れないためパースを中止", file=sys.stderr)
            return []
        pairs = [(i, img_blocks[i], img_blocks[i + 1]["pos"] if i + 1 < n else len(section_html)) for i in range(n)]
    else:
        pairs = []
        for i in range(n):
            start = round_pos[i]
            end = round_pos[i + 1] if i + 1 < n else len(section_html)
            img = next((im for im in img_blocks if start < im["pos"] < end), None)
            if img is None:
                print(f"[DEBUG] {comp_key}: {round_blocks[i].group('round')} の対戦相手画像が見つからないため飛ばします", file=sys.stderr)
                continue
            pairs.append((i, img, end))

    entries = []
    for i, img, window_end in pairs:
        d = round_blocks[i].groupdict()

        # このimgタグから次の節（無ければセクション末尾）までを、
        # この1試合だけの「持ち場」として切り出す
        window_start = img["pos"]
        window_html = section_html[window_start:window_end]
        window_plain = strip_tags(window_html)

        stadium_matches = list(extract_stadium_ha_blocks(window_plain))
        if not stadium_matches:
            continue
        stadium_m = stadium_matches[0]

        month1, day1 = int(d["m1"]), int(d["d1"])
        year1 = MONTH_TO_SEASON_YEAR.get(month1, 2026)
        sort_date = f"{year1:04d}-{month1:02d}-{day1:02d}"

        if d["m2"]:
            month2, day2 = int(d["m2"]), int(d["d2"])
            sort_date2 = f"{MONTH_TO_SEASON_YEAR.get(month2, 2026):04d}-{month2:02d}-{day2:02d}"
            date_disp = f"{month1:02d}.{day1:02d} or {month2:02d}.{day2:02d}"
            day_label = f"{dow_label(d['dow1'], sort_date)}/{dow_label(d['dow2'], sort_date2)}"
        else:
            date_disp = f"{month1:02d}.{day1:02d}"
            day_label = dow_label(d["dow1"], sort_date)

        day_class = DOW_CLASS.get(d["dow1"], "wk")
        time_disp = re.sub(r"\s*or\s*", " or ", d["time"])

        opp_name = z2h(img["alt"]).strip()
        opp_name = re.split(r"\s*[○◯●△]\s*\d", opp_name)[0].strip()
        logo_file = img["src"].rsplit("/", 1)[-1]

        stadium_raw = z2h(stadium_m.group(1)).strip()
        # 先頭に紛れ込む「対戦相手名（＋スコア）」を取り除く
        if stadium_raw.startswith(opp_name):
            stadium_raw = stadium_raw[len(opp_name):].strip()
        stadium_raw = re.sub(r"^[○◯●△]\s*\d+\s*-\s*\d+\s*", "", stadium_raw).strip()
        stadium = normalize_stadium(stadium_raw) or "未定"
        ha = stadium_m.group(2)

        round_raw = z2h(d["round"])
        round_num_match = re.match(r"第(\d+)節", round_raw)
        round_val = int(round_num_match.group(1)) if round_num_match else round_raw

        entries.append({
            "comp": comp_key,
            "round": round_val,
            "home": True if ha == "HOME" else False,
            "sort": sort_date,
            "date": date_disp,
            "day": day_class,
            "dayLabel": day_label,
            "time": time_disp,
            "opp": opp_name,
            "logo": logo_file,
            "stadium": stadium,
        })
    return entries



def extract_table_rows(html: str, near_heading: str):
    """
    指定した見出し文字列（例:「戦績」）の後に最初に現れる <table> を探し、
    行ごとにセルのテキストのリストとして返す。
    """
    idx = html.find(near_heading)
    if idx == -1:
        return []
    table_start = html.find("<table", idx)
    if table_start == -1:
        return []
    table_end = html.find("</table>", table_start)
    if table_end == -1:
        return []
    table_html = html[table_start:table_end]

    rows = []
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.S):
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S)
        clean_cells = []
        for c in cells:
            c = re.sub(r"<[^>]+>", "", c)
            c = z2h(c).strip()
            clean_cells.append(c)
        if clean_cells:
            rows.append(clean_cells)
    return rows


def parse_results(html: str):
    """
    jleague.jp クラブページの「戦績」表から、消化済み試合のスコアを抽出する。
    戻り値: [{"sort": "YYYY-MM-DD", "scoreZelvia": int, "scoreOpp": int}, ...]

    表の想定フォーマット（見出し行を含む）:
      年月日 | KO時刻 | 対戦相手 | 会場 | スコア | 大会 | ...
      26/8/23 | 19:36 | 浦和 | MUFG国立 | 勝 3-1 | 明治安田Ｊ１ | ...

    スコア欄は常に「町田自身の得点-相手の得点」の順で書かれているため、
    home/away を問わずそのまま scoreZelvia / scoreOpp として使える。
    """
    rows = extract_table_rows(html, "戦績")
    results = []
    date_re = re.compile(r"^(\d{2})/(\d{1,2})/(\d{1,2})$")
    score_re = re.compile(r"(\d+)\s*-\s*(\d+)")

    for row in rows:
        if not row or not date_re.match(row[0]):
            continue  # 見出し行や不正な行はスキップ
        yy, mm, dd = date_re.match(row[0]).groups()
        year = 2000 + int(yy)
        sort_date = f"{year:04d}-{int(mm):02d}-{int(dd):02d}"

        score_cell = next((c for c in row if score_re.search(c)), None)
        if not score_cell:
            continue
        m = score_re.search(score_cell)
        results.append({
            "sort": sort_date,
            "scoreZelvia": int(m.group(1)),
            "scoreOpp": int(m.group(2)),
        })
    return results


# ルヴァンカップのホーム&アウェイ2試合制のラウンド（第1戦にも「第1戦」を付ける対象）
YBC_TWO_LEG_ROUNDS = ("準々決勝", "準決勝")


def normalize_round_labels(entries):
    """
    公式サイトはホーム&アウェイの第1戦を「準々決勝」、第2戦を「準々決勝 第2戦」のように
    表記することがあり、サイト上で表記がそろわない。そこで第1戦にも「第1戦」を付ける。
      ・ルヴァンの準々決勝・準決勝で「第◯戦」が付いていないもの
      ・同じ大会に「◯◯ 第2戦」があるのに、対になる「◯◯」に「第◯戦」が付いていないもの
    （手動追加分の「準決勝 第1戦」などとも表記が一致するので、保護ルールの判定にも効く）
    """
    second_leg_bases = set()
    for e in entries:
        r = e.get("round")
        if isinstance(r, str):
            m = re.match(r"^(.*?)\s*第2戦$", r)
            if m:
                second_leg_bases.add((e["comp"], m.group(1).strip()))
    for e in entries:
        r = e.get("round")
        if not isinstance(r, str) or "戦" in r:
            continue
        base = r.strip()
        if (e["comp"] == "YBC" and base in YBC_TWO_LEG_ROUNDS) or (e["comp"], base) in second_leg_bases:
            e["round"] = f"{base} 第1戦"
    return entries


def preserve_manual_entries(existing, new_entries):
    """
    既存の schedule.json にある J1/YBC のエントリーのうち、
    今回の公式サイトのスクレイプ結果（new_entries）に含まれていないものを返す。

    判定は2段階:
      1. (大会, 節) が同じものが new_entries にあれば、公式サイトの最新情報が優先なので捨てる
      2. (大会, 日付) が同じものが new_entries にあれば、同じ試合が表記違いで載った
         （例: 手動で「準々決勝 第1戦」、公式が「準々決勝」と表記）とみなして捨てる
         → 同じ大会で同じ日に2試合は無いので、二重表示を防げる

    どちらにも当てはまらないものだけが、公式サイト未掲載の手動追加分として残る。
    """
    new_keys = {(e["comp"], e["round"]) for e in new_entries}
    new_dates = {(e["comp"], e["sort"]) for e in new_entries}
    extra = []
    for e in existing:
        if e.get("comp") not in ("J1", "YBC"):
            continue
        if (e["comp"], e["round"]) in new_keys:
            continue
        if (e["comp"], e["sort"]) in new_dates:
            continue
        extra.append(e)
    return extra


def main():
    try:
        raw_html = fetch_html(SCHEDULE_URL)
    except Exception as e:
        print(f"[ERROR] ページ取得に失敗しました: {e}", file=sys.stderr)
        sys.exit(1)

    # --- 診断ログ: 取得できたHTMLの基本情報 ---
    print(f"[DEBUG] 取得したHTMLの長さ: {len(raw_html)} 文字", file=sys.stderr)
    for needle in ["試合日程一覧", "明治安田J1リーグ", "明治安田Ｊ１リーグ",
                   "ルヴァンカップ", "天皇杯", "team_logo", "<img"]:
        print(f"[DEBUG] '{needle}' を含むか: {needle in raw_html}", file=sys.stderr)

    sections = find_sections_raw(raw_html)
    print(f"[DEBUG] 見つかったセクション: {list(sections.keys())}", file=sys.stderr)
    for k, v in sections.items():
        print(f"[DEBUG]   {k} セクションの長さ: {len(v)} 文字", file=sys.stderr)

    new_entries = []
    if "J1" in sections:
        j1_entries = parse_section("J1", sections["J1"])
        print(f"[DEBUG] J1 パース結果: {len(j1_entries)} 件", file=sys.stderr)
        new_entries += j1_entries
    else:
        print("[DEBUG] J1 セクションが見つかりませんでした", file=sys.stderr)

    if "YBC" in sections:
        ybc_entries = parse_section("YBC", sections["YBC"])
        print(f"[DEBUG] YBC パース結果: {len(ybc_entries)} 件", file=sys.stderr)
        new_entries += ybc_entries
    else:
        print("[DEBUG] YBC セクションが見つかりませんでした", file=sys.stderr)

    # 2試合制のラウンドの第1戦に「第1戦」を付けて、第2戦と表記をそろえる
    normalize_round_labels(new_entries)

    # 公式サイト側が同じ試合を重複掲載してしまうことがある（例: 同一節が2回載る）ため、
    # (大会, 節) が重複するものは最初の1件だけを残す。
    deduped = []
    seen_keys = set()
    dup_count = 0
    for e in new_entries:
        k = (e["comp"], e["round"])
        if k in seen_keys:
            dup_count += 1
            continue
        seen_keys.add(k)
        deduped.append(e)
    if dup_count:
        print(f"[DEBUG] 重複していた試合を{dup_count}件除去しました", file=sys.stderr)
    new_entries = deduped

    # J1が見つかったのに0件だった場合、原因の切り分けのため内訳も出す
    if "J1" in sections and len(new_entries) == 0:
        plain = strip_tags(sections["J1"])
        rb = extract_round_date_blocks(plain)
        ib = extract_team_logo_images(sections["J1"])
        print(f"[DEBUG] J1内の「節・日付」ブロック数: {len(rb)}", file=sys.stderr)
        print(f"[DEBUG] J1内の「team_logo画像」タグ数: {len(ib)}", file=sys.stderr)
        print(f"[DEBUG] J1セクション冒頭300文字: {sections['J1'][:300]!r}", file=sys.stderr)

    # 天皇杯は「対戦相手未定」の間はスタジアム/HOME・AWAY表記が省略され
    # フォーマットが崩れやすいため自動パース対象から外し、既存データを保持する。

    if len(new_entries) < 30:
        # J1だけで38試合前後あるはずなので、極端に少ない場合はサイト構造の変化を疑い、
        # 既存ファイルを壊さないよう安全側に倒して終了する。
        print(f"[WARN] 取得できた試合数が少なすぎます（{len(new_entries)}件）。"
              f"サイト構造が変わった可能性があるため、schedule.json は更新しません。", file=sys.stderr)
        sys.exit(2)

    # 既存の schedule.json を読み込み、EMP・ACL2エントリーは保持したまま J1/YBC のみ差し替える
    if SCHEDULE_JSON.exists():
        existing = json.loads(SCHEDULE_JSON.read_text(encoding="utf-8"))
    else:
        existing = []
    kept_entries = [e for e in existing if e.get("comp") in ("EMP", "ACL2")]

    # J1/YBC は毎回ゼロから作り直すため、公式サイト側には存在しない
    # 「PK戦のスコア」(pkZelvia/pkOpp) のような手動追記情報は、
    # ここで既存データから引き継いでおかないと自動更新のたびに消えてしまう。
    # (例: 90分/延長が引き分けでもPKで決着した試合に、人力で追記したPK結果)
    pk_lookup = {
        (e["comp"], e["round"]): (e["pkZelvia"], e["pkOpp"])
        for e in existing
        if e.get("comp") in ("J1", "YBC")
        and isinstance(e.get("pkZelvia"), int)
        and isinstance(e.get("pkOpp"), int)
    }
    carried_pk = 0
    for e in new_entries:
        key = (e["comp"], e["round"])
        if key in pk_lookup and "pkZelvia" not in e:
            e["pkZelvia"], e["pkOpp"] = pk_lookup[key]
            carried_pk += 1
    if carried_pk:
        print(f"[DEBUG] 既存データからPK戦スコアを{carried_pk}件引き継ぎました", file=sys.stderr)

    # "manual": true の試合は、クラブ公式がまだキックオフ時刻を確定していない間
    # （「未定」や「or」表記の間）は、手動で入れた日付・時刻・会場・注記を優先する。
    # 対戦相手・ロゴ・HOME/AWAY はクラブ公式の値を使う。
    # クラブ公式に確定時刻が出たら公式を採用し、manual の印は外れる。
    MANUAL_FIELDS = ("date", "sort", "day", "dayLabel", "time", "stadium", "note", "dateTbd")
    manual_lookup = {
        (e["comp"], e["round"]): e
        for e in existing
        if e.get("comp") in ("J1", "YBC") and e.get("manual")
    }
    kept_manual = 0
    for e in new_entries:
        old = manual_lookup.get((e["comp"], e["round"]))
        if not old:
            continue
        # クラブ公式が「日付も時刻も1つに確定」しているときだけ公式を採用する。
        # 時刻だけ先に出て日付が「or」のまま、という段階では手動の確定内容を優先する
        official_confirmed = (bool(re.match(r"^\d{1,2}:\d{2}$", str(e.get("time", ""))))
                              and " or " not in str(e.get("date", "")))
        if official_confirmed:
            continue   # クラブ公式が確定 → 公式を採用（manual は付けない）
        for f in MANUAL_FIELDS:
            if f in old:
                e[f] = old[f]
            else:
                e.pop(f, None)
        e["manual"] = True
        kept_manual += 1
    if kept_manual:
        print(f"[DEBUG] 手動確定（manual）の日程を{kept_manual}件保持しました", file=sys.stderr)

    # "keepNote": true の注記（例: ACL Two決勝進出時の日程変更）は、クラブ公式に
    # 確定時刻が出たあとも消さずに引き継ぐ（同じ試合で日付が変わっていない場合）
    for e in new_entries:
        old = next((o for o in existing if o.get("comp") == e["comp"] and o.get("round") == e["round"]
                    and o.get("keepNote") and o.get("note")), None)
        if old and old.get("sort") == e.get("sort") and not e.get("note"):
            e["note"] = old["note"]
            e["keepNote"] = True

    # Jリーグ側の発表がクラブ公式サイトより早い場合、手動で入れた確定時刻・会場が
    # 次の自動更新で「未定」に戻ってしまう。同じ試合（大会・節が同じ）で日付も同じなら、
    # クラブ公式が「未定」の間は既存の確定値を引き継ぐ。日付が変わった場合は引き継がない。
    confirmed_lookup = {
        (e["comp"], e["round"]): e
        for e in existing
        if e.get("comp") in ("J1", "YBC")
    }
    carried_time = 0
    for e in new_entries:
        old = confirmed_lookup.get((e["comp"], e["round"]))
        if not old or old.get("sort") != e.get("sort"):
            continue
        if e.get("time") == "未定" and re.match(r"^\d{1,2}:\d{2}$", str(old.get("time", ""))):
            e["time"] = old["time"]
            carried_time += 1
        if e.get("stadium") == "未定" and old.get("stadium") and old["stadium"] != "未定":
            e["stadium"] = old["stadium"]
    if carried_time:
        print(f"[DEBUG] 既存データから確定済みキックオフ時刻を{carried_time}件引き継ぎました", file=sys.stderr)

    # 公式サイトにまだ載っていない試合（例: ルヴァン準々決勝のように
    # 「日付だけ先に決まっている」試合）を手動で追加した場合、
    # J1/YBC は毎回作り直すためそのままだと消えてしまう。
    # 公式サイトのスクレイプ結果に存在しない手動追加分はここで保持する。
    manual_extra = preserve_manual_entries(existing, new_entries)
    if manual_extra:
        print(f"[DEBUG] 公式サイト未掲載の手動追加分を{len(manual_extra)}件保持しました", file=sys.stderr)

    merged = new_entries + manual_extra + kept_entries
    merged.sort(key=lambda e: e["sort"])

    # jleague.jp の「戦績」表から消化済み試合のスコアを取得してマージする。
    # J1に限らず、天皇杯・ルヴァン・ACL2など、この表に載る大会はすべて対象にする
    # （日付が一致すれば反映するだけなので、大会を問わない）。
    # ここが失敗しても日程データ自体は活かしたいので、例外は握りつぶして続行する。
    scored_count = 0
    try:
        results_html = fetch_html(RESULTS_URL)
        results = parse_results(results_html)
        results_by_date = {r["sort"]: r for r in results}
        for m in merged:
            r = results_by_date.get(m["sort"])
            if r:
                m["played"] = True
                m["scoreZelvia"] = r["scoreZelvia"]
                m["scoreOpp"] = r["scoreOpp"]
                scored_count += 1
    except Exception as e:
        print(f"[WARN] 試合結果（スコア）の取得に失敗しました。日程のみ更新します: {e}", file=sys.stderr)

    SCHEDULE_JSON.write_text(
        json.dumps(merged, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    print(f"[OK] schedule.json を更新しました（{len(merged)}件: "
          f"J1/YBC {len(new_entries)}件 + EMP/ACL2(保持) {len(kept_entries)}件 / "
          f"スコア反映 {scored_count}件）")


if __name__ == "__main__":
    main()
