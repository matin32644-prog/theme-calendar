# -*- coding: utf-8 -*-
"""주도주 달력 «키움 테마 대조» 점검기 (2026-12-06, 텔레그램 14113 «1~7 전부» 중 6번)

달력은 네이버 테마(theme_groups.GROUPS)·뉴스 키워드·Haiku로 그날 급등주를 테마에 묶는다. 오분류는 사람이 overrides.json에 고친다.
이 점검기는 달력을 바꾸지 않는다. 키움 HTS 테마(142개, 구성 종목 포함)를 두 번째 사전으로 써서
«달력이 붙인 테마와 그 종목의 키움 테마가 하나도 안 겹치는» 종목을 오분류 의심으로 골라 알려 준다.

  키움 사전  raw/kiwoom_themes.json  {"built", "groups": {코드: 이름}, "stock": {종목코드: [그룹코드…]}}  7일마다 새로(약 2.5분)
  결과       raw/kiwoom_check/<yyyymmdd>.json (모든 테마·종목) · 관리자 채팅은 «주도 테마» 의심 종목이 있을 때만
  겹침 판정  달력 테마 이름(+ 굵은 테마면 그 네이버 테마 이름들)과 키움 테마 이름에서 2글자 넘는 낱말이 서로 들어 있거나
             한글 두 글자 조각이 2개 넘게 같으면 «겹침». 키움 테마가 아예 없는 종목은 의심으로 치지 않는다(판단 불가)
  키움 호출은 이 PC에서만 된다(깃허브 액션 불가)
  ⛔2026-12-06 판정: 태스크 안 켬, 손으로만. 키움 REST 테마는 142개·639종목뿐이고 낡았다(LCD·태블릿 PC는 있고 양자·초전도체·HBM·
     휴머노이드 없음, 이름 검색 «양자»·«보안»·«초전도» 0건, --days·--kind 바꿔도 142). 12/04 달력 7종목 중 5개는 키움 테마 없음,
     한컴위드는 키움 «전자결제»뿐이라 의심으로 떴지만 그날 기사는 «양자암호 테마 상승» → 키움 쪽이 틀림. 네이버 263개가 더 최신

    py -X utf8 kiwoom_theme_check.py                 최근 거래일 점검·알림
    py -X utf8 kiwoom_theme_check.py --date 20261204 --dry
    py -X utf8 kiwoom_theme_check.py --rebuild        키움 사전 새로 받기
"""
import datetime as dt
import html
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "C:/kiwoom")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kwcli_lib as KW  # noqa: E402
from theme_groups import GROUPS  # noqa: E402

BASE = Path(__file__).resolve().parent
SITE = BASE.parent
RAW = BASE / "raw"
DICT_P = RAW / "kiwoom_themes.json"
OUT_D = RAW / "kiwoom_check"
DRY = "--dry" in sys.argv
STOP = {"관련주", "테마", "대표주", "기타", "등", "산업", "관련", "생산", "소재", "부품", "장비"}


def send(msg):
    print(msg)
    if DRY:
        return
    try:
        import requests
        from kiwoom_config import TELEGRAM_TOKEN, ADMIN_ID
        requests.post("https://api.telegram.org/bot%s/sendMessage" % TELEGRAM_TOKEN, timeout=15,
                      data={"chat_id": ADMIN_ID, "text": msg, "parse_mode": "HTML", "disable_web_page_preview": True})
    except Exception as e:  # noqa: BLE001
        print("발송 실패:", e)


def build_dict():
    groups = KW.rows(KW.run("domestic", "themes", "lookup", "--kind", "all", "--days", "1", "--sort", "change-top",
                            "--exchange", "KRX", "--pages", "0", timeout=300))
    g = {x["thema_grp_cd"]: x["thema_nm"] for x in groups}
    stock = {}
    for cd in g:
        try:
            for m in KW.rows(KW.run("domestic", "themes", "by-stock", "--code", cd, "--exchange", "KRX", "--days", "1")):
                stock.setdefault(m["stk_cd"], []).append(cd)
        except KW.KiwoomError as e:
            print("그룹 %s 실패: %s" % (cd, e))
    d = {"built": dt.date.today().isoformat(), "groups": g, "stock": stock}
    RAW.mkdir(exist_ok=True)
    tmp = DICT_P.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, DICT_P)
    print("키움 사전: 그룹 %d · 종목 %d" % (len(g), len(stock)))
    return d


def load_dict():
    if "--rebuild" not in sys.argv and DICT_P.exists():
        d = json.loads(DICT_P.read_text(encoding="utf-8"))
        if (dt.date.today() - dt.date.fromisoformat(d["built"])).days < 7:
            return d
    return build_dict()


def words(s):
    return {w for w in re.split(r"[\s·/(),_\-\[\]&+.]+", s or "") if len(w) >= 2 and w not in STOP}


def bigrams(s):
    s = re.sub(r"[^가-힣A-Za-z0-9]", "", s or "")
    return {s[i:i + 2] for i in range(len(s) - 1)}


def overlap(ours, kiwoom_name):
    """ours = 달력 쪽 이름들, kiwoom_name = 키움 테마 이름 하나 → 겹치면 True"""
    kw_words, kw_bi = words(kiwoom_name), bigrams(kiwoom_name)
    for o in ours:
        ow = words(o)
        if any(a in kiwoom_name for a in ow) or any(b in o for b in kw_words):
            return True
        if len(bigrams(o) & kw_bi) >= 2:
            return True
    return False


def latest_day(date=None):
    for p in sorted((SITE / "data").glob("20??-??.json"), reverse=True):
        m = json.loads(p.read_text(encoding="utf-8"))
        days = sorted(m.get("days", []), key=lambda x: x["d"])
        if date:
            hit = [x for x in days if x["d"] == date]
            if hit:
                return hit[0]
        elif days:
            return days[-1]
    return None


def check(day, kd):
    G, S = kd["groups"], kd["stock"]
    out = []
    for t in day.get("themes", []):
        if t.get("etc"):
            continue
        ours = [t["name"]] + GROUPS.get(t["name"], [])
        cnt = Counter()
        rows = []
        for s in t["stocks"]:
            kn = [G[c] for c in S.get(s["c"], []) if c in G]
            cnt.update(kn)
            hit = [k for k in kn if overlap(ours, k)]
            rows.append({"c": s["c"], "n": s["n"], "kiwoom": kn, "match": hit,
                         "suspect": bool(kn) and not hit})
        top = cnt.most_common(1)
        out.append({"theme": t["name"], "lead": bool(t.get("lead")), "stocks": rows,
                    "kiwoom_top": [top[0][0], top[0][1], len(t["stocks"])] if top else None})
    return out


def main():
    date = sys.argv[sys.argv.index("--date") + 1] if "--date" in sys.argv else None
    day = latest_day(date)
    if not day:
        print("달력 날짜 없음", date)
        return
    d = day["d"]
    if not date and d != dt.date.today().strftime("%Y%m%d") and not DRY:
        print("오늘 달력이 아직 없음(마지막 %s), 건너뜀" % d)
        return
    try:
        kd = load_dict()
    except KW.KiwoomError as e:
        send("⚠️ <b>주도주 달력 키움 대조 실패</b>\n%s" % html.escape(str(e)))
        sys.exit(1)
    res = check(day, kd)
    n_all = sum(len(t["stocks"]) for t in res)
    sus = [(t, s) for t in res for s in t["stocks"] if s["suspect"]]
    print("%s · 테마 %d · 종목 %d · 의심 %d" % (d, len(res), n_all, len(sus)))
    for t in res:
        kt = t["kiwoom_top"]
        print(" %s%s  키움 최다: %s" % ("★" if t["lead"] else " ", t["theme"], "%s %d/%d" % tuple(kt) if kt else "-"))
        for s in t["stocks"]:
            print("    %s %s  %s  키움=%s" % ("❓" if s["suspect"] else ("✓" if s["match"] else "·"), s["n"],
                                           ",".join(s["match"])[:40], ",".join(s["kiwoom"])[:60]))
    if not DRY:
        OUT_D.mkdir(parents=True, exist_ok=True)
        (OUT_D / ("%s.json" % d)).write_text(json.dumps({"d": d, "themes": res}, ensure_ascii=False), encoding="utf-8")
    lead_sus = [(t, s) for t, s in sus if t["lead"]]
    if lead_sus:
        lines = ["🧭 <b>주도주 달력 키움 대조</b> %s/%s · 주도 테마 오분류 의심 %d" % (d[4:6].lstrip("0"), d[6:].lstrip("0"), len(lead_sus))]
        for t, s in lead_sus[:6]:
            lines.append("• %s: 달력 «%s» · 키움 %s" % (html.escape(s["n"]), html.escape(t["theme"]),
                                                    html.escape(", ".join(s["kiwoom"][:3]))))
        lines.append("고칠 게 있으면 «OO는 OO 테마»처럼 말해 주세요(overrides.json에 한 줄)")
        send("\n".join(lines))


if __name__ == "__main__":
    main()
