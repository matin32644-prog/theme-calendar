# -*- coding: utf-8 -*-
"""재료 이름표 — 장중 큰돈 한 건마다 «그날 실제로 오른 재료»를 짧은 이름으로 붙인다 (2026-12-09 텔레그램 14427·14429)
사용자: «흥아해운→해운, SK증권→증권은 섹터를 나눠둔 것일 뿐 그때 주도했던 테마가 아니라 의미가 퇴색된다» → «실제 재료가 제일 중요해»
달력 테마 이름은 네이버 테마(같이 오른 묶음)라서 업종 이름이 남을 때가 있다. 테마 카드(cards.html)는 이 재료를 정답으로 쓴다.

입력  = 그 종목 그날 기사 제목 + 그날 같은 테마로 묶인 다른 종목 기사 제목(같이 오른 이유의 근거)
캐시  = raw/material.json {"yyyymmdd|code": "재료"}. 같은 건은 다시 묻지 않는다. 기사가 하나도 없는 건은 묻지 않는다(빈칸)
        모델이 «재료 안 보임»이라 답한 건은 ""로 남겨 다시 묻지 않는다. 호출이 실패한 묶음은 캐시에 안 남겨 다음 실행 때 다시 묻는다
일관성 = 같은 이야기에 같은 이름을 쓰게, 최근 45일에 쓴 이름 목록을 함께 보낸다(날짜순으로 묶어 묻는다)
비용  = Haiku 5.5, 30건 묶음 1회 약 4천 토큰. 1년치(약 1,100건) 처음 채우기 약 40회, 이후 하루 1회
따로 돌리기: py -X utf8 pipeline/material.py  (빈 건만 묻는다. --dry 는 묻지 않고 개수만)
★2026-12-09 사용자 14489 «최대한 API 크레딧을 아끼고 agy 한도를 이용하자» → HAIKU_ON = False: Haiku를 더는 부르지 않는다.
  새 건의 재료는 PC의 material_check.py(제미나이, agy)가 붙인다(Haiku 빈칸 → 검수의 fix로 채움, 평일 17:10·21:40).
  캐시에 있는 Haiku 이름(1,318건)은 그대로 쓰고 검수 결과가 덮는다. 되살리기: HAIKU_ON = True
"""
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

RAW = Path(__file__).resolve().parent / "raw"
CACHE = RAW / "material.json"
MODEL = "claude-haiku-5-5"
BATCH = 30
VOCAB_DAYS = 45
HAIKU_ON = False          # 12/09 14489: API 크레딧 아끼기, 새 재료는 제미나이 검수기가 붙임

SYSTEM = """너는 한국 주식 '장중 큰돈' 기록의 재료 기록원이다. 장중 고가 +15% 이상, 거래대금 1,500억 이상 들어온 종목 한 건마다
그날 실제로 오른 이유(재료)를 투자자가 외우기 좋은 짧은 이름으로 붙인다.

건마다 날짜, 종목, 등락률, 달력 테마 이름, 그 종목 그날 기사 제목, 같은 테마로 같이 오른 다른 종목 기사 제목이 주어진다.

이름 규칙
- 4~14자 명사구. 사건·정책·뉴스의 이름이다. 예) 호르무즈 해협 봉쇄, 코스피 사상 최고, 스페이스X 상장 기대, 체코 원전 수주,
  젠슨 황 방한, 美 전력망 투자, 자사주 소각·병합, 휴머노이드 양산, 비만약 임상 결과, 우크라 종전 협상
- 업종·테마 이름만 쓰지 않는다. «해운», «증권», «방산», «반도체»는 답이 아니다. 왜 그 업종이 올랐는지를 쓴다
  예) 해운주 강세 + 호르무즈 봉쇄 기사 → 호르무즈 해협 봉쇄 · 증권주 랠리 + 코스피 사상 최고 기사 → 코스피 사상 최고
- 주가 움직임 자체는 재료가 아니다. «전선주 강세», «반도체 장비 급등», «투자경고 지정 급등», «VI 발동»은 답이 아니다(이유가 안 보이면 "")
- 그 종목만의 개별 소식(수주·인수·실적·자사주 등)이 분명하면 그것을 쓴다. 예) MSC 지분 인수, 1조 수주
- 같은 이야기면 [최근 쓴 이름]에 있는 이름을 글자 그대로 다시 쓴다. 비슷한 새 이름을 만들지 않는다
- 종목 기사가 재료와 무관하거나(지점 이전·대표 경영 선포·시상·인사) 원인 없이 «급등·강세»만 말하면 같은 테마 기사로 판단한다
- 기사 어디에도 이유가 보이지 않으면 빈 문자열 "". 짐작으로 지어내지 않는다
- 종목명·회사명은 이름에 넣지 않는다(정답이 그대로 보이면 외우는 의미가 없다). 단 젠슨 황·트럼프 같은 인물, 스페이스X·엔비디아 같은 상대 회사는 된다"""

SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "m": {"type": "string"}},
                "required": ["id", "m"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}


COMMOD = {"유가", "국제유가", "알루미늄", "구리", "니켈", "리튬", "금값", "은값", "우라늄", "철광석"}   # 원자재 값이 오른 건 바깥 사건(재료)
MOVE_ONLY = re.compile(r"투자경고|투자주의|투자위험|VI 발동|거래정지|단기과열")


def sane(m, themes):
    """주가 움직임만 말하는 이름은 버린다(2026-12-09 1차 채우기 1,049건 중 약 20건: «투자경고 지정 급등», «전선주 강세»,
    «반도체 장비 강세»). 테마 이름 + 강세·급등이면 이유가 없는 것. «국제유가 급등»·«美 CPU주 급등»처럼 바깥 사건은 남긴다"""
    if not m or MOVE_ONLY.search(m):
        return ""
    k = re.sub(r"\s*(테마|관련주|주)?\s*(강세|급등|상승세?|랠리)$", "", m)
    if k != m and k not in COMMOD and (k in themes or k.rstrip("주") in themes or not k):
        return ""
    return m


def load_cache():
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_cache(c):
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(c.items())), ensure_ascii=False, indent=0), encoding="utf-8")
    tmp.replace(CACHE)


def clean(t, n=80):
    return " ".join((t or "").split())[:n]


def _ask(items, vocab):
    """items: [{"id","d","n","chg","t","own","ctx":[(이름, 제목)]}] → {id: 재료} 또는 None(실패)"""
    try:
        from news_review import api_key
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from news_review import api_key
    key = api_key()
    if not key:
        print("재료 이름표 건너뜀: API 키 없음")
        return None
    try:
        import anthropic
    except ImportError:
        print("재료 이름표 건너뜀: anthropic 패키지 없음")
        return None
    lines = ["[최근 쓴 이름] " + (" · ".join(vocab) if vocab else "(없음)"), ""]
    for x in items:
        lines.append(f"[{x['id']}] {x['d'][4:6]}/{x['d'][6:]} {x['n']} ({x['chg']:+.1f}%, 달력 테마 {x['t']})")
        lines.append("  종목 기사: " + (x["own"] or "(없음)"))
        if x["ctx"]:
            lines.append("  같은 테마: " + " / ".join(f"{n}: {t}" for n, t in x["ctx"]))
    try:
        client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=90)
        r = client.messages.create(
            model=MODEL, max_tokens=16000, system=SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": "\n".join(lines)}],
        )
    except Exception as e:  # noqa: BLE001
        print("재료 이름표 실패:", type(e).__name__, str(e)[:200])
        return None
    if r.stop_reason != "end_turn":
        print("재료 이름표 실패: stop_reason", r.stop_reason)
        return None
    try:
        text = next(b.text for b in r.content if b.type == "text")
        res = {x["id"]: clean(x["m"], 24) for x in json.loads(text)["results"]}
    except Exception as e:  # noqa: BLE001
        print("재료 이름표 실패: 응답 해석", type(e).__name__)
        return None
    u = r.usage
    print(f"재료 이름표 {len(items)}건 · 입력 {u.input_tokens} 출력 {u.output_tokens} 토큰")
    return res


def _vocab(cache, before, n=90):
    """before(yyyymmdd) 전 VOCAB_DAYS일에 쓴 이름, 많이 쓴 순"""
    lo = (datetime.strptime(before, "%Y%m%d") - timedelta(days=VOCAB_DAYS)).strftime("%Y%m%d")
    cnt = {}
    for k, v in cache.items():
        if v and lo <= k[:8] <= before:
            cnt[v] = cnt.get(v, 0) + 1
    return [v for v, _ in sorted(cnt.items(), key=lambda kv: -kv[1])][:n]


def fill(ev, ctx, fetch=True, limit=None):
    """ev: themelog 건 목록(d,c,n,chg,t,why) · ctx: {(yyyymmdd, 테마): [(종목명, 제목), ...]}
    빈 건을 묻고 캐시에 더한 뒤 {"d|c": 재료} 를 돌려준다. fetch=False면 캐시만"""
    cache = load_cache()
    todo = []
    for e in sorted(ev, key=lambda e: (e["d"], -e["val"])):
        k = f"{e['d']}|{e['c']}"
        if k in cache:
            continue
        own = clean(e.get("why"))
        others = [(n, clean(t, 70)) for n, t in ctx.get((e["d"], e["t"]), []) if n != e["n"] and t][:4]
        if not own and not others:
            continue
        todo.append({"k": k, "d": e["d"], "n": e["n"], "chg": e["chg"], "t": e["t"], "own": own, "ctx": others})
    if limit:
        todo = todo[:limit]
    if todo and fetch and not HAIKU_ON:
        print(f"재료 이름표 빈 건 {len(todo)} (Haiku 끔 → 제미나이 검수기가 채움)")
    elif todo and fetch:
        asked = 0
        for i in range(0, len(todo), BATCH):
            part = todo[i:i + BATCH]
            items = [dict(x, id=f"e{j + 1}") for j, x in enumerate(part)]
            res = _ask(items, _vocab(cache, part[0]["d"]))
            if res is None:
                break
            for x in items:
                if x["id"] in res:
                    m = res[x["id"]]
                    if x["n"] in m:            # 종목명이 들어가면 정답이 보인다 → 버림
                        m = ""
                    cache[x["k"]] = m
                    asked += 1
            save_cache(cache)
        print(f"재료 이름표 새로 {asked}건 · 남은 빈 건 {len(todo) - asked}")
    elif todo:
        print(f"재료 이름표 빈 건 {len(todo)} (묻지 않음)")
    themes = {e["t"] for e in ev if e.get("t")}
    out = dict(cache)
    # 자동 검수(2026-12-09 텔레그램 14462, C:/kiwoom/theme_cal/material_check.py, 제미나이가 더 넓은 기사로 다시 판정)
    # 검수한 Haiku 이름(h)이 지금 이름과 같을 때만: fix → 고친 이름, none → 빈칸. Haiku가 빈칸이던 건도 fix면 채움
    try:
        chk = json.loads((RAW / "material_check.json").read_text(encoding="utf-8"))
    except Exception:
        chk = {}
    for k, x in chk.items():
        if x.get("h", "") != cache.get(k, ""):
            continue
        if x.get("v") == "fix" and x.get("m"):
            out[k] = x["m"]
        elif x.get("v") == "none":
            out[k] = ""
    return {k: sane(v, themes) for k, v in out.items()}


def context_from_days(days_iter):
    """월 파일 day 목록 → {(yyyymmdd, 테마): [(종목명, 기사 제목)]}"""
    ctx = {}
    for d in days_iter:
        for t in d.get("themes", []):
            ctx[(d["d"], t["name"])] = [(s["n"], s.get("why") or "") for s in t.get("stocks", [])]
    return ctx


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import themelog
    lim = None
    for a in sys.argv[1:]:
        if re.fullmatch(r"\d+", a):
            lim = int(a)
    themelog.build_themelog(write="--dry" not in sys.argv, fetch="--dry" not in sys.argv, limit=lim)
