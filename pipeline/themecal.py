# -*- coding: utf-8 -*-
"""
국내장 테마주 달력 — 2026-10-07 착수 (사용자 요청: 그날 실제 주도한 테마·주도주 아카이브)

흐름
  collect  평일 16:30  네이버 상승 상위(코스피·코스닥) → raw/days/YYYYMMDD.json (기준보다 넉넉히 +4%·10억 이상 저장)
  nxt      평일 20:40  그날 급등주의 넥스트레이드 장후 가격 → raw/nxt/YYYYMMDD.json
  news               급등주별 그날 뉴스 1건(이유·출처) → raw/news_cache/<code>.json
  build              raw → site/data/YYYY-MM.json (테마 배정, 3개월 주도 횟수)
  publish            site/ 를 깃허브에 push (GitHub Pages)
  daily --close|--nxt  위 단계를 한 번에
  backfill           raw/prices.json(fetch_prices.py) → 과거 raw/days 생성

급등 기준(THRESH_*)은 바꿔도 된다. build가 raw 전체로 다시 계산한다.
RAW_MIN_* 아래로 내리면 collect/backfill부터 다시 돌려야 한다.
"""
import html
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent))
from theme_keywords import keyword  # noqa: E402   (2026-10-07 굵은 40개 묶음 → 키워드 테마로 교체)
import news_keywords as NK  # noqa: E402            (2026-10-07 뉴스 키워드 테마: 페스트 오분류 사건)
import krx_close as KC  # noqa: E402                (2026-10-14 KRX 정규장 종가 복원: 애프터마켓 섞임 사건)
import news_review as NR  # noqa: E402              (2026-10-18 뉴스 테마 AI 검토: 향해·북미 오탐 사건)
import spikes as SP  # noqa: E402                   (2026-12-04 장중 고가 +15% & 거래대금 1,000억↑, 사용자 13970)
import math

# ── 설정 ─────────────────────────────────────────────
THRESH_CHG = 7.0          # 급등: 정규장 등락률 % 이상
THRESH_VALUE = 200.0      # 급등: 거래대금 억원 이상 (2026-10-07 사용자 지시로 30 → 200 "타이트하게")
RAW_MIN_CHG = 4.0         # 원자료 저장 하한
RAW_MIN_VALUE = 10.0
LEAD_MIN = 3              # 주도(빨강) 테마 최소 종목 수
LEAD_SCORE = 4.0         # 또는 거래대금 점수 합이 이 이상이면 2종목이어도 주도 (예: 1.7조+수백억 = MLCC 8/13)
LEAD_MAX = 3              # 주도 테마 최대 개수
THEME_MIN = 2             # 테마로 묶는 최소 종목 수
NEWS_MONEY = 1 / 3        # 뉴스 테마가 맨 앞에 서려면 그날 가장 큰 테마 거래대금의 이 비율 이상 (2026-12-08)
NEWS_MERGE_X = 3.0        # 뉴스 테마 종목은 이 배수 넘게 큰 그날 네이버 테마의 구성 종목이면 그쪽으로 (2026-12-08)
WINDOW = 63               # "3개월" = 63거래일
VALUE_UNIT = 200.0       # 거래대금 가점: 200억=1점, 2,000억=2점, 2조=3점 (2026-10-07 사용자 "수천억~조 단위엔 가점")
BACKFILL_FROM = "20260102"   # 2026-10-07 사용자 요청으로 7월 → 1월부터 소급
NEW_LOOKBACK = 20        # "NEW" = 직전 20거래일 동안 한 번도 테마로 안 나왔던 키워드
COOL_DAYS = 3            # "식는 테마" = 직전 3거래일 안에 주도였는데 오늘은 주도 아님(최대 3개)
STAT_H = (1, 5, 20)      # 성과 통계: 다음 날 시가 매수 → N거래일 뒤 종가, 지수 대비
BREADTH_HI = 0.70        # 찐 대장: 주도 테마의 거래대금 1위 + 테마 확산도 70%↑(구성 5종목↑). 미달이면 "혼자 튐"
BREADTH_MIN_N = 5        # (2026-10-07 65일 검정: 찐 대장 +0.5/+0.1% vs 혼자 튐 −3.9/−6.0%, 1/5일 지수 대비)
BASE_TOP = 1200          # 기준선 = 시총 상위 1,200 보통주에서 무작위 400개 · 매일 아무 날에 샀다면 (2026-10-07 factstock 방식)
BASE_N = 400             #   "승률 35%"가 좋은지 나쁜지 읽으려면 같은 정의의 비교선이 필요하다
LIMIT_UP = 29.5          # 그날 온도: 상한가 = +29.5% 이상

BASE = Path(__file__).parent              # 저장소/pipeline
RAW = BASE / "raw"
SITE = BASE.parent                         # 저장소 루트 = GitHub Pages
IN_ACTIONS = bool(os.environ.get("GITHUB_ACTIONS"))
KST = timezone(timedelta(hours=9))
H = {"User-Agent": "Mozilla/5.0"}
API = "https://m.stock.naver.com/api"
for d in ("days", "nxt", "news_cache", "search_cache", "gnews_cache"):
    (RAW / d).mkdir(parents=True, exist_ok=True)
(SITE / "data").mkdir(parents=True, exist_ok=True)


def jget(url, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, headers=H, timeout=15)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        time.sleep(1 + i)
    return None


def num(s):
    try:
        return float(str(s).replace(",", ""))
    except Exception:
        return 0.0


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def load(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


# ── 테마 구성 ─────────────────────────────────────────
def refresh_themes(force=False):
    p = RAW / "naver_themes.json"
    if p.exists() and not force and time.time() - p.stat().st_mtime < 7 * 86400:
        return
    groups = []
    for pg in (1, 2, 3, 4):
        j = jget(f"{API}/stocks/theme?page={pg}&pageSize=100")
        if not j or not j.get("groups"):
            break
        groups += j["groups"]
    mem = {}
    for g in groups:
        out, pg = [], 1
        while True:
            j = jget(f"{API}/stocks/theme/{g['no']}?page={pg}&pageSize=100") or {}
            st = j.get("stocks", [])
            out += [[s["itemCode"], s["stockName"]] for s in st]
            if len(st) < 100:
                break
            pg += 1
        mem[str(g["no"])] = {"name": g["name"], "stocks": out}
    # 수집 실패 시 기존 파일 유지. 이름만 받고 구성 종목이 비어도 실패다(2026-12-24 코덱스 A2 G-35)
    n, n0 = (sum(len(v["stocks"]) for v in m.values()) for m in (mem, load(p, {}) or {}))
    if len(mem) > 200 and n >= max(1000, 0.7 * n0):
        save(p, mem)
    else:
        print("테마 사전 수집 부족 → 기존 유지", len(mem), n, n0)
    print("themes", len(mem))


TSIZE = {}                                # 키워드 테마별 구성 종목 수(작을수록 구체적)


def keyword_members():
    mem = load(RAW / "naver_themes.json", {})
    out = defaultdict(set)
    for v in mem.values():
        g = keyword(v["name"])
        if g:
            out[g].update(c for c, _ in v["stocks"])
    return out


def breadth_from_changes(chg):
    """chg: {종목코드: 등락률} → {키워드: [상승 수, 집계 수]} (2026-10-07 '테마 확산도', 투자왕닷컴 positive_breadth 착안)"""
    out = {}
    for g, codes in keyword_members().items():
        v = [chg[c] for c in codes if c in chg]
        if v:
            out[g] = [sum(x > 0 for x in v), len(v)]
    return out


def breadth_today():
    """장 마감 뒤 네이버 테마 상세(테마당 1~2회 호출)로 전 구성종목 등락을 모은다"""
    mem = load(RAW / "naver_themes.json", {})

    def job(no):
        res, pg = {}, 1
        while True:
            j = jget(f"{API}/stocks/theme/{no}?page={pg}&pageSize=100") or {}
            st_ = j.get("stocks", [])
            for x in st_:
                res[x["itemCode"]] = num(x.get("fluctuationsRatio"))
            if len(st_) < 100:
                return res
            pg += 1
    chg = {}
    with ThreadPoolExecutor(6) as ex:
        for r in ex.map(job, list(mem)):
            chg.update(r)
    return breadth_from_changes(chg)


def stock_groups():
    mem = load(RAW / "naver_themes.json", {})
    sg = defaultdict(set)
    members = defaultdict(set)
    for v in mem.values():
        g = keyword(v["name"])
        if g is None:
            continue
        for code, _ in v["stocks"]:
            sg[code].add(g)
            members[g].add(code)
    TSIZE.clear()
    TSIZE.update({g: len(c) for g, c in members.items()})
    return sg, set()


def weight(s):
    return 1 + math.log10(max(s["val"], VALUE_UNIT) / VALUE_UNIT)


# ── 수집 ─────────────────────────────────────────────
def index_today():
    out = {}
    for ix in ("KOSPI", "KOSDAQ"):
        j = jget(f"{API}/index/{ix}/basic") or {}
        out[ix] = {"chg": num(j.get("fluctuationsRatio")), "at": j.get("localTradedAt", "")[:10]}
    return out


TV_SCAN = "https://scanner.tradingview.com/korea/scan"


def tv_today():
    """트레이딩뷰 스캐너 = KRX 정규장 시세(넥스트레이드 애프터마켓 미포함), 한 번 호출로 전 종목.
    {code: (종가, 등락률 %, 거래대금 억원 = 종가×거래량)}. 2026-10-14 도입:
    네이버 시세는 장 마감 뒤 애프터마켓 가격이 섞여 정규장 등락률과 어긋났다(국제약품 10/13 사이트 +16.56% · KRX +15.40%)"""
    body = {"columns": ["name", "close", "change", "Value.Traded", "type", "subtype", "high"], "range": [0, 8000],
            "markets": ["korea"]}
    r = requests.post(TV_SCAN, json=body, headers=H, timeout=30)
    out = {}
    for x in r.json().get("data", []):
        code, cl, chg, val, ty, sub, hi = x["d"]
        if ty != "stock" or sub != "common" or not cl or chg is None or val is None:
            continue
        prev = float(cl) / (1 + float(chg) / 100)   # 2026-12-04: 고가 등락률(장중 큰돈 ⚡)용 전일 종가
        hip = (float(hi) / prev - 1) * 100 if hi else None
        out[str(code)] = (float(cl), float(chg), float(val) / 1e8, hip)
    return out


def naver_up():
    """네이버 상승 상위(통합 시세). 이름·시장 확인용 + 트레이딩뷰 실패 시 대체 자료"""
    got = {}
    for mk in ("KOSPI", "KOSDAQ"):
        pg = 1
        while pg < 20:
            j = jget(f"{API}/stocks/up/{mk}?page={pg}&pageSize=100") or {}
            st = j.get("stocks", [])
            for s in st:
                got[s["itemCode"]] = dict(s, mk=mk)
            if not st or num(st[-1].get("fluctuationsRatio")) < RAW_MIN_CHG:
                break
            pg += 1
    return got


def name_mk(code, nav, names, mkc):
    """(이름, 시장, 보통주 여부). 네이버 상승 목록 → 저장된 이름·시장 → 네이버 종목 기본정보 순"""
    if code in nav:
        s = nav[code]
        return s["stockName"], s["mk"], s.get("stockEndType") == "stock"
    if code in names and code in mkc:
        return names[code], mkc[code], True
    j = jget(f"{API}/stock/{code}/basic") or {}
    nm = j.get("stockName") or names.get(code) or code
    mk = (j.get("stockExchangeType") or {}).get("name") or mkc.get(code) or "KOSDAQ"
    return nm, mk, j.get("stockEndType", "stock") == "stock" and mk in ("KOSPI", "KOSDAQ")   # 코넥스 제외


def collect():
    today = datetime.now(KST).strftime("%Y-%m-%d")
    ix = index_today()
    if not ix["KOSPI"]["at"]:                 # 못 읽은 것을 휴장으로 읽지 않는다(코덱스 A2 G-09)
        raise RuntimeError("코스피 거래일을 못 읽음")
    if ix["KOSPI"]["at"] != today:
        print("휴장 또는 데이터 없음:", ix)
        return None
    nav = naver_up()
    try:
        tv = tv_today()
    except Exception as e:
        print("트레이딩뷰 실패", e)
        tv = {}
    stocks = []
    if len(tv) > 1500:
        price_src = "krx_tv"
        names, mkc = load(RAW / "names.json", {}), load(RAW / "mk.json", {})
        spk, wide = [], []                   # ⚡ 장중 큰돈: 고가 +15% & 거래대금 1,000억↑ (종가가 밀린 종목도)
        for code, (cl, chg, val, hip) in tv.items():
            if code[-1] != "0" or hip is None or hip < SP.HI_MIN - 1e-6:
                continue
            # 2026-12-11: 스캐너 val = 종가×거래량이라 KRX 실제 대금과 어긋난다 → 거래량×고가(실제 대금의 상한)로 넓게
            # 후보를 남기고(spikes_cand.json), PC spikes_kw.py가 키움 10분봉 대금으로 확정한 날은 SP.day()가 덮지 않는다
            upper = val * (1 + hip / 100) / (1 + chg / 100)
            if upper < SP.VAL_MIN:
                continue
            name, mk, ok = name_mk(code, nav, names, mkc)
            if ok and "스팩" not in name:
                wide.append((code, name, hip, chg, upper))
                if SP.passes(hip, val):
                    spk.append((code, name, hip, chg, val))
        print("장중 큰돈", SP.day(today.replace("-", ""), spk, wide))
        for code, (cl, chg, val, hip) in tv.items():
            if code[-1] != "0" or chg < RAW_MIN_CHG or val < RAW_MIN_VALUE:
                continue
            name, mk, ok = name_mk(code, nav, names, mkc)
            if not ok or "스팩" in name:
                continue
            mkc[code] = mk
            stocks.append({"code": code, "name": name, "mk": mk, "chg": round(chg, 2),
                           "val": round(val, 1), "close": cl})
        save(RAW / "mk.json", mkc)
        br = breadth_from_changes({c: v[1] for c, v in tv.items()})
    else:                                    # 대체: 네이버 통합 시세(애프터마켓이 섞인다)
        price_src = "naver_int"
        notify_fail(f"트레이딩뷰 KRX 시세({len(tv)}종목) → 네이버 통합 시세로 대체")
        for code, s in nav.items():
            chg, name = num(s.get("fluctuationsRatio")), s["stockName"]
            if s.get("stockEndType") != "stock" or code[-1] != "0" or "스팩" in name:
                continue
            val = num(s.get("accumulatedTradingValue")) / 100     # 백만원 → 억원
            if chg >= RAW_MIN_CHG and val >= RAW_MIN_VALUE:
                stocks.append({"code": code, "name": name, "mk": s["mk"], "chg": round(chg, 2),
                               "val": round(val, 1), "close": num(s.get("closePrice"))})
        try:
            br = breadth_today()
        except Exception as e:
            print("breadth fail", e)
            br = {}
    d = today.replace("-", "")
    save(RAW / "days" / f"{d}.json", {"date": d, "kospi": ix["KOSPI"]["chg"], "kosdaq": ix["KOSDAQ"]["chg"],
                                      "src": "naver_live", "price": price_src, "stocks": stocks, "breadth": br})
    print("collect", d, len(stocks), price_src)
    return d


def nxt(d=None):
    d = d or datetime.now(KST).strftime("%Y%m%d")
    day = load(RAW / "days" / f"{d}.json")
    if not day:
        print("본장 기록 없음", d)
        return
    out, bad = {}, 0
    want = [s for s in day["stocks"] if passes(s)]
    for s in want:
        j = jget(f"{API}/stock/{s['code']}/basic") or {}
        bad += not j.get("stockName")
        o = j.get("overMarketPriceInfo") or {}
        p = num(o.get("overPrice"))
        if p > 0 and s["close"] > 0 and str(o.get("localTradedAt", ""))[:10].replace("-", "") == d:
            prev = s["close"] / (1 + s["chg"] / 100)
            out[s["code"]] = {"tot": round((p / prev - 1) * 100, 2), "ext": round((p / s["close"] - 1) * 100, 2),
                              "sess": o.get("tradingSessionType", "")}
        time.sleep(0.05)
    if bad and bad * 2 >= len(want):          # 못 받은 빈 파일이 «오늘 넥장 끝» 표시가 되지 않게(코덱스 A2 G-26)
        raise RuntimeError(f"넥장 시세를 못 받음 {bad}/{len(want)}종목")
    save(RAW / "nxt" / f"{d}.json", out)
    print("nxt", d, len(out))


def backfill():
    p = load(RAW / "prices.json")
    uni, pr = p["universe"], p["prices"]
    ix = {k: {r[0]: r[4] for r in pr[k]} for k in ("KOSPI", "KOSDAQ")}
    dates = sorted(d for d in ix["KOSPI"] if d >= BACKFILL_FROM)
    alld = sorted(ix["KOSPI"])
    by_date = defaultdict(list)
    for code, rows in pr.items():
        if code in ("KOSPI", "KOSDAQ"):
            continue
        for i in range(1, len(rows)):
            d, prev, cl, vol = rows[i][0], rows[i - 1][4], rows[i][4], rows[i][5]
            if d < BACKFILL_FROM or prev <= 0:
                continue
            chg = (cl / prev - 1) * 100
            val = cl * vol / 1e8
            if chg >= RAW_MIN_CHG and val >= RAW_MIN_VALUE:
                info = uni.get(code, {})
                by_date[d].append({"code": code, "name": info.get("name", code), "mk": info.get("market", ""),
                                   "chg": round(chg, 2), "val": round(val, 1), "close": cl})
    for d in dates:
        i = alld.index(d)
        k = {m: round((ix[m][d] / ix[m][alld[i - 1]] - 1) * 100, 2) for m in ("KOSPI", "KOSDAQ")}
        f = RAW / "days" / f"{d}.json"
        if f.exists() and (load(f) or {}).get("src") == "naver_live":
            continue                                   # 실시간 수집본이 있으면 덮지 않음
        save(f, {"date": d, "kospi": k["KOSPI"], "kosdaq": k["KOSDAQ"], "src": "backfill",
                 "stocks": by_date.get(d, [])})
    print("backfill days", len(dates))


def krx_repair(start="20260901"):
    """raw/krx_px.json(krx_close.py, PC 전용)으로 start 이후 day 파일의 종목 등락률·확산도를 KRX 정규장 기준으로 다시 쓴다.
    2026-10-14: 9월 중순부터 네이버 종가에 넥스트레이드 애프터마켓이 섞여 급등 목록이 어긋났다(9월 60건·10월 25건 들고남).
    넥장 파일(nxt)도 장후 가격을 보존한 채 기준(KRX 종가)만 바꿔 다시 계산한다."""
    P = load(RAW / "krx_px.json")
    uni = (load(RAW / "prices.json") or {}).get("universe", {})
    names, mkc = load(RAW / "names.json", {}), load(RAW / "mk.json", {})
    days = sorted(p.stem for p in (RAW / "days").glob("*.json"))
    for i, d in enumerate(days):
        if d < start or i == 0:
            continue
        p = days[i - 1]
        f = RAW / "days" / f"{d}.json"
        day = load(f)
        old = {s["code"]: s for s in day["stocks"]}
        chg, stocks, unconfirmed = {}, [], 0
        for c, r in P.items():
            a, b = r.get(p), r.get(d)
            if not a or not b or a[1] <= 0:
                continue
            if not b[3]:
                unconfirmed += 1
                continue
            x = (b[1] / a[1] - 1) * 100
            chg[c] = x
            v = b[1] * b[2] / 1e8
            if c[-1] != "0" or x < RAW_MIN_CHG or v < RAW_MIN_VALUE:
                continue
            nm = (old.get(c) or {}).get("name") or names.get(c) or uni.get(c, {}).get("name")
            mk = (old.get(c) or {}).get("mk") or mkc.get(c) or uni.get(c, {}).get("market")
            if not nm or not mk:
                nm2, mk2, ok = name_mk(c, {}, names, mkc)
                if not ok:
                    continue
                nm, mk = nm or nm2, mk or mk2
            if "스팩" in nm:
                continue
            mkc[c] = mk
            stocks.append({"code": c, "name": nm, "mk": mk, "chg": round(x, 2), "val": round(v, 1), "close": b[1]})
        if unconfirmed > 100:
            print(d, "KRX 종가 미확정", unconfirmed, "→ 건너뜀")
            continue
        nf = RAW / "nxt" / f"{d}.json"
        nx = load(nf, {})
        if nx:
            for c, v in nx.items():
                o = old.get(c)
                if not o or c not in P or d not in P[c] or p not in P[c]:
                    continue
                over = o["close"] * (1 + v["ext"] / 100)          # 장후 가격(그때 저장한 값에서 복원)
                kc, kp = P[c][d][1], P[c][p][1]
                v["ext"], v["tot"] = round((over / kc - 1) * 100, 2), round((over / kp - 1) * 100, 2)
            save(nf, nx)
        a_ = {c for c, s in old.items() if s["chg"] >= THRESH_CHG and s["val"] >= THRESH_VALUE}
        b_ = {s["code"] for s in stocks if s["chg"] >= THRESH_CHG and s["val"] >= THRESH_VALUE}
        day["stocks"], day["breadth"], day["price"] = stocks, breadth_from_changes(chg), "krx_fix"
        save(f, day)
        print(d, "급등", len(a_), "→", len(b_), "빠짐", sorted(old[c]["name"] for c in a_ - b_)[:6],
              "새로", sorted(s["name"] for s in stocks if s["code"] in b_ - a_)[:6])
    save(RAW / "mk.json", mkc)


# ── 뉴스 ─────────────────────────────────────────────
UPW = re.compile(r"급등|상승|강세|상한가|오름|↑|신고가|돌파|껑충|날개|훨훨|불기둥|폭등|반등|랠리|활짝|上|웃음꽃|방긋|들썩|"
                 r"훈풍|폭풍매수|질주|치솟|솟구")


def passes(s):
    return s["chg"] >= THRESH_CHG and s["val"] >= THRESH_VALUE


def news_items(code, oldest, newest):
    """oldest~newest(YYYYMMDD) 날짜의 이유를 고를 수 있게 기사를 캐시에 모은다. 이미 덮고 있으면 재사용."""
    f = RAW / "news_cache" / f"{code}.json"
    c = load(f, {"items": [], "oldest": "99999999", "fetched": ""})
    now = datetime.now(KST).strftime("%Y%m%d%H%M")
    need_old = c["oldest"] > oldest
    need_new = c["fetched"] < newest + "1800" and c["fetched"] < now
    if not need_old and not need_new:
        return c["items"]
    stop = oldest if need_old else c["fetched"][:8]
    got_all = []
    for pg in range(1, 41):
        j = jget(f"{API}/news/stock/{code}?pageSize=50&page={pg}")
        got = [it for g in (j or []) for it in g.get("items", [])]
        if not got:
            break
        got_all += [{"dt": it["datetime"], "t": html.unescape(it.get("titleFull") or it["title"]),
                     "o": it.get("officeName", ""), "u": it.get("mobileNewsUrl", "")} for it in got]
        if min(it["datetime"] for it in got)[:8] < stop:
            break
    nm = clean_name(load(RAW / "names.json", {}).get(code, ""))
    if nm:                                   # 이유로 쓰는 건 종목명이 제목에 있는 기사뿐 → 나머지는 저장 안 함
        got_all = [x for x in got_all if nm in x["t"]]
    merged = {x["u"] or x["dt"] + x["t"]: x for x in c["items"] + got_all}
    allit = sorted(merged.values(), key=lambda x: x["dt"], reverse=True)
    reached = min((x["dt"][:8] for x in got_all), default="99999999")
    c = {"items": allit, "oldest": min(c["oldest"], reached if need_old else c["oldest"]), "fetched": now}
    save(f, c)
    return allit


SH = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0 Safari/537.36", "Accept-Language": "ko-KR,ko;q=0.9"}
ROBOT = re.compile(r"주가,? ?\d+월 ?\d+일|장중 [\d,]+원|회전율|거래량 상위|상승률 상위|\d+% (?:상승|하락) 마감$|"
                   r"장중수급포착|동시 순매수|급등세\.\.\. ?왜|주가 [+-]?\d")
WHY = re.compile(r"수혜|기대|계약|공급|실적|인수|승인|임상|개발|협력|MOU|정책|수주|흑자|상장|지정|선정|출시|투자|"
                 r"합병|특허|정부|美|中|엔비디아|마이크론|테슬라|애플|삼성|SK|부각|러브콜|모멘텀|소식|발표")


def clean_name(name):
    return re.sub(r"\(.*?\)", "", name).strip()


# ── 이유 기사 거르기 (2026-12-04 donsan 벤치마킹, 사용자 13968 «1») ──
# 12/3 이유 기사 52개 중 9개가 엉뚱했다: 종목명이 제목에 «글자로 들어 있기만» 하면 통과해서
# 우리기술 → «우리기술투자» 기사, GS → «GS건설», 두산 → «두산에너빌리티» 기사가 붙었고(다른 회사),
# 점수 문턱이 없어 «공공미술 공모전»·«브랜드평판»·«국민연금 지분» 같은 비재료 기사도 붙었다.
# 원칙: 엉뚱한 이유보다 빈칸(«그날 종목 기사 없음 · 테마 동반 강세»)이 낫다. donsan도 이유와 겹칠 때만 기사를 붙인다.
JUNK = re.compile(r"브랜드\s?평판|공모전|퇴직연금|국민연금|담보\s?계약|주식\s?담보|사회공헌|봉사활동|기부금|성금|장학금|후원|"
                  r"시상식|장관상|임원\s?인사|정기\s?인사|인사\s?단행|채용|전환사채|교환사채|전환청구|CB\s?발행|EB\s?발행|"
                  r"고객\s?만족|우수사업자|우수기업|ESG\s?평가|지분율?\s?[\d.]+%로|자기주식\s?(?:보통주식\s?)?[\d,]+주\s?처분|"
                  r"순매도|하락 마감|커뮤니티 포스트|프로야구|KBO|K리그|야구|축구|배구|농구|수상자")
# 이유로 붙이려면 «오른 이야기»여야 한다: 주가 움직임(특징주·급등…) 또는 재료 단어 또는 그 테마 이름이 제목에 있을 것
RELEVANT = re.compile(r"특징주|수주|계약|공급|납품|인수|합병|승인|임상|허가|기술이전|기술수출|흑자|실적|사상 최대|역대 최대|"
                      r"MOU|협력|특허|수혜|부각|기대감|러브콜|모멘텀|정책|정부|상용화|양산|무상증자|자사주 소각|공개매수|"
                      r"상장|선정|수출|투자 유치|증설|출시|[123]상|목표\s?주?가\s?상향|관련주")


def load_ov():
    """사람 수정 파일 pipeline/overrides.json (2026-12-04, donsan labels.js 방식: 사람이 고친 값이 언제나 우선)
    pin {종목명: 테마} 모든 날 그 종목의 테마 후보를 하나로(업종 사전) · day {yyyymmdd: {종목명: 테마}} 그날만, 가장 강함
    rename {yyyymmdd: {옛 이름: 새 이름}} 그날 테마 이름만 바꿈(마지막에 적용) · nowhy ["yyyymmdd|종목명"] 그 이유 기사 빼기"""
    try:
        return json.loads((BASE / "overrides.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


OV = {}
WHY_MIN = 1               # 이유 기사 최소 점수(best_search, RELEVANT를 통과한 것 중). 아래면 붙이지 않는다
ALIAS = ["LS전선", "LS일렉트릭", "LS마린솔루션", "GS칼텍스", "GS리테일", "SK온", "SK에코플랜트", "SK실트론", "삼성디스플레이",
         "현대오일뱅크", "한화에어로", "한화오션", "두산에너빌", "두산밥캣", "두산로보틱스", "HD현대일렉", "현대일렉트릭",
         "LG디스플레이", "LG에너지", "GS샵", "GS25", "GS에너지", "GS EPS", "CJ제일제당", "카카오뱅크", "카카오페이", "미래에셋증권", "미래에셋생명", "삼성바이오"]
ALL_NAMES = set()         # build()가 채운다: 전 종목 이름 + ALIAS
_SUP = {}


def name_ok(q, t):
    """제목 t에 종목명 q가 «그 회사로» 나오나. 더 긴 다른 이름(우리기술 ⊂ 우리기술투자, GS ⊂ GS건설)의 일부로만 나오면 아니다"""
    if q not in t:
        return False
    sup = _SUP.get(q)
    if sup is None:
        sup = _SUP[q] = sorted((n for n in ALL_NAMES if q in n and n != q), key=len, reverse=True)
    rest = t
    for n in sup:
        if n in rest:
            rest = rest.replace(n, "■")
    return q in rest


def search_news(name, d, fetch=True):
    """네이버 뉴스 웹 검색(그날 날짜 필터) 결과를 캐시. 종목 뉴스 API는 소형주 기사가 거의 안 걸려서 이게 주 소스다."""
    q = clean_name(name)
    f = RAW / "search_cache" / f"{d}_{re.sub(r'[^0-9A-Za-z가-힣]', '_', q)}.json"
    c = load(f)
    if c is not None or not fetch:
        return c
    dd = f"{d[:4]}.{d[4:6]}.{d[6:]}"
    u = ("https://search.naver.com/search.naver?where=news&sort=0&query=" + requests.utils.quote(q) +
         f"&ds={dd}&de={dd}&nso=so:r,p:from{d}to{d}")
    for i in range(3):
        try:
            r = requests.get(u, headers=SH, timeout=15)
            if r.status_code == 200:
                break
        except Exception:
            pass
        time.sleep(2 + i * 3)
    else:
        return None
    t = r.text
    out = []
    for href, ti in re.findall(r'href="([^"]+)"[^>]*data-heatmap-target="\.tit"><span[^>]*>(.*?)</span>', t):
        ti = html.unescape(re.sub(r"<[^>]+>", "", ti)).strip()
        j = t.find(href)
        press = re.findall(r'data-heatmap-target="\.prof"[^>]*>(?:<[^>]+>)*([^<]{2,30})<', t[max(0, j - 4000):j])
        out.append({"t": ti, "u": html.unescape(href), "o": press[-1] if press else ""})
    save(f, out)
    return out


def gnews(name, d, prev_d, fetch=True):
    """구글 뉴스 RSS(after/before 날짜 연산자). 네이버 웹검색은 40건 남짓에서 403으로 막혀서 이게 주 소스다(2026-10-07)."""
    q = clean_name(name)
    f = RAW / "gnews_cache" / f"{d}_{re.sub(r'[^0-9A-Za-z가-힣]', '_', q)}.json"
    c = load(f)
    if c is not None or not fetch:
        return c
    a = datetime.strptime(prev_d, "%Y%m%d").strftime("%Y-%m-%d")
    b = (datetime.strptime(d, "%Y%m%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    u = ("https://news.google.com/rss/search?q=" + requests.utils.quote(f'"{q}" after:{a} before:{b}') +
         "&hl=ko&gl=KR&ceid=KR:ko")
    for i in range(4):
        try:
            r = requests.get(u, headers=H, timeout=15)
            if r.status_code == 200 and "<rss" in r.text[:500]:   # 200으로 온 안내 페이지를 «기사 0건»으로 굳히지 않는다(코덱스 A2 G-36)
                break
        except Exception:
            pass
        time.sleep(5 * (i + 1))
    else:
        return None
    out = []
    for it in re.findall(r"<item>(.*?)</item>", r.text, re.S):
        t = html.unescape(re.search(r"<title>(.*?)</title>", it, re.S).group(1))
        src = re.search(r"<source[^>]*>(.*?)</source>", it, re.S)
        src = html.unescape(src.group(1)) if src else ""
        if src and t.endswith(" - " + src):
            t = t[: -len(src) - 3]
        pd = re.search(r"<pubDate>(.*?)</pubDate>", it).group(1)
        dt = (datetime.strptime(pd[5:25], "%d %b %Y %H:%M:%S") + timedelta(hours=9)).strftime("%Y%m%d%H%M")
        link = re.search(r"<link>(.*?)</link>", it, re.S).group(1).strip()
        if q in t:                           # 종목명 없는 기사는 이유로 안 쓰므로 저장 안 함
            out.append({"t": t.strip(), "u": link, "o": src if not src.startswith("http") else "", "dt": dt})
    save(f, out)
    return out


def why_score(t, d, it, prefer=None):
    return (3 if "특징주" in t else 0) + min(3, len(WHY.findall(t))) + (1 if UPW.search(t) else 0) \
        - (4 if ROBOT.search(t) else 0) - (5 if JUNK.search(t) else 0) \
        + (2 if (d is None or it.get("dt", d)[:8] == d) else 0) + (4 if prefer and prefer in t else 0)


def best_search(items, name, d=None, prefer=None, min_score=None, theme=None):
    q = clean_name(name)
    best, bs = None, -99
    th = [w for w in re.split(r"[·\s]+", theme or "") if len(w) >= 2]
    for it in items or []:
        t = it["t"]
        if not name_ok(q, t):                 # 2026-12-04: 글자 포함 → 그 회사 이름으로 나올 때만
            continue
        # 2026-12-04: 오른 이야기가 아닌 기사(신제품 공개·공공미술 설치…)는 이유로 안 씀. prefer(종목 제목에서 뽑은
        # 키워드)는 관련성 근거로 안 쓴다 — 제 기사에서 뽑은 단어라 아무 기사나 통과시킨다(12/3 현대건설 «공공미술»)
        if min_score is not None and not (UPW.search(t) or RELEVANT.search(t) or any(w in t for w in th)):
            continue
        s = why_score(t, d, it, prefer)
        if s > bs:
            best, bs = it, s
    if best is not None and min_score is not None and bs < min_score:
        return None
    return best


def pick_news(items, name, d, prev_d):
    lo, hi = prev_d + "1530", d + "1800"
    best, bs = None, -9
    q = clean_name(name)
    for it in items:
        if not (lo <= it["dt"] <= hi) or q not in it["t"]:
            continue                                   # 종목명이 없는 기사는 이유로 쓰지 않는다
        t = it["t"]
        s = (3 if "특징주" in t else 0) + (1 if UPW.search(t) else 0)
        if s > bs or (s == bs and best and it["dt"] < best["dt"] and it["dt"][:8] == d):
            best, bs = it, s
    if best is None:
        return None
    return {**best, "own": name in best["t"]}


def news_all():
    days = sorted(p.stem for p in (RAW / "days").glob("*.json"))
    need = defaultdict(list)
    for i, d in enumerate(days):
        day = load(RAW / "days" / f"{d}.json")
        for s in day["stocks"]:
            if passes(s):
                need[s["code"]].append(d)
    names = load(RAW / "names.json", {})
    for d in days:
        for x in load(RAW / "days" / f"{d}.json")["stocks"]:
            names[x["code"]] = x["name"]
    save(RAW / "names.json", names)
    print("news stocks", len(need))

    def job(code):
        oldest = min(need[code])
        try:
            news_items(code, (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=3)).strftime("%Y%m%d"),
                       max(need[code]))
        except Exception as e:
            print("news fail", code, e)
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(job, list(need)))

    pairs = []
    for i, d in enumerate(days):
        prev_d = days[i - 1] if i else d
        for s in load(RAW / "days" / f"{d}.json")["stocks"]:
            if passes(s) and gnews(s["name"], d, prev_d, fetch=False) is None:
                pairs.append((s["name"], d, prev_d))
    print("gnews pairs", len(pairs), flush=True)

    def sjob(p):
        r = gnews(*p)
        time.sleep(1.0)
        return r is not None
    with ThreadPoolExecutor(2) as ex:
        ok = sum(ex.map(sjob, pairs))
    print("gnews ok", ok, "/", len(pairs), flush=True)


# ── 분류·빌드 ─────────────────────────────────────────
def classify(stocks, sg, ng=None, fix=None, pin=None):
    """fix {code: 테마} = 사람이 정한 그날 테마(맨 먼저) · pin {code: 테마} = 업종 사전(네이버 단계에서 그 테마 하나만 후보)"""
    fix, pin = fix or {}, pin or {}
    rem = [s for s in stocks if passes(s)]
    themes = []
    byfix = defaultdict(list)                 # ⓪ 사람 수정(overrides.json day)
    for s in rem:
        if s["code"] in fix:
            byfix[fix[s["code"]]].append(s)
    for k in sorted(byfix):
        ss = byfix[k]
        themes.append({"name": k, "stocks": sorted(ss, key=lambda x: -x["chg"]),
                       "score": round(sum(weight(x) for x in ss), 2), "fix": True})
    rem = [s for s in rem if s["code"] not in fix]
    while ng:                                 # ① 그날 뉴스 키워드를 함께 가진 종목부터 묶는다
        cand = [(k, [s for s in rem if s["code"] in cs]) for k, cs in ng.items()]
        cand = [(k, ss) for k, ss in cand if len(ss) >= THEME_MIN]
        if not cand:
            break
        k, ss = max(cand, key=lambda kv: (round(sum(weight(x) for x in kv[1]), 6), len(kv[1])))
        themes.append({"name": k, "stocks": sorted(ss, key=lambda x: -x["chg"]),
                       "score": round(sum(weight(x) for x in ss), 2), "news": True})
        ids = {x["code"] for x in ss}
        rem = [s for s in rem if s["code"] not in ids]
    while rem:                                # ② 나머지는 네이버 키워드 테마로
        cnt = defaultdict(list)
        for s in rem:                         # 업종 사전에 있는 종목은 그 테마만 후보 (12/3 대한전선 → «원전» 오분류 사건)
            for g in ((pin[s["code"]],) if s["code"] in pin else sg.get(s["code"], ())):
                cnt[g].append(s)
        # 2026-12-24 코덱스 A2 G-20: 대금 큰 종목 하나뿐인 테마가 1위면 반복이 끝나 나머지까지 «기타»가 됐다(1월부터 241일 중 38일) → 먼저 거른다
        cnt = {g: ss for g, ss in cnt.items() if len(ss) >= THEME_MIN}
        if not cnt:
            break
        # 거래대금 가점 합 → 종목 수 → 더 구체적인(작은) 테마 순 → 이름(완전 동률일 때 실행마다 같은 답을 내도록.
        # 2026-10-14: sg 값이 set이라 동률이면 PYTHONHASHSEED에 따라 배정이 바뀌어 지난 날 화면·통계가 실행마다 흔들렸다)
        g, ss = max(cnt.items(), key=lambda kv: (round(sum(weight(x) for x in kv[1]), 6), len(kv[1]),
                                                  -TSIZE.get(kv[0], 999), kv[0]))
        themes.append({"name": g, "stocks": sorted(ss, key=lambda x: -x["chg"]),
                       "score": round(sum(weight(x) for x in ss), 2)})
        ids = {x["code"] for x in ss}
        rem = [s for s in rem if s["code"] not in ids]
    # ③ 뉴스 테마 종목이 그날 훨씬 큰 네이버 테마의 구성 종목이면 그쪽으로 (2026-12-08 donsan 벤치마킹, 텔레그램 14313)
    #    12/07 «비트코인»(아이씨티케이·엑스게이트 5,428억) → 정보보안(21,704억), 12/08 «사이버»(휴네시온·LG에너지솔루션) → 정보보안·2차전지.
    #    3배 문턱이라 10/07 페스트처럼 네이버에 없는 재료(같은 날 비슷한 크기 테마뿐)는 그대로 남는다
    tval = lambda t: sum(x["val"] for x in t["stocks"])
    hosts = [t for t in themes if not t.get("news") and not t.get("fix")]
    groups_of = lambda s: (pin[s["code"]],) if s["code"] in pin else sg.get(s["code"], ())
    for t in [t for t in themes if t.get("news")]:
        # 종목 전부가 그날 있는 같은 네이버 테마에 속하면 크기와 상관없이 그 테마로 (10/06 «해킹» 5종목 = 보안주 → 정보보안)
        common = set.intersection(*(set(groups_of(s)) for s in t["stocks"]))
        hs = [h for h in hosts if h["name"] in common]
        if hs:
            max(hs, key=lambda h: (tval(h), h["name"]))["stocks"].extend(t["stocks"])
            t["stocks"] = []
            continue
        v, keep = tval(t), []
        for s in t["stocks"]:
            hs = [h for h in hosts if h["name"] in groups_of(s) and tval(h) >= NEWS_MERGE_X * v]
            if hs:
                max(hs, key=lambda h: (tval(h), h["name"]))["stocks"].append(s)
            else:
                keep.append(s)
        t["stocks"] = keep
        if 0 < len(keep) < THEME_MIN:         # 혼자 남으면 뉴스 테마를 풀고 속한 테마(없으면 기타)로
            for s in keep:
                hs = [h for h in hosts if h["name"] in groups_of(s)]
                if hs:
                    max(hs, key=lambda h: (tval(h), h["name"]))["stocks"].append(s)
                else:
                    rem.append(s)
            t["stocks"] = []
    themes = [t for t in themes if t["stocks"]]
    for t in themes:
        t["stocks"].sort(key=lambda x: -x["chg"])
        t["score"] = round(sum(weight(x) for x in t["stocks"]), 2)
    # 주도 자격: 뉴스 테마(2종목↑이 같은 키워드 = 그날 실제 재료) 또는 3종목↑ 또는 점수 4↑
    # 순서: 뉴스 테마는 그날 가장 큰 테마 돈의 NEWS_MONEY(1/3) 이상일 때만 맨 앞 (2종목 뉴스 테마가 돈 4~5배 큰 테마를 앞서던 것, 226일 중 25일)
    top_val = max((tval(t) for t in themes), default=0)
    for t in themes:
        t["elig"] = bool(t.get("news")) or len(t["stocks"]) >= LEAD_MIN or t.get("score", 0) >= LEAD_SCORE
        t["front"] = bool(t.get("news")) and tval(t) >= NEWS_MONEY * top_val
    themes.sort(key=lambda t: (t["elig"], t["front"], t["score"]), reverse=True)
    if rem:
        themes.append({"name": "기타(개별)", "stocks": sorted(rem, key=lambda x: -x["chg"]), "etc": True})
    lead = 0
    for t in themes:
        t["lead"] = (not t.get("etc")) and lead < LEAD_MAX and t.get("elig", False)
        lead += t["lead"]
    return themes


def build():
    sg, unknown = stock_groups()
    if unknown:
        print("⚠ 매핑 안 된 네이버 테마:", sorted(unknown))
    days = sorted(p.stem for p in (RAW / "days").glob("*.json"))
    stock_names = {clean_name(n) for v in load(RAW / "naver_themes.json", {}).values() for _, n in v["stocks"]}
    stock_names |= {clean_name(n) for n in load(RAW / "names.json", {}).values()}
    ALL_NAMES.clear()
    ALL_NAMES.update(stock_names | set(ALIAS))
    _SUP.clear()
    OV.clear()
    OV.update(load_ov())
    spk_all = SP.load()
    ncache = load(RAW / "theme_name_review.json", {})
    nfresh = []
    hist_lead, hist_seen = [], []
    stat_rows = []
    months = defaultdict(list)
    search = defaultdict(set)
    rcache, fresh = load(RAW / "news_review.json", {}), []
    for i, d in enumerate(days):
        day = load(RAW / "days" / f"{d}.json")
        prev_d = days[i - 1] if i else d
        stock_kw, tls = {}, {}
        for s in day["stocks"]:
            if not passes(s):
                continue
            tl = [x["t"] for x in (gnews(s["name"], d, prev_d, fetch=False) or [])
                  if prev_d + "1530" <= x["dt"] <= d + "1800"]
            tl += [x["t"] for x in (search_news(s["name"], d, fetch=False) or [])]
            qn = clean_name(s["name"])
            tl = [x for x in tl if name_ok(qn, x)]   # 2026-12-04: 다른 회사 기사(우리기술투자 등)로 키워드를 뽑지 않게
            tls[s["code"]] = tl
            stock_kw[s["code"]] = NK.top_keywords(tl, clean_name(s["name"]), stock_names)
        # 네이버에 이미 같은 이름(또는 그걸 포함한 이름)의 테마가 있으면 그쪽 구성이 더 정확하다
        # → 뉴스 테마는 네이버에 없는 사건성 키워드(페스트·데이터센터·중동…)에만 쓴다 (8/13 삼성전기 MLCC 유지)
        names = {s["code"]: clean_name(s["name"]) for s in day["stocks"]}
        ng = {k: set(cs) for k, cs in NK.news_groups(stock_kw, names=names).items()
              if not any(k.rstrip("주株") in name or name in k for name in TSIZE)}
        if i == len(days) - 1:                # 발행 전 점검 기록: 같은 계열 짝이라 뺀 뉴스 테마(깃허브 액션 로그에 남는다)
            for k, cs in NK.news_groups(stock_kw).items():
                if k not in ng and not any(k.rstrip("주株") in name or name in k for name in TSIZE):
                    print(f"뉴스 테마 제외(같은 계열) {d} {k}: {'·'.join(names[c] for c in cs)}")
        ng = NR.review(d, ng, tls, names, rcache, fresh)   # 규칙을 통과한 후보를 Haiku가 한 번 더 본다. 떨어지면 네이버 테마 단계로
        by_name = {s["name"]: s["code"] for s in day["stocks"]}
        fix = {by_name[n]: t for n, t in (OV.get("day") or {}).get(d, {}).items() if n in by_name}
        pin = {by_name[n]: t for n, t in (OV.get("pin") or {}).items() if n in by_name}
        themes = classify(day["stocks"], sg, ng, fix=fix, pin=pin)
        # 주도 테마 이름을 그날 기사로 한 번 더 본다(Haiku, 후보 = 종목들의 네이버 테마 이름). 실패하면 그대로
        themes = NR.name_review(d, themes, sg, tls, ncache, nfresh)
        for t in themes:                      # 사람이 고친 이름이 마지막
            t["name"] = (OV.get("rename") or {}).get(d, {}).get(t["name"], t["name"])
        spk = spk_all.get(d, [])
        big = {r[0]: r for r in spk}
        nx = load(RAW / "nxt" / f"{d}.json", {})
        hist_lead.append({t["name"] for t in themes if t["lead"]})
        hist_seen.append({t["name"] for t in themes if not t.get("etc")})
        win_l, win_s = hist_lead[-WINDOW:], hist_seen[-WINDOW:]
        srcs = []
        out_t = []
        for t in themes:
            rows = []
            for s in t["stocks"]:
                cand = (search_news(s["name"], d, fetch=False) or []) +                     [x for x in (gnews(s["name"], d, prev_d, fetch=False) or [])
                     if prev_d + "1530" <= x["dt"] <= d + "1800"]
                kws_ = stock_kw.get(s["code"]) or []
                pref = t["name"] if t.get("news") else (kws_[0][0] if kws_ else None)
                nw = best_search(cand, s["name"], d, prefer=pref, min_score=WHY_MIN, theme=t["name"])
                if nw is None:                # 보조: 네이버 종목 뉴스(같은 시간 창, 같은 거르기)
                    nc = load(RAW / "news_cache" / f"{s['code']}.json", {"items": []})
                    nw = best_search([x for x in nc["items"] if prev_d + "1530" <= x["dt"] <= d + "1800"],
                                     s["name"], d, prefer=pref, min_score=WHY_MIN, theme=t["name"])
                if nw and f"{d}|{s['name']}" in OV.get("nowhy", []):
                    nw = None                 # 사람이 뺀 이유 기사
                r = {"c": s["code"], "n": s["name"], "chg": s["chg"], "val": s["val"]}
                kws = sorted(sg.get(s["code"], set()) - {t["name"]}, key=lambda k: (TSIZE.get(k, 999), k))[:3]
                if kws:
                    r["kw"] = kws
                if s["code"] in nx:
                    r["nx"] = nx[s["code"]]["tot"]
                    r["nxe"] = nx[s["code"]]["ext"]
                if s["code"] in big:          # ⚡ 장중 고가 +15% & 거래대금 1,000억↑ (사용자 13970)
                    r["big"] = big[s["code"]][2]
                if nw:
                    r["why"], r["u"], r["o"] = nw["t"], nw["u"], nw["o"]
                    srcs.append({"t": nw["t"], "u": nw["u"], "o": nw["o"], "chg": s["chg"]})
                else:
                    r["co"] = 1
                rows.append(r)
                search[s["name"]].add(d)
            nm = t["name"]
            search[nm].add(d)
            life = None
            if not t.get("etc"):
                k = 0
                while k < len(hist_lead) and nm in hist_lead[-1 - k]:
                    k += 1
                if t["lead"] and k >= 2:
                    life = f"{k}일째"
                elif not any(nm in x for x in hist_seen[-1 - NEW_LOOKBACK:-1]) and i >= NEW_LOOKBACK:
                    life = "NEW"
            br = (day.get("breadth") or {}).get(nm)
            if t["lead"] and rows and not t.get("news"):
                hi = bool(br and br[1] >= BREADTH_MIN_N and br[0] / br[1] >= BREADTH_HI)
                top = max(rows, key=lambda r: r["val"])
                top["tag"] = "king" if hi else "solo"
                for r in rows:
                    r["_g2"] = ("king" if hi else "solo") if r is top else ("fol_hi" if hi else "fol_lo")
            if t.get("news"):
                br = None
            out_t.append({"name": nm, "lead": t["lead"], "etc": bool(t.get("etc")), "stocks": rows, "life": life, "br": br,
                          "news": bool(t.get("news")),
                          "val": round(sum(r["val"] for r in rows), 1),
                          "lead3m": sum(nm in x for x in win_l), "seen3m": sum(nm in x for x in win_s)})
        n = sum(len(t["stocks"]) for t in themes)
        leads = [t for t in out_t if t["lead"]]
        top = max((r for t in out_t for r in t["stocks"]), key=lambda r: r["chg"], default=None)
        if leads:
            summ = "·".join(f"{t['name']}({len(t['stocks'])})" for t in leads) + " 주도."
        elif out_t:
            summ = "뚜렷한 주도 테마 없이 개별 종목 장세."
        else:
            summ = "기준을 넘긴 급등 종목이 없었다."
        if top:
            summ += f" 최고 상승 {top['n']} {top['chg']:+.1f}%."
        srcs = sorted({s["u"]: s for s in srcs}.values(), key=lambda s: -s["chg"])[:8]
        cool = []
        for back in range(1, COOL_DAYS + 1):
            if i - back < 0:
                break
            for nm in sorted(hist_lead[-1 - back]):
                if nm not in hist_lead[-1] and nm not in cool:
                    cool.append(nm)
        cool = cool[:3]
        for t in out_t:
            if t["lead"]:
                k = int(t["life"][:-2]) if t["life"] and t["life"].endswith("일째") else 1
                grp = "lead1" if k == 1 else "lead2"
            else:
                grp = "other"
            for r in t["stocks"]:
                stat_rows.append((d, grp, r["c"]))
                if "_g2" in r:
                    stat_rows.append((d, r.pop("_g2"), r["c"]))
                if "big" in r:
                    stat_rows.append((d, "big", r["c"]))
        inlist = {r["c"] for t in out_t for r in t["stocks"]}
        spk_out = [{"c": c, "n": n, "hi": h, "chg": ch, "val": v, "in": c in inlist} for c, n, h, ch, v in spk]
        temp = {"lim": sum(x["chg"] >= LIMIT_UP for x in day["stocks"]),
                "p15": sum(x["chg"] >= 15 for x in day["stocks"]), "up": len(day["stocks"])}
        months[d[:6]].append({"d": d, "kospi": day["kospi"], "kosdaq": day["kosdaq"], "n": n, "temp": temp,
                              "src": day.get("src"), "summary": summ, "themes": out_t, "win": len(win_l),
                              "news": [{"t": s["t"], "u": s["u"], "o": s["o"]} for s in srcs], "cool": cool,
                              "spk": spk_out})
    # 온도 단계 0~4 = 전체 기록에서 "4%↑ 종목 수"의 5분위 (국면이 바뀌어도 상대 비교가 되게)
    ups = sorted(x["temp"]["up"] for arr in months.values() for x in arr)
    for arr in months.values():
        for x in arr:
            x["temp"]["lv"] = min(4, sum(u < x["temp"]["up"] for u in ups) * 5 // max(1, len(ups)))
    for m, arr in months.items():
        save(SITE / "data" / f"{m[:4]}-{m[4:]}.json", {"month": m, "days": arr})
    save(SITE / "data" / "index.json", {
        "months": sorted(f"{m[:4]}-{m[4:]}" for m in months), "updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "rule": {"chg": THRESH_CHG, "val": THRESH_VALUE, "lead_min": LEAD_MIN, "lead_score": LEAD_SCORE,
                 "unit": VALUE_UNIT, "window": WINDOW},
        "backfill_until": max((d for d in days if (load(RAW / "days" / f"{d}.json") or {}).get("src") == "backfill"),
                              default=""),
        "search": {k: sorted(v) for k, v in search.items()}})
    print("build", len(days), "days", len(months), "months")
    if nfresh:
        save(RAW / "theme_name_review.json", ncache)
        for f in nfresh:
            print("테마 이름 검토", f)
    if fresh:
        save(RAW / "news_review.json", rcache)
        for f in fresh:
            print("뉴스 테마 검토", f)
        last = [f for f in fresh if f[0] == days[-1]]
        msg = [f"{f[0][4:6]}/{f[0][6:]} «{f[1]}»({'·'.join(f[2])}) 뺌: {f[4]}" for f in last if f[1] != "FAIL" and not f[3]]
        msg += [f"{f[0][4:6]}/{f[0][6:]} 검토 실패, 규칙 결과로 발행: {'·'.join(f[2])}" for f in last if f[1] == "FAIL"]
        if msg:                               # 오늘 것만 알린다(지난 날 일괄 검토는 로그로만)
            notify_admin("🔎 <b>테마 달력</b> 뉴스 테마 검토\n" + "\n".join(html.escape(m) for m in msg))
    stats(stat_rows, days)
    perf(months, days)
    try:                                       # 📒 테마록 (2026-12-07 텔레그램 14172·14174): 방금 쓴 월 파일로 data/themelog.json
        import themelog
        tj = themelog.build_themelog()
        print("테마록", tj and len(tj["themes"]), "테마", tj and tj["events"], "건")
    except Exception as e:  # noqa: BLE001
        print("테마록 실패", type(e).__name__, e)


# ── 가격 캐시·성과 통계 (2026-10-07 시제품 → 본편) ─────────────────────
def base_codes():
    """기준선 표본 {code: mk}. 처음 한 번만 뽑아 raw/base_codes.json에 고정한다(매번 바뀌면 숫자가 흔들린다)."""
    f = RAW / "base_codes.json"
    got = load(f, {})
    if got:
        return got
    import random
    pool = []
    for mk in ("KOSPI", "KOSDAQ"):
        for pg in range(1, 30):
            st = (jget(f"{API}/stocks/marketValue/{mk}?page={pg}&pageSize=100") or {}).get("stocks", [])
            for x in st:
                code, name = x["itemCode"], x["stockName"]
                if x.get("stockEndType") != "stock" or code[-1] != "0" or "스팩" in name:
                    continue
                pool.append((num(x.get("marketValue")), code, mk))
            if len(st) < 100:
                break
    pool = sorted(pool, reverse=True)[:BASE_TOP]
    pick = random.Random(7).sample(pool, min(BASE_N, len(pool)))
    got = {c: mk for _, c, mk in pick}
    save(f, got)
    print("base_codes", len(got), "from", len(pool))
    return got


def px_update(days):
    """급등했던 종목 + 지수의 일봉(시가·종가)을 raw/px.json에 모은다. 최근 30거래일 급등주만 새로 받는다."""
    f = RAW / "px.json"
    px = load(f, {})
    if not px and (RAW / "prices.json").exists():          # 최초 1회: 소급용 대량 파일에서 급등주만 추림
        P = load(RAW / "prices.json")["prices"]
        codes = {x["code"] for d in days for x in load(RAW / "days" / f"{d}.json")["stocks"] if passes(x)}
        px = {c: {r[0]: [r[1], r[4]] for r in P[c]} for c in codes | {"KOSPI", "KOSDAQ"} if c in P}
    recent = days[-30:]
    codes = {x["code"] for d in recent for x in load(RAW / "days" / f"{d}.json")["stocks"] if passes(x)}
    codes |= {"KOSPI", "KOSDAQ"}
    base = set(base_codes())
    codes |= base
    start = (datetime.strptime(recent[0], "%Y%m%d") - timedelta(days=7)).strftime("%Y%m%d")
    full = (datetime.strptime(days[0], "%Y%m%d") - timedelta(days=7)).strftime("%Y%m%d")
    end = datetime.now(KST).strftime("%Y%m%d")
    new = {c for c in base if c not in px}                 # 기준선 표본은 처음 받을 때 전 기간

    try:
        tv = tv_today()
    except Exception:
        tv = {}
    today = datetime.now(KST).strftime("%Y%m%d")

    def job(c):
        st = full if c in new else start
        if c in ("KOSPI", "KOSDAQ"):            # 지수엔 애프터마켓이 없다 → 일봉 그대로
            u = (f"https://api.finance.naver.com/siseJson.naver?symbol={c}&requestType=1"
                 f"&startTime={st}&endTime={end}&timeframe=day")
            try:
                t = requests.get(u, headers=H, timeout=15).text
            except Exception:
                return c, []
            return c, [(d, float(o), float(cl)) for d, o, cl in
                       re.findall(r'\["(\d{8})",\s*([\d.]+),\s*[\d.]+,\s*[\d.]+,\s*([\d.]+)', t)]
        # 종목은 KRX 정규장 종가로 (2026-10-14: 네이버 일봉 종가엔 넥스트레이드 애프터마켓이 섞인다 → krx_close.py)
        _, rows = KC.rows_of(c, st)
        out = []
        for d, (o, cl, _, ok) in KC.krx_px(rows, st).items():
            if not ok and d == today and c in tv:
                cl = tv[c][0]
            out.append((d, o, cl))
        return c, out
    with ThreadPoolExecutor(6) as ex:
        for c, rows in ex.map(job, sorted(codes)):
            for d, o, cl in rows:
                px.setdefault(c, {})[d] = [float(o), float(cl)]
    save(f, px)
    return px


def fwd_fn(px):
    """fwd(c, d, h) = d 다음 날 시가에 사서 h거래일 뒤 종가까지 수익률(%). 거래일 달력 = 코스피 일봉"""
    cal = sorted(px.get("KOSPI", {}))
    pos = {d: j for j, d in enumerate(cal)}

    def fwd(c, d, h):
        if d not in pos:
            return None
        j = pos[d]
        if j + h >= len(cal):
            return None
        d1, dh = cal[j + 1], cal[j + h]
        a, b = px.get(c, {}).get(d1), px.get(c, {}).get(dh)
        return (b[1] / a[0] - 1) * 100 if a and b and a[0] > 0 else None
    return fwd


def stats(rows, days):
    px = load(RAW / "px.json", {})
    if not px:
        print("px.json 없음 — 통계 건너뜀")
        return
    mk = {x["code"]: x.get("mk", "KOSDAQ") for d in days for x in load(RAW / "days" / f"{d}.json")["stocks"]}
    base = load(RAW / "base_codes.json", {})
    mk.update(base)
    rows = list(rows) + [(d, "base", c) for d in days for c in base]
    fwd = fwd_fn(px)
    agg = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for d, grp, c in rows:
        ix = "KOSPI" if mk.get(c) == "KOSPI" else "KOSDAQ"
        for h in STAT_H:
            r, m = fwd(c, d, h), fwd(ix, d, h)
            if r is not None and m is not None:
                agg[grp][h][d].append(r - m)
    out = {}
    for grp, hs in agg.items():
        out[grp] = {}
        for h, byd in hs.items():
            per = [sum(v) / len(v) for v in byd.values()]
            allv = sorted(x for v in byd.values() for x in v)
            n = len(allv)
            med = (allv[n // 2] + allv[(n - 1) // 2]) / 2
            out[grp][str(h)] = {"mean": round(sum(per) / len(per), 2), "win": round(sum(x > 0 for x in per) / len(per) * 100),
                                "med": round(med, 2), "pwin": round(sum(x > 0 for x in allv) / n * 100),
                                "days": len(per), "n": n}
    save(SITE / "data" / "stats.json", {"groups": out, "from": days[0], "to": days[-1],
                                        "updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M")})
    print("stats", {g: {h: v["mean"] for h, v in hs.items()} for g, hs in out.items()})


PERF_H = (5, 20)


def perf(months, days):
    """종목 검색용 «그 뒤 성적» → data/perf.json {종목명: {c: 코드, r: [[날짜, 그날 등락, 표시, 5일, 20일], ...]}}
    달력에 오른 날마다 다음 날 시가 → 5·20거래일 뒤 종가, 같은 시장 지수 대비(%p). 아직 안 지난 칸은 null.
    표시: king(👑) · solo(⚠) · lead(주도 테마) · ""(그 밖). 2026-10-14 사용자 «1번 고고»(사기 전 브레이크를 한 화면에서)"""
    px = load(RAW / "px.json", {})
    if not px:
        return
    mk = {x["code"]: x.get("mk", "KOSDAQ") for d in days for x in load(RAW / "days" / f"{d}.json")["stocks"]}
    fwd = fwd_fn(px)
    out = {}
    for arr in months.values():
        for x in arr:
            for t in x["themes"]:
                for s in t["stocks"]:
                    ix = "KOSPI" if mk.get(s["c"]) == "KOSPI" else "KOSDAQ"
                    row = [x["d"], s["chg"], s.get("tag") or ("lead" if t["lead"] else "")]
                    for h in PERF_H:
                        r, m = fwd(s["c"], x["d"], h), fwd(ix, x["d"], h)
                        row.append(None if r is None or m is None else round(r - m, 1))
                    out.setdefault(s["n"], {"c": s["c"], "r": []})["r"].append(row)
    save(SITE / "data" / "perf.json", out)
    print("perf", len(out), "종목", sum(len(v["r"]) for v in out.values()), "건")


# ── 공모주 일정 (2026-10-07 사용자: "공모주 청약일정 내 캘린더에 저장해줘. 우선 멜콘/엘리스그룹만") ──
IPO_WATCH = ["멜콘", "엘리스그룹"]      # 빈 리스트로 두면 38커뮤니케이션 목록 전체를 싣는다
# ⚠ 2026-10-07 사용자 정정: 공모주는 폰 캘린더(ics)로, 사이트는 테마 달력만. daily에서 호출하지 않는다(수동 `ipo` 명령만 남김)


def ipo():
    """38커뮤니케이션 청약일정 표 → 상세 페이지에서 청약·환불·상장일을 읽어 site/data/ipo.json"""
    def page(u):
        r = requests.get(u, headers=H, timeout=20)
        return r.content.decode("euc-kr", "ignore")
    t = page("https://www.38.co.kr/html/fund/index.htm?o=k")
    rows = re.findall(r'href="/html/fund/\?o=v&(?:amp;)?no=(\d+)[^"]*"[^>]*>(.*?)</a>', t, re.S)
    old = {e["no"]: e for e in load(SITE / "data" / "ipo.json", {"items": []})["items"]}
    items, done = [], set()
    for no, nm in rows:
        nm = html.unescape(re.sub(r"<[^>]+>", "", nm)).strip()
        if no in done or re.match(r"\d{2}/\d{2} ", nm):      # 옆 메뉴의 "10/07 종목" 링크는 건너뜀
            continue
        done.add(no)
        if IPO_WATCH and not any(w in nm for w in IPO_WATCH):
            continue
        dt = page(f"https://www.38.co.kr/html/fund/?o=v&no={no}")
        tx = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", dt)))

        def grab(label, pat=r"(\d{4}\.\d{2}\.\d{2})(?: ?~ ?(\d{4}\.\d{2}\.\d{2}|\d{2}\.\d{2}|\d{2}))?"):
            m = re.search(re.escape(label) + r"\s*:?\s*" + pat, tx)
            return m.groups() if m else None
        sub, ref, lst = grab("공모청약일"), grab("환불일"), grab("상장일")
        price = re.search(r"확정공모가\s*:?\s*([\d,]+)\s*원", tx)
        band = re.search(r"희망공모가액\s*:?\s*([\d,]+\s*~\s*[\d,]+)", tx)
        broker = re.search(r"주간사\s*:?\s*([^\s][^주]{1,40}?)\s+(?:주식수|인수회사)", tx)
        comp = re.search(r"청약경쟁률\s*:?\s*([\d.,]+\s*:\s*1)", tx)

        def ymd(a, b=None):
            if not a:
                return None
            s = a.replace(".", "")
            if not b:
                return [s, s]
            e = b.replace(".", "")
            e = s[:8 - len(e)] + e                   # "08" / "10.08" / 전체 날짜 모두 처리
            return [s, e]
        ev = {"no": no, "name": re.sub(r"\(구\..*?\)", "", nm).strip(),
              "sub": ymd(*sub) if sub else None, "refund": ymd(ref[0]) if ref else None,
              "list": ymd(lst[0]) if lst else None,
              "price": price.group(1) if price else "", "band": band.group(1).replace(" ", "") if band else "",
              "broker": broker.group(1).strip() if broker else "", "comp": comp.group(1).replace(" ", "") if comp else "",
              "url": f"https://www.38.co.kr/html/fund/?o=v&no={no}"}
        if not ev["sub"] and no in old:              # 파싱 실패 시 이전 값 유지
            ev = old[no]
        items.append(ev)
        time.sleep(0.3)
    for no, e in old.items():                        # 목록에서 빠진 지난 공모주도 기록으로 남김
        if no not in {x["no"] for x in items}:
            items.append(e)
    save(SITE / "data" / "ipo.json", {"items": items, "updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M")})
    print("ipo", [(e["name"], e["sub"], e["refund"], e["list"], e["price"]) for e in items])


def publish(msg=None):
    msg = msg or "update " + datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    run = lambda *a: subprocess.run(["git", "-C", str(SITE), *a], capture_output=True, text=True, timeout=180)  # noqa: E731
    if not IN_ACTIONS:                       # PC에선 다른 태스크와 저장소를 같이 쓴다 → 잠금·충돌 복구가 있는 공용 도구로
        sys.path.insert(0, r"C:\kiwoom")
        import gitpub
        return gitpub.publish(SITE, ".", msg)
    # 단계마다 확인한다. 예전엔 commit이 실패해도 옛 커밋 push가 0이라 성공으로 끝났다(코덱스 A2 G-23)
    for i in range(3):
        if i:
            time.sleep(5 * i)
        p = run("add", "-A")
        if p.returncode == 0 and run("diff", "--cached", "--quiet").returncode:      # 0 = 바뀐 것 없음
            p = run("commit", "-m", msg)
        if p.returncode == 0:
            p = run("pull", "--rebase", "--autostash", "origin", "main")
            if p.returncode:
                run("rebase", "--abort")
        if p.returncode == 0:
            p = run("push", "origin", "HEAD:main")
        print("push", p.returncode, p.stderr[-300:])
        if p.returncode == 0:
            return True
    return False


def notify_admin(text):
    try:
        TELEGRAM_TOKEN, ADMIN_ID = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("ADMIN_ID")
        if not TELEGRAM_TOKEN:
            sys.path.insert(0, r"C:\kiwoom")
            from kiwoom_config import TELEGRAM_TOKEN, ADMIN_ID
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                      data={"chat_id": ADMIN_ID, "text": text, "parse_mode": "HTML"}, timeout=10)
    except Exception:
        pass


def notify_fail(what):
    what = f"{what} ({'깃허브 액션' if IN_ACTIONS else 'PC'})"
    notify_admin(f"⚠️ <b>테마 달력</b> {what} 실패")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "backfill":
        backfill()
    elif cmd == "collect":
        collect()
    elif cmd == "nxt":
        nxt(sys.argv[2] if len(sys.argv) > 2 else None)
    elif cmd == "news":
        news_all()
    elif cmd == "build":
        build()
    elif cmd == "breadth_backfill":         # prices.json(PC 전용)으로 지난 날 확산도를 day 파일에 채움
        P = load(RAW / "prices.json")["prices"]
        for f in sorted((RAW / "days").glob("*.json")):
            day = load(f)
            if day.get("breadth"):
                continue
            d, chg = day["date"], {}
            for c, rows in P.items():
                for k in range(1, len(rows)):
                    if rows[k][0] == d and rows[k - 1][4] > 0:
                        chg[c] = (rows[k][4] / rows[k - 1][4] - 1) * 100
                        break
            day["breadth"] = breadth_from_changes(chg)
            save(f, day)
            print(d, len(chg), len(day["breadth"]))
    elif cmd == "px":
        px_update(sorted(p.stem for p in (RAW / "days").glob("*.json")))
    elif cmd == "krx_repair":               # PC 전용: krx_close.py 다음에 실행 → news → build → publish
        krx_repair(sys.argv[2] if len(sys.argv) > 2 else "20260901")
    elif cmd == "px_krx":                    # PC 전용: px.json 종가를 KRX 정규장 종가로 덮음(start 이후)
        st = sys.argv[2] if len(sys.argv) > 2 else "20260901"
        P, px = load(RAW / "krx_px.json"), load(RAW / "px.json")
        n = 0
        for c, rows in px.items():
            for d, r in (P.get(c) or {}).items():
                if d >= st and r[3] and d in rows:
                    rows[d] = [r[0], r[1]]
                    n += 1
        save(RAW / "px.json", px)
        print("px_krx", n)
    elif cmd == "publish":
        publish()
    elif cmd == "ipo":
        ipo()
    elif cmd == "probe":                     # 깃허브 액션에서 외부 접속 시험(쓰기 없음)
        print("index", index_today())
        j = jget(f"{API}/stocks/up/KOSDAQ?page=1&pageSize=5") or {}
        print("up", [(x["stockName"], x["fluctuationsRatio"]) for x in j.get("stocks", [])])
        j = jget(f"{API}/stock/005930/basic") or {}
        print("nxt", (j.get("overMarketPriceInfo") or {}).get("overPrice"))
        t0 = datetime.now(KST)
        r = gnews("삼성전자", t0.strftime("%Y%m%d"), (t0 - timedelta(days=1)).strftime("%Y%m%d"), fetch=True)
        print("gnews", len(r or []), (r or [{}])[0].get("t"))
        print("stocknews", bool(jget(f"{API}/news/stock/005930?pageSize=5&page=1")))
        print("themes", len((jget(f"{API}/stocks/theme?page=1&pageSize=100") or {}).get("groups", [])))
        t = requests.get("https://api.finance.naver.com/siseJson.naver?symbol=005930&requestType=1&startTime=20261001"
                         "&endTime=20261006&timeframe=day", headers=H, timeout=15).text
        print("siseJson", t.count('["2026'))
        tv = tv_today()
        print("tradingview", len(tv), tv.get("005930"))
        _, rows = KC.rows_of("005930", (t0 - timedelta(days=10)).strftime("%Y%m%d"))
        print("krx_close", list(KC.krx_closes(rows).items())[-2:])
        t = "피에스케이홀딩스 '하늘을 향해 불쑥 솟아오른 2027년' 증권사 발표에 강세"   # 10/16 실제 오탐 = 반려가 정답
        print("review", NR.ask([{"id": "c1", "kw": "향해", "stocks": [{"n": "피에스케이", "titles": [t]},
                                                                     {"n": "피에스케이홀딩스", "titles": [t]}]}]))
    elif cmd == "daily":
        today = datetime.now(KST).strftime("%Y%m%d")
        if not IN_ACTIONS:                   # PC = 예비 실행. 깃허브 액션이 이미 했으면 건너뜀
            sys.path.insert(0, r"C:\kiwoom")
            import gitpub
            if not gitpub.pull(SITE):        # 옛 자료 위에 만들어 올리면 액션이 올린 것을 덮는다 → 여기서 끝
                notify_fail("깃허브 pull")
                sys.exit(1)
            done = (RAW / "nxt" / f"{today}.json").exists() if "--nxt" in sys.argv else \
                (load(RAW / "days" / f"{today}.json") or {}).get("src") == "naver_live" and \
                any(x.get("d") == today for x in (load(SITE / "data" / f"{today[:4]}-{today[4:6]}.json") or {}).get("days", []))
            if done:
                print("이미 갱신됨(깃허브 액션) — PC 예비 실행 건너뜀")
                sys.exit(0)
        try:
            if "--nxt" in sys.argv:
                nxt()
            else:
                refresh_themes()
                if collect() is None:
                    sys.exit(0)
                news_all()
                try:
                    px_update(sorted(p.stem for p in (RAW / "days").glob("*.json")))
                except Exception as e:
                    print("px_update fail", e)
            build()
            if not publish():
                notify_fail("깃허브 push")
                sys.exit(1)
        except Exception as e:
            print("daily error", e)
            notify_fail(f"{'넥장' if '--nxt' in sys.argv else '본장'} 갱신 ({e})")
            raise
