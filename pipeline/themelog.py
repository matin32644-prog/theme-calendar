# -*- coding: utf-8 -*-
"""테마록 = 장중 큰돈(고가 +15% & 거래대금 1,000억(12/21까진 1,500억)) 기록을 테마별로 묶은 장부 (2026-12-07 텔레그램 14172 «장중큰돈 종목들 리스트 1년치로
테마록을 만들어보자» → 14174 «1번(테마별 묶음). 최근에 떴던 종목이 테마군에 속해있다면 가산점»)

입력 = 이미 만든 달력 월 파일(site/data/YYYY-MM.json)의 day.spk(장중 큰돈)와 day.themes(그날 테마 이름) + raw/naver_themes.json
출력 = site/data/themelog.json  (build() 끝에서 매일 다시 만든다. 따로 돌리기: py -X utf8 pipeline/themelog.py)
ev 한 건 = [날짜, 코드, 이름, 고가%, 종가%, 거래대금억, in, src, 기사 제목, 재료] — 재료는 pipeline/material.py(2026-12-09, 빈칸 가능)

테마 이름 정하기(한 건마다)
  1. 그날 달력에서 그 종목이 든 테마(종가까지 급등 기준을 지킨 «in»이고 «기타(개별)»이 아닐 때) = 달력에 보이는 이름 그대로
  2. 비면(종가가 밀려 급등 목록 밖 «out», 또는 기타(개별)): 같은 종목이 다른 날 1로 받은 테마 중 가장 많은 것
  3. 그래도 비면: 그 종목의 네이버 테마들을 1의 기록으로 달력 이름에 짝지어(네이버 테마 ↔ 달력 이름 함께 나온 횟수 최다),
     후보 중 1년 기록이 가장 많은 테마
  4. 다 없으면 «개별 종목»
  2·3으로 정한 건은 src에 표시(페이지에서 «테마 추정»)
점수(최근 가산점) = 기록 1건마다 0.5 ** (지난 거래일 / HALF). 오늘 1점, 20거래일 전 0.5점, 40거래일 전 0.25점.
  최근에 뜬 종목이 든 테마가 위로 오고, 오래 전에만 몰렸던 테마는 횟수가 많아도 내려간다. 페이지에서 «횟수순»으로도 볼 수 있다
"""
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent
RAW = SITE / "pipeline" / "raw"
HALF = 20
ETC_NAME = "개별 종목"
KST = timezone(timedelta(hours=9))


def _load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def build_themelog(write=True, fetch=True, limit=None):
    months = sorted(p for p in (SITE / "data").glob("20??-??.json"))
    days, ev, ctx = [], [], {}
    for p in months:
        m = _load(p, {}) or {}
        for d in m.get("days", []):
            days.append(d["d"])
            tmap = {}
            for t in d.get("themes", []):
                ctx[(d["d"], t["name"])] = [(s["n"], s.get("why") or "") for s in t.get("stocks", [])]
                for s in t.get("stocks", []):
                    tmap.setdefault(s["c"], (t["name"], bool(t.get("etc")), s.get("why") or ""))
            for x in d.get("spk") or []:
                tn, etc, why = tmap.get(x["c"], (None, False, ""))
                ok = bool(x.get("in")) and tn and not etc
                ev.append({"d": d["d"], "c": x["c"], "n": x["n"], "hi": x["hi"], "chg": x["chg"], "val": x["val"],
                           "in": bool(x.get("in")), "t": tn if ok else None, "why": why if x.get("in") else "", "src": ""})
    if not ev:
        return None
    days = sorted(set(days))
    pos = {d: i for i, d in enumerate(days)}
    last = len(days) - 1

    own = defaultdict(Counter)                 # 종목 → 달력 테마 횟수(1번 규칙분)
    tcount = Counter()
    for e in ev:
        if e["t"]:
            own[e["c"]][e["t"]] += 1
            tcount[e["t"]] += 1
    nv = defaultdict(list)                     # 종목 → 네이버 테마 이름들
    for v in (_load(RAW / "naver_themes.json", {}) or {}).values():
        for code, _ in v.get("stocks", []):
            nv[code].append(v["name"])
    co = defaultdict(Counter)                  # 네이버 테마 → 달력 이름 함께 나온 횟수
    for e in ev:
        if e["t"]:
            for nn in nv.get(e["c"], []):
                co[nn][e["t"]] += 1
    nmap = {nn: c.most_common(1)[0][0] for nn, c in co.items() if c and c.most_common(1)[0][1] >= 2}
    for e in ev:
        if e["t"]:
            continue
        if own[e["c"]]:
            e["t"], e["src"] = own[e["c"]].most_common(1)[0][0], "same"
            continue
        cand = {nmap[nn] for nn in nv.get(e["c"], []) if nn in nmap}
        if cand:
            e["t"], e["src"] = max(cand, key=lambda t: (tcount[t], t)), "naver"
        else:
            e["t"], e["src"] = ETC_NAME, ""

    try:                                       # 재료 이름표 (2026-12-09 텔레그램 14427·14429, pipeline/material.py)
        import material
        mat = material.fill(ev, ctx, fetch=fetch, limit=limit)
    except Exception as ex:  # noqa: BLE001
        print("재료 이름표 실패", type(ex).__name__, ex)
        mat = {}
    for e in ev:
        e["m"] = mat.get(f"{e['d']}|{e['c']}", "")

    stock_theme = {}                           # 오늘 장중 값(live_big.json)을 붙일 때 쓰는 종목 → 테마
    by_stock = defaultdict(Counter)
    for e in ev:
        by_stock[e["c"]][e["t"]] += 1
    for c, cn in by_stock.items():
        stock_theme[c] = cn.most_common(1)[0][0]
    for c, cn in own.items():
        if cn:
            stock_theme[c] = cn.most_common(1)[0][0]

    th = defaultdict(list)
    for e in ev:
        th[e["t"]].append(e)
    mlist = sorted({d[:6] for d in days})
    out = []
    for name, es in th.items():
        es.sort(key=lambda e: (e["d"], -e["val"]), reverse=True)
        score = sum(0.5 ** ((last - pos[e["d"]]) / HALF) for e in es)
        sc = Counter((e["n"], e["c"]) for e in es)
        mon = Counter(e["d"][:6] for e in es)
        out.append({
            "name": name, "score": round(score, 3), "n": len(es), "stocks_n": len(sc),
            "n5": sum(1 for e in es if last - pos[e["d"]] < 5), "n20": sum(1 for e in es if last - pos[e["d"]] < 20),
            "first": es[-1]["d"], "last": es[0]["d"], "days_n": len({e["d"] for e in es}),
            "top": [[n, c, k] for (n, c), k in sc.most_common(5)],
            "mon": [mon.get(m, 0) for m in mlist],
            "ev": [[e["d"], e["c"], e["n"], round(e["hi"], 2), round(e["chg"], 2), round(e["val"], 1), int(e["in"]),
                    e["src"], e["why"][:90], e["m"]] for e in es],
        })
    out.sort(key=lambda t: (t["name"] == ETC_NAME, -t["score"], -t["n"]))
    js = {"updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "half": HALF, "from": days[0], "to": days[-1],
          "days": len(days), "events": len(ev), "months": [m[:4] + "-" + m[4:] for m in mlist],
          "mat": sum(1 for e in ev if e["m"]),
          "filled": {"same": sum(e["src"] == "same" for e in ev), "naver": sum(e["src"] == "naver" for e in ev),
                     "etc": sum(e["t"] == ETC_NAME for e in ev)},
          "themes": out, "stock_theme": stock_theme}
    if write:
        (SITE / "data" / "themelog.json").write_text(json.dumps(js, ensure_ascii=False, separators=(",", ":")),
                                                      encoding="utf-8")
    return js


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    j = build_themelog()
    print("테마록", j["from"], "~", j["to"], j["days"], "거래일", j["events"], "건 · 테마", len(j["themes"]), "· 채움", j["filled"])
    for t in j["themes"][:15]:
        print("%6.2f %4d건 %3d종목 최근20일 %2d · 마지막 %s · %s · %s" % (
            t["score"], t["n"], t["stocks_n"], t["n20"], t["last"], t["name"], ", ".join("%s %d" % (x[0], x[2]) for x in t["top"][:3])))
