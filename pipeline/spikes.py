# -*- coding: utf-8 -*-
"""장중 큰돈 종목 (2026-12-04 사용자 13970 «장중고가 15% 이상 & 거래대금 1500억 이상도 적용»)
기준 = 돈산 국장노트의 «장중 종목압축»: 그날 고가 등락률 +15%↑ & 거래대금 1,500억↑.
종가가 밀려 급등 목록(+7%·200억)에서 빠진 종목도 여기엔 남는다.

출력 raw/spikes.json {yyyymmdd: [[code, name, 고가 %, 종가 %, 거래대금 억]]}
- 매일: themecal.collect()가 트레이딩뷰 스캐너 고가로 그날 줄을 채운다(day())
- 소급(PC 전용, tvDatafeed 필요): py -X utf8 spikes.py backfill [시작일 yyyymmdd]
  1) 네이버 일봉(고가·전일 대비)으로 후보(고가 +13%↑ & 종가×거래량 1,000억↑)를 넓게 고른다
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
VAL_MIN = 1500.0       # 거래대금 억원 이상
PRE_HI, PRE_VAL = 13.0, 1000.0   # 소급 1단계 후보(넓게)

BASE = Path(__file__).parent
RAW = BASE / "raw"
OUT = RAW / "spikes.json"
H = {"User-Agent": "Mozilla/5.0"}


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


def day(d, rows):
    """rows: [(code, name, 고가 %, 종가 %, 거래대금 억)] → 기준을 넘는 것만 그날 줄로 저장"""
    allr = load()
    keep = sorted(([c, n, round(h, 2), round(ch, 2), round(v, 1)] for c, n, h, ch, v in rows if passes(h, v)),
                  key=lambda r: -r[4])
    allr[d] = keep
    save(allr)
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
