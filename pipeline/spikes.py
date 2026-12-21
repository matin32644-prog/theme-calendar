# -*- coding: utf-8 -*-
"""장중 큰돈 종목 (2026-12-04 사용자 13970 «장중고가 15% 이상 & 거래대금 1500억 이상도 적용»)
기준 = 돈산 국장노트의 «장중 종목압축»: 그날 고가 등락률 +15%↑ & 거래대금 1,500억↑.
★2026-12-21(사용자 15300 «2번»): 거래대금 문턱 1,000억으로 낮춤. 2026-01-02~12-21 지난 날도 1,000억으로 다시 만듦(돈산 기준과 달라짐)
종가가 밀려 급등 목록(+7%·200억)에서 빠진 종목도 여기엔 남는다.

출력 raw/spikes.json {yyyymmdd: [[code, name, 고가 %, 종가 %, 거래대금 억]]}
★2026-12-11(사용자 14619): 거래대금의 진짜 값 = KRX 정규장 대금(영웅문 조건식 «장중큰돈»과 같은 기준).
  트레이딩뷰 스캐너 Value.Traded·아래 소급은 종가×거래량이라 KRX 대금과 4~11% 어긋났다(12/07 한컴위드 2,665 vs 2,406억)
  → PC `C:\\kiwoom\\theme_cal\\spikes_kw.py`가 평일 15:45 키움 10분봉(원주가) 대금으로 그날 줄을 확정하고
    raw/spikes_src.json[날짜] = "kiwoom-10m"을 남긴다. day()는 그런 날을 덮지 않는다(스캐너 값은 PC가 못 한 날의 예비)
  → 2026-01-02~12-10 지난 날은 같은 방식으로 다시 만들었다(theme_cal/spk_fix/rebuild_2026.py)
- 매일: themecal.collect()가 트레이딩뷰 스캐너 고가로 그날 줄을 채운다(day(), 키움 확정 날이면 그대로 둠)
  + 넓은 후보(거래량×고가 = 실제 대금의 상한 1,000억↑)를 raw/spikes_cand.json에 남긴다(PC가 늦게 확정할 때 씀)
- 소급(PC 전용, tvDatafeed 필요, 옛 방식 = 종가×거래량): py -X utf8 spikes.py backfill [시작일 yyyymmdd]
  1) 네이버 일봉(고가·전일 대비)으로 후보(고가 +13%↑ & 종가×거래량 650억↑)를 넓게 고른다
  2) 후보 종목만 트레이딩뷰 KRX 일봉으로 다시 잰다
     (네이버 고가·거래량엔 넥스트레이드 프리·애프터마켓이 섞일 수 있다. reference_naver_close_includes_nxt)
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

HI_MIN = 15.0          # 고가 등락률 % 이상
VAL_MIN = 1000.0       # 거래대금 억원 이상 (2026-12-21 사용자 15300 «2번»: 1,500 -> 1,000억)
PRE_HI, PRE_VAL = 13.0, 650.0   # 소급 1단계 후보(넓게)

BASE = Path(__file__).parent
RAW = BASE / "raw"
OUT = RAW / "spikes.json"
SRC = RAW / "spikes_src.json"     # {yyyymmdd: "kiwoom-10m"(PC 확정) | "tv"(스캐너 종가×거래량 예비)}
CAND = RAW / "spikes_cand.json"   # {yyyymmdd: [[code, name, 고가 %, 종가 %, 거래량×고가 억]]} 최근 30일
KW_SRC = "kiwoom-10m"
H = {"User-Agent": "Mozilla/5.0"}


def jload(p):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def jsave(p, obj):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    tmp.replace(p)


def load():
    try:
        return json.loads(OUT.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save(obj):
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    tmp.replace(OUT)


def passes(hi, val):
    return hi is not None and val is not None and hi >= HI_MIN and val >= VAL_MIN


def day(d, rows, wide=None):
    """rows: [(code, name, 고가 %, 종가 %, 거래대금 억)] → 기준을 넘는 것만 그날 줄로 저장.
    PC가 키움 10분봉으로 확정한 날(spikes_src = kiwoom-10m)은 덮지 않고 그 줄을 돌려준다.
    wide: 넓은 후보 [(code, name, 고가 %, 종가 %, 거래량×고가 억)] → spikes_cand.json(최근 30일)"""
    if wide is not None:
        cand = jload(CAND)
        cand[d] = [[c, n, round(h, 2), round(ch, 2), round(v, 1)] for c, n, h, ch, v in wide]
        for k in sorted(cand)[:-30]:
            del cand[k]
        jsave(CAND, cand)
    allr = load()
    src = jload(SRC)
    if src.get(d) == KW_SRC:
        print("⚡ 키움 10분봉 확정본 그대로 둠", d, len(allr.get(d, [])), "종목")
        return allr.get(d, [])
    keep = sorted(([c, n, round(h, 2), round(ch, 2), round(v, 1)] for c, n, h, ch, v in rows if passes(h, v)),
                  key=lambda r: -r[4])
    allr[d] = keep
    save(allr)
    src[d] = "tv"
    jsave(SRC, src)
    return keep


def num(s):
    try:
        return float(str(s).replace(",", ""))
    except Exception:
        return None


def naver_rows(code, start):
    out = []
    for pg in range(1, 8):
        j = None
        for i in range(3):
            try:
                j = requests.get(f"https://m.stock.naver.com/api/stock/{code}/price?pageSize=60&page={pg}",
                                 headers=H, timeout=15).json()
                break
            except Exception:
                time.sleep(1 + i)
        if not j:
            break
        for x in j:
            out.append((x["localTradedAt"][:10].replace("-", ""), num(x.get("closePrice")),
                        num(x.get("compareToPreviousClosePrice")), num(x.get("highPrice")),
                        num(x.get("accumulatedTradingVolume"))))
        if len(j) < 60 or out[-1][0] < start:
            break
    return code, out


def universe():
    body = {"columns": ["name", "type", "subtype"], "range": [0, 8000], "markets": ["korea"]}
    r = requests.post("https://scanner.tradingview.com/korea/scan", json=body, headers=H, timeout=30)
    return [str(x["d"][0]) for x in r.json()["data"] if x["d"][1] == "stock" and x["d"][2] == "common"
            and str(x["d"][0])[-1] == "0"]


def backfill(start="20260102"):
    codes = universe()
    names = json.loads((RAW / "names.json").read_text(encoding="utf-8"))
    print("종목", len(codes), flush=True)
    t0 = time.time()
    cand = {}
    with ThreadPoolExecutor(8) as ex:
        for code, rows in ex.map(lambda c: naver_rows(c, start), codes):
            for d, cl, cmp_, hi, vol in rows:
                if d < start or None in (cl, cmp_, hi, vol) or cl - cmp_ <= 0:
                    continue
                prev = cl - cmp_
                if (hi / prev - 1) * 100 >= PRE_HI and cl * vol / 1e8 >= PRE_VAL:
                    cand.setdefault(code, set()).add(d)
    print(f"1단계 후보 {len(cand)}종목 {sum(map(len, cand.values()))}건 {time.time() - t0:.0f}s", flush=True)

    import logging
    logging.disable(logging.CRITICAL)
    from tvDatafeed import TvDatafeed, Interval
    tv = TvDatafeed()
    got, fail = {}, []
    for k, code in enumerate(sorted(cand)):
        df = None
        for attempt in range(3):
            try:
                df = tv.get_hist(code, "KRX", Interval.in_daily, n_bars=260)
                if df is not None and len(df):
                    break
            except Exception:
                pass
            time.sleep(1.5)
        if df is None or not len(df):
            fail.append(code)
            continue
        df.index = df.index.normalize()
        prev = None
        for ts, row in df.iterrows():
            d = ts.strftime("%Y%m%d")
            if prev and d >= start and d in cand[code]:
                hi = (row["high"] / prev - 1) * 100
                ch = (row["close"] / prev - 1) * 100
                val = row["close"] * row["volume"] / 1e8
                got.setdefault(d, []).append((code, names.get(code) or code, hi, ch, val))
            prev = row["close"]
        if k % 50 == 0:
            print(f"  트레이딩뷰 {k}/{len(cand)} 실패 {len(fail)} {time.time() - t0:.0f}s", flush=True)
    allr = load()
    days = sorted({d for ds in cand.values() for d in ds})
    for d in days:
        rows = got.get(d, [])
        allr[d] = sorted(([c, n, round(h, 2), round(ch, 2), round(v, 1)] for c, n, h, ch, v in rows if passes(h, v)),
                         key=lambda r: -r[4])
    save(allr)
    print(f"끝: 기준 통과 {sum(len(v) for v in allr.values())}건 · {len(allr)}일 · 트레이딩뷰 실패 {fail} "
          f"{time.time() - t0:.0f}s", flush=True)
    if fail:
        print("실패 종목은 그날 줄에서 빠졌다(네이버 값으로 채우지 않음)")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "backfill":
        backfill(sys.argv[2] if len(sys.argv) > 2 else "20260102")
    else:
        print(__doc__)
