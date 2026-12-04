# -*- coding: utf-8 -*-
"""
뉴스 테마 AI 검토 — 2026-10-18 (사용자 텔레그램 10008 «2번»)
10/16 «향해» 사건 뒤 규칙(같은 계열 짝 제외·STOP)을 넣었지만 일반어 하나를 막으면 같은 날 다음 일반어가 올라왔다
(애프터마켓→첫날→KRX, 신고서→북미: 대동 "북미 매출 신기록"과 에코프로비엠 "북미 매출 급감"이 한 테마).
그래서 뉴스 테마 후보마다 키워드·종목·키워드가 든 기사 제목을 Haiku에 보내 «이 종목들이 같이 오른 공통 재료의 이름인가»만 묻는다.
- 판정은 raw/news_review.json에 캐시(날짜|키워드|종목코드). 같은 후보는 다시 묻지 않는다
- 키가 없거나 호출이 실패하면 후보를 그대로 둔다(규칙 결과로 발행). 실패한 후보는 캐시에 안 남겨 다음 실행 때 다시 묻는다
- 비용: 후보 있는 날 1회 약 1,500토큰. Haiku 5.5 $0.10/$0.50 per MTok 기준 월 1센트 미만
"""
import json
import os
import sys

MODEL = "claude-haiku-5-5"
SYSTEM = """너는 한국 주식 '테마주 달력'의 검수자다. 그날 7% 이상 오른 종목들의 기사 제목에서 단어 빈도로 뽑은 '뉴스 테마' 후보를 받는다.
후보마다 키워드, 그 키워드로 묶인 종목들, 종목별로 그 키워드가 들어간 기사 제목이 주어진다.

기준은 하나다. 사이트를 보는 투자자가 이 키워드를 그날의 테마 이름으로 보고 납득하는가.
ok=true(기본값): 사건·정책·제품·기술·업종·사업·지역 이슈·인물의 행보 이름이고 종목들 기사가 그 이름과 관련된 소식일 때.
  회사마다 소식 내용이 달라도 같은 업종·제품·사업이면 ok다.
  예) 페스트(흑사병 확산에 진단·백신주), 호르무즈(해협 봉쇄 우려), 변압기(변압기 수주·증설 소식 여럿), 데이터센터, K뷰티, 기술수출, KDDX, 젠슨(젠슨 황 방한)
  여러 관련주를 한꺼번에 다룬 기사를 종목들이 같이 받은 것은 정상이다. 그것만으로 반려하지 않는다
ok=false: 아래가 분명할 때만
1. 키워드가 재료 이름이 아닌 일반어다: 동사·부사(향해, 불쑥), 날짜·시간(첫날, 연휴), 시장·거래 용어(애프터마켓, KRX, 신고서),
   실적·범위 일반어(이익, 매출, 세계, 차원), 회사 이름 일부
2. 같은 단어가 종목마다 무관하거나 반대인 이야기다. 예) 북미: 한 종목은 북미 매출 신기록, 다른 종목은 북미 매출 급감
3. 한 회사의 개별 사건(합병·지분·실적·인사)을 계열사·지주사가 같이 받은 것이다
판단이 서지 않으면 ok=true. reason은 한국어 20자 이내."""

SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "ok": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "ok", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}


def api_key():
    k = os.environ.get("ANTHROPIC_API_KEY")
    if k:
        return k
    try:                                       # PC 예비 실행: 뉴스 브리핑과 같은 키
        sys.path.insert(0, r"C:\kiwoom")
        from kiwoom_config import ANTHROPIC_KEY
        return ANTHROPIC_KEY
    except Exception:
        return None


def ask(cands):
    """cands: [{"id", "kw", "stocks": [{"n", "titles": [...]}]}] → {id: {"ok", "reason"}} 또는 None(검토 못 함)"""
    key = api_key()
    if not key:
        print("뉴스 테마 검토 건너뜀: API 키 없음")
        return None
    try:
        import anthropic
    except ImportError:
        print("뉴스 테마 검토 건너뜀: anthropic 패키지 없음")
        return None
    lines = []
    for c in cands:
        lines.append(f"[{c['id']}] 키워드: {c['kw']}")
        for s in c["stocks"]:
            lines.append(f"  - {s['n']}: " + " / ".join(s["titles"]) if s["titles"] else f"  - {s['n']}: (키워드 든 제목 없음)")
    try:
        client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=60)
        r = client.messages.create(
            model=MODEL,
            max_tokens=2000,
            system=SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": "\n".join(lines)}],
        )
    except Exception as e:
        print("뉴스 테마 검토 실패:", type(e).__name__, str(e)[:200])
        return None
    if r.stop_reason != "end_turn":
        print("뉴스 테마 검토 실패: stop_reason", r.stop_reason)
        return None
    try:
        text = next(b.text for b in r.content if b.type == "text")
        res = {x["id"]: {"ok": bool(x["ok"]), "reason": x["reason"][:40]} for x in json.loads(text)["results"]}
    except Exception as e:
        print("뉴스 테마 검토 실패: 응답 해석", type(e).__name__)
        return None
    u = r.usage
    print(f"뉴스 테마 검토 {len(cands)}건 · 입력 {u.input_tokens} 출력 {u.output_tokens} 토큰")
    return res


NAME_SYSTEM = """너는 한국 주식 '주도주 달력'의 검수자다. 그날 7% 이상 오른 종목들을 네이버 증권 테마 소속으로 묶은 '주도 테마'를 받는다.
지금 이름은 묶음 종목들이 가장 많이 함께 속한 네이버 테마라서, 그날 실제로 오른 이유와 어긋날 때가 있다.
예) 대한전선·효성중공업·LS ELECTRIC이 미국 전력망 투자 기대에 올랐는데 셋 다 '원전' 테마에도 속해서 '원전'으로 묶임 → '전력설비'가 맞다.

테마마다 지금 이름, 후보 이름 목록, 종목별 등락률·거래대금·그날 기사 제목이 주어진다.
할 일: 기사 제목으로 보아 이 종목들이 그날 같이 오른 이유를 가장 잘 나타내는 이름을 후보 목록에서 하나 고른다.
- 지금 이름이 그날 이유와 맞으면 그대로 둔다. 이게 기본값이다.
- 바꾸는 건 종목 과반의 기사 제목이 분명히 다른 이유를 말할 때만. 한 종목 기사만 보고 바꾸지 않는다.
- 후보 목록에 없는 이름은 쓰지 않는다. 기사가 없거나 판단이 안 서면 그대로.
reason은 한국어 20자 이내."""

NAME_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "name": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["id", "name", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

TOP = ("특징주", "급등", "상한가", "강세", "상승")


def _ask_names(cands):
    key = api_key()
    if not key:
        print("테마 이름 검토 건너뜀: API 키 없음")
        return None
    try:
        import anthropic
    except ImportError:
        print("테마 이름 검토 건너뜀: anthropic 패키지 없음")
        return None
    lines = []
    for c in cands:
        lines.append(f"[{c['id']}] 지금 이름: {c['name']}")
        lines.append("  후보: " + ", ".join(c["opts"]))
        for s in c["stocks"]:
            lines.append(f"  - {s['n']} {s['chg']:+.1f}% 거래대금 {s['val']:,.0f}억: " +
                         (" / ".join(s["titles"]) if s["titles"] else "(그날 기사 없음)"))
    try:
        client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=60)
        r = client.messages.create(
            model=MODEL, max_tokens=1500, system=NAME_SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": NAME_SCHEMA}},
            messages=[{"role": "user", "content": "\n".join(lines)}],
        )
    except Exception as e:
        print("테마 이름 검토 실패:", type(e).__name__, str(e)[:200])
        return None
    if r.stop_reason != "end_turn":
        print("테마 이름 검토 실패: stop_reason", r.stop_reason)
        return None
    try:
        text = next(b.text for b in r.content if b.type == "text")
        res = {x["id"]: {"name": x["name"].strip(), "reason": x["reason"][:40]} for x in json.loads(text)["results"]}
    except Exception as e:
        print("테마 이름 검토 실패: 응답 해석", type(e).__name__)
        return None
    u = r.usage
    print(f"테마 이름 검토 {len(cands)}건 · 입력 {u.input_tokens} 출력 {u.output_tokens} 토큰")
    return res


def name_review(d, themes, sg, titles, cache, fresh):
    """2026-12-04 (donsan 벤치마킹, 사용자 13968 «1»): 주도 테마(뉴스 테마·사람 수정 제외)의 이름을 그날 기사로 다시 고른다.
    후보 = 묶음 종목들의 네이버 테마 이름(+ 지금 이름) → 이름이 늘 네이버 테마라 확산도·3개월 횟수가 그대로 이어진다.
    캐시 raw/theme_name_review.json «날짜|지금 이름|코드들» → {"name", "reason"}. 실패하면 그대로(캐시 안 남김)"""
    todo = []
    used = {t["name"] for t in themes}
    for t in themes:
        if not t.get("lead") or t.get("news") or t.get("fix") or t.get("etc"):
            continue
        codes = sorted(s["code"] for s in t["stocks"])
        cid = f"{d}|{t['name']}|{','.join(codes)}"
        opts = sorted({g for s in t["stocks"] for g in sg.get(s["code"], ())} | {t["name"]})
        todo.append((t, cid, opts))
    need = [(t, cid, opts) for t, cid, opts in todo if cid not in cache]
    if need:
        cands = []
        for j, (t, cid, opts) in enumerate(need):
            stocks = []
            for s in sorted(t["stocks"], key=lambda x: -x["val"])[:8]:
                ts = list(dict.fromkeys(" ".join(x.split()) for x in titles.get(s["code"], [])))
                ts.sort(key=lambda x: -sum(w in x for w in TOP))
                stocks.append({"n": s["name"], "chg": s["chg"], "val": s["val"], "titles": ts[:2]})
            cands.append({"id": f"t{j + 1}", "name": t["name"], "opts": opts, "stocks": stocks})
        res = _ask_names(cands)
        if res is None:
            fresh.append((d, "FAIL", [t["name"] for t, _, _ in need], None))
        else:
            for j, (t, cid, opts) in enumerate(need):
                v = res.get(f"t{j + 1}")
                if v is None:
                    continue
                if v["name"] not in opts:     # 후보 밖이면 그대로
                    v = {"name": t["name"], "reason": "후보 밖 답 → 그대로"}
                cache[cid] = v
                fresh.append((d, t["name"], v["name"], v["reason"]))
    for t, cid, opts in todo:
        v = cache.get(cid)
        n_in = sum(v["name"] in sg.get(s["code"], ()) for s in t["stocks"]) if v else 0
        # 새 이름은 묶음 종목 과반(최소 2)이 실제로 속한 네이버 테마일 때만 (10/01 시험: 비만치료제 5종목을
        # 삼천당제약 기사 하나 보고 «바이오시밀러»로 바꾸려 했다 → 1/5만 속함 → 막음)
        if v and v["name"] != t["name"] and n_in >= max(2, (len(t["stocks"]) + 1) // 2) and v["name"] not in used:
            used.discard(t["name"])
            used.add(v["name"])
            t["renamed_from"] = t["name"]
            t["name"] = v["name"]
    return themes


def review(d, ng, titles, names, cache, fresh):
    """d 날짜의 뉴스 테마 후보 ng {kw: codes}에서 검토로 떨어진 것을 뺀 dict를 돌려준다.
    titles {code: [제목]}, names {code: 이름}, cache = news_review.json 내용(제자리 갱신).
    fresh에는 이번 실행에서 새로 판정한 것 [(d, kw, 이름들, ok, reason)]과 실패 [(d, "FAIL", ...)]를 붙인다"""
    keep = dict(ng)
    need = []
    for k, cs in ng.items():
        cid = f"{d}|{k}|{','.join(sorted(cs))}"
        v = cache.get(cid)
        if v is None:
            need.append((cid, k, cs))
        elif not v["ok"]:
            keep.pop(k)
    if not need:
        return keep
    cands = []
    for j, (cid, k, cs) in enumerate(need):
        stocks = []
        for c in sorted(cs):
            ts = [t for t in dict.fromkeys(" ".join(x.split()) for x in titles.get(c, [])) if k in t]
            stocks.append({"n": names.get(c, c), "titles": ts[:4]})
        cands.append({"id": f"c{j + 1}", "kw": k, "stocks": stocks})
    res = ask(cands)
    if res is None:
        fresh.append((d, "FAIL", [k for _, k, _ in need], None, None))
        return keep
    for j, (cid, k, cs) in enumerate(need):
        v = res.get(f"c{j + 1}")
        if v is None:
            continue
        cache[cid] = v
        fresh.append((d, k, [names.get(c, c) for c in sorted(cs)], v["ok"], v["reason"]))
        if not v["ok"]:
            keep.pop(k)
    return keep
