"""AI 뉴스 위험 점수 + 가상 장부: 매일 밤 GitHub Actions에서 돌린다.

    python scripts/ai_risk_paper.py --ledger ai_risk            # 오늘 점수 매기고 장부 갱신
    python scripts/ai_risk_paper.py --ledger ai_risk --no-score # 장부만 다시 계산

키움 계좌와는 완전히 따로인 가상 계좌다(주문을 내지 않는다).

1) 점수: 구글 Gemini(무료 등급, 구글 검색 사용)에게 오늘 아침(미국 장 시작 전)
   뉴스를 찾아보게 하고, 앞으로 한 달 안에 미국 증시가 크게(10% 이상) 빠질 위험을
   0~100점으로 매기게 한다. 결과는 scores.jsonl에 한 줄씩 쌓고, 이미 적힌 날은
   고치지 않는다(나중에 결과를 보고 점수를 바꾸는 일을 막기 위해).
2) 장부: 같은 날부터 $100,000로 두 가상 계좌를 비교한다.
   - 카나리아: 지금 모의투자 전략(EEM 카나리아 + 4분할) 그대로
   - 카나리아 + AI: 점수가 70~84면 레버리지 ETF(TQQQ, UPRO)의 절반, 85 이상이면 전부를
     IEF로 옮긴다. AI는 위험을 줄이기만 하고 늘리지는 않는다.
   점수는 그날 종가부터 적용한다(장 시작 전 점수지만, 그날 하루 수익률에는 쓰지 않아
   미래 정보가 섞이지 않게). 사흘 넘게 새 점수가 없으면 AI 조정은 꺼진다.
   비용은 편도 0.25%(키움 모의투자와 같은 조건).

파일: scores.jsonl, equity.jsonl(한 줄 = {"date", "canary", "ai"}), state.json(요약).
키: 환경변수 GEMINI_API_KEY (GitHub 저장소 Secrets에 저장).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ET = ZoneInfo("America/New_York")
MODEL = "gemini-2.5-flash"
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
BASE_EQUITY = 100_000.0
COST_BPS = 25.0
REDUCE = ("TQQQ", "UPRO")      # what the AI may take risk out of
HALF_AT, ALL_AT = 70, 85       # score thresholds (decided before any results)
MAX_SCORE_AGE_DAYS = 3

PROMPT = """You are a cautious risk officer for a small US ETF portfolio that sometimes holds 3x leveraged
Nasdaq-100 and S&P 500 ETFs (TQQQ, UPRO). Today is {today} (US Eastern time, before the market opens).

Use Google Search to check the latest news from the past 48 hours that matters for the whole US stock market:
Federal Reserve and interest rates, inflation and jobs data, credit markets and bank stress, liquidity,
geopolitical or military shocks, major policy or tariff changes, and earnings of the largest companies.

Then rate the risk that the S&P 500 falls 10% or more within the next month, on a 0-100 scale:
- 0-29: calm, no notable threats
- 30-59: normal background worries (this is most days)
- 60-69: elevated, a clear threat is developing but not yet hitting markets hard
- 70-84: serious, a fresh, concrete shock is under way (for example a bank failure, an emergency Fed move,
  a war escalation that is moving oil and bonds sharply)
- 85-100: crisis, conditions like September 2008 or March 2020
Use 70 or more only for concrete, fresh, market-wide developments, never for vague worries or a single
company's bad news. Do not use price momentum alone; the portfolio already has a trend rule.

Reply with only one JSON object, no other text:
{{"score": <integer 0-100>, "top_risks": ["<short English phrase>", ...up to 3],
  "summary_ko": "<2 short sentences in Korean explaining the score for a beginner>"}}"""


class ScoreError(RuntimeError):
    pass


def parse_reply(text: str) -> dict:
    """The JSON object in the model's reply, checked."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ScoreError(f"답에 JSON이 없어요: {text[:200]!r}")
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise ScoreError(f"JSON을 읽지 못했어요: {e}") from e
    score = obj.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 100:
        raise ScoreError(f"점수가 0~100 숫자가 아니에요: {score!r}")
    risks = [str(r)[:120] for r in (obj.get("top_risks") or [])][:3]
    return {"score": int(round(score)), "top_risks": risks,
            "summary_ko": str(obj.get("summary_ko") or "")[:400]}


def ask_gemini(today: str, key: str, model: str = MODEL, tries: int = 4) -> dict:
    """One scored reply from Gemini with Google Search grounding."""
    import requests

    body = {"contents": [{"role": "user", "parts": [{"text": PROMPT.format(today=today)}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.2}}
    last = None
    for i in range(tries):
        try:
            r = requests.post(API.format(model=model), json=body, timeout=180,
                              headers={"x-goog-api-key": key, "Content-Type": "application/json"})
            if r.status_code in (429, 500, 502, 503, 504):
                raise ScoreError(f"Gemini 응답 {r.status_code}: {r.text[:200]}")
            if r.status_code != 200:
                # Wrong key, model gone, etc.: retrying won't help.
                raise SystemExit(f"Gemini 응답 {r.status_code}: {r.text[:300]}")
            data = r.json()
            cand = (data.get("candidates") or [{}])[0]
            text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
            out = parse_reply(text)
            meta = cand.get("groundingMetadata") or {}
            out["sources"] = [{"title": c["web"].get("title", ""), "uri": c["web"].get("uri", "")}
                              for c in meta.get("groundingChunks", []) if c.get("web")][:8]
            out["searches"] = list(meta.get("webSearchQueries") or [])[:8]
            out["model"] = model
            return out
        except (ScoreError, requests.RequestException, ValueError) as e:
            last = e
            time.sleep(min(60, 10 * 2 ** i))
    raise ScoreError(f"{tries}번 시도했지만 점수를 받지 못했어요: {last}")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def score_series(scores: list[dict], index: pd.DatetimeIndex) -> pd.Series:
    """The score in force at each day's close: the latest one dated on or before
    that day, dropped once it is more than MAX_SCORE_AGE_DAYS calendar days old."""
    if not scores:
        return pd.Series(float("nan"), index=index)
    s = pd.Series({pd.Timestamp(r["date"]): float(r["score"]) for r in scores}).sort_index()
    dates = pd.Series(s.index, index=s.index)
    val = s.reindex(index.union(s.index)).ffill().reindex(index)
    when = dates.reindex(index.union(s.index)).ffill().reindex(index)
    age = (index.to_series() - when).dt.days
    return val.where(age <= MAX_SCORE_AGE_DAYS)


def apply_overlay(w: pd.DataFrame, score: pd.Series, safe: str = "IEF") -> pd.DataFrame:
    """Canary weights with part of the leveraged ETFs moved to `safe` on high scores."""
    cut = pd.Series(0.0, index=w.index)
    cut[score >= HALF_AT] = 0.5
    cut[score >= ALL_AT] = 1.0
    out = w.copy()
    if safe not in out:
        out[safe] = 0.0
    for t in REDUCE:
        if t in out:
            moved = out[t] * cut
            out[t] -= moved
            out[safe] += moved
    return out


def ledger(close: pd.DataFrame, w_canary: pd.DataFrame, scores: list[dict], base: str,
           upto: pd.Timestamp) -> list[dict]:
    """Equity of both accounts from the base day's close through `upto`.
    Weights set at day t's close earn day t+1's close-to-close return."""
    close = close.loc[:upto]
    w_canary = w_canary.reindex(close.index).fillna(0.0)
    w_ai = apply_overlay(w_canary, score_series(scores, close.index))
    rows, eq = [], {"canary": BASE_EQUITY, "ai": BASE_EQUITY}
    for name, w in (("canary", w_canary), ("ai", w_ai)):
        ret = close[w.columns].pct_change().fillna(0.0)
        held = w.shift(1).fillna(0.0)
        net = (held * ret).sum(axis=1)
        cost = w.diff().abs().sum(axis=1).shift(1).fillna(0.0) * COST_BPS / 10_000
        eq[name] = (1 + (net - cost)[close.index > pd.Timestamp(base)]).cumprod() * BASE_EQUITY
    rows.append({"date": base, "canary": BASE_EQUITY, "ai": BASE_EQUITY})
    for d in eq["canary"].index:
        rows.append({"date": d.strftime("%Y-%m-%d"), "canary": round(float(eq["canary"][d]), 2),
                     "ai": round(float(eq["ai"][d]), 2)})
    return rows


def main(argv: list[str] | None = None) -> int:
    from quant.data import load_prices
    from quant.trader.runner import DATA_TICKERS, TraderConfig, model_weights
    from scripts.run_trader import STRATEGIES
    from scripts.stockblend_paper import last_complete_session

    ap = argparse.ArgumentParser(description="AI 뉴스 위험 점수 가상 장부")
    ap.add_argument("--ledger", default="ai_risk", help="장부 폴더")
    ap.add_argument("--no-score", action="store_true", help="점수는 새로 받지 않고 장부만 계산")
    args = ap.parse_args(argv)
    folder = Path(args.ledger)
    folder.mkdir(parents=True, exist_ok=True)
    sc_path = folder / "scores.jsonl"

    now = datetime.now(timezone.utc)
    today = now.astimezone(ET).strftime("%Y-%m-%d")
    scores = read_jsonl(sc_path)
    if not args.no_score and not any(r["date"] == today for r in scores):
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not key:
            raise SystemExit("GEMINI_API_KEY가 없어요. GitHub 저장소 Settings > Secrets에 넣어 주세요.")
        got = ask_gemini(today, key)
        row = {"date": today, "made_at": now.isoformat(timespec="seconds"), **got}
        with sc_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        scores.append(row)
        print(f"{today} 위험 점수 {row['score']} - {row['summary_ko']}")
    if not scores:
        print("아직 점수가 없어요.")
        return 0

    base = scores[0]["date"]
    upto = last_complete_session(now)
    cfg = TraderConfig(**STRATEGIES["canary_eem"])
    close = load_prices(DATA_TICKERS + ["EEM"], "2024-01-01", use_cache=False).loc[:upto].dropna(how="all")
    rows = ledger(close, model_weights(close, cfg), scores, base, upto)
    with (folder / "equity.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")

    last = scores[-1]
    level = "전부 줄임" if last["score"] >= ALL_AT else "절반 줄임" if last["score"] >= HALF_AT else "그대로"
    end = rows[-1]
    state = {
        "schema_version": 1, "name": "AI 뉴스 위험 점수 (Gemini 무료)", "model": last.get("model", MODEL),
        "updated_at": now.isoformat(timespec="seconds"), "base_date": base, "base_equity": BASE_EQUITY,
        "last_date": end["date"], "rule": f"{HALF_AT}~{ALL_AT - 1}점 TQQQ/UPRO 절반, {ALL_AT}점 이상 전부 IEF로",
        "latest": {"date": last["date"], "score": last["score"], "action": level,
                   "summary_ko": last.get("summary_ko", ""), "top_risks": last.get("top_risks", [])},
        "canary_return": round(end["canary"] / BASE_EQUITY - 1, 6),
        "ai_return": round(end["ai"] / BASE_EQUITY - 1, 6),
        "days_scored": len(scores),
        "days_reduced": sum(1 for r in scores if r["score"] >= HALF_AT),
        "note": "가상 계좌입니다(주문 없음). 6개월 이상 쌓인 뒤에 쓸모를 판단합니다.",
    }
    (folder / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"장부 {end['date']}: 카나리아 {state['canary_return'] * 100:+.2f}%, "
          f"카나리아+AI {state['ai_return'] * 100:+.2f}% (점수 {len(scores)}일, 줄인 날 {state['days_reduced']}일)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
