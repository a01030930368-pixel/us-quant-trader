"""Two research questions (nothing here trades):

A. Economic-calendar days. Do US stocks earn more around scheduled events?
   Events: FOMC announcement days (dates read from federalreserve.gov), the
   day before them, the US jobs report (first Friday of the month, approximate)
   and monthly option expiry (third Friday). For each: SPY's average daily
   return on those days vs all other days, per period, with a t-stat. Then an
   overlay on the portfolio we plan to run (canary 70 + low-vol sectors 30):
   hold 100% SPY on the event day(s), the usual portfolio otherwise, paying
   25bp each way for the switch.

B. Pacing monthly contributions. Each month the owner adds a fixed amount B.
   Plain DCA invests B every month. The pacing rule invests m x B, with m set
   by SPY's state at the month end:
       SPY > 15% above its 200-day average  -> 0.5 (the rest waits)
       drawdown from the high 0 to -10%     -> 1.0
       -10% to -20%                          -> 1.5
       -20% to -30%                          -> 2.0
       below -30%                            -> 3.0
   Money that waits sits in SHY (short Treasuries); extra buys come from that
   reserve and stop when it is empty. Same deposits in both. Compared on final
   value / deposits and the money-weighted annual return (IRR), over every
   10-year window that starts in January, for SPY and for the 70/30 portfolio.

Rules above were fixed before looking at results.
Usage: python scripts/event_pacing_research.py   (writes reports/event_pacing.md)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quant import new_strategies as ns  # noqa: E402
from quant.backtest import run_backtest  # noqa: E402
from scripts import audit_canary as ac  # noqa: E402
from scripts import explore_new as ex  # noqa: E402

COST = 25.0
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}


# ---------- A. event dates ----------

def fomc_dates() -> list[pd.Timestamp]:
    """Announcement day (last day) of each scheduled FOMC meeting, 2006~,
    read from the Federal Reserve's calendar pages."""
    import requests
    hdr = {"User-Agent": "Mozilla/5.0 (research script)"}
    out = set()
    pat = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                     r"\s+(\d{1,2})(?:\s*-\s*(?:(January|February|March|April|May|June|July|August|September|October|"
                     r"November|December)\s+)?(\d{1,2}))?\s+Meeting\s*-\s*(\d{4})", re.I)
    for year in range(2006, 2021):
        try:
            html = requests.get(f"https://www.federalreserve.gov/monetarypolicy/fomchistorical{year}.htm",
                                headers=hdr, timeout=60).text
        except Exception as e:  # noqa: BLE001
            print("fomc", year, e)
            continue
        for m1, d1, m2, d2, y in pat.findall(html):
            if "conference call" in m1.lower():
                continue
            month = MONTHS[(m2 or m1).lower()]
            out.add(pd.Timestamp(int(y), month, int(d2 or d1)))
    html = requests.get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", headers=hdr, timeout=60).text
    for block in re.split(r'<h4><a id="\d+">', html)[1:]:
        ym = re.match(r"(\d{4}) FOMC Meetings", block)
        if not ym:
            continue
        y = int(ym.group(1))
        months = re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>', block)
        days = re.findall(r'fomc-meeting__date[^>]*>([^<]+)<', block)
        for mo, dy in zip(months, days):
            mo = mo.split("/")[-1].strip().lower()
            dd = re.findall(r"\d{1,2}", dy)
            if mo in MONTHS and dd and "unscheduled" not in dy.lower():
                out.add(pd.Timestamp(y, MONTHS[mo], int(dd[-1])))
    return sorted(d for d in out if d.year >= 2006)


def nth_friday(index: pd.DatetimeIndex, n: int) -> pd.DatetimeIndex:
    s = pd.Series(index, index=index)
    fri = s[s.dt.weekday == 4]
    k = fri.groupby([fri.dt.year, fri.dt.month]).cumcount() + 1
    return pd.DatetimeIndex(fri[k == n].values)


def tstat(x: pd.Series) -> float:
    x = x.dropna()
    return float(x.mean() / (x.std() / np.sqrt(len(x)))) if len(x) > 2 else float("nan")


def event_section(c, spy_r, base_r, irx) -> list[str]:
    idx = c.index
    fomc = fomc_dates()
    fomc_td = pd.DatetimeIndex([d for d in fomc if d in idx])
    before = pd.DatetimeIndex([idx[idx.get_loc(d) - 1] for d in fomc_td if idx.get_loc(d) > 0])
    events = {
        "FOMC 발표일": fomc_td,
        "FOMC 전날": before,
        "FOMC 전날 + 당일": before.union(fomc_td),
        "고용지표 발표일 (첫째 금요일, 근사)": nth_friday(idx, 1),
        "옵션 만기일 (셋째 금요일)": nth_friday(idx, 3),
    }
    out = ["## A. 경제 일정 효과\n",
           f"FOMC 발표일 {len(fomc_td)}개를 연준 홈페이지에서 읽었어요 "
           f"({fomc_td[0].date() if len(fomc_td) else '-'} ~ {fomc_td[-1].date() if len(fomc_td) else '-'}).\n",
           "### 그날 SPY 하루 평균 수익 (그 외 날과 비교)\n",
           "| 일정 | 구간 | 그날 평균 | 다른 날 평균 | 차이 t값 | 횟수 |", "|---|---|---|---|---|---|"]
    for name, days in events.items():
        for pname, p in ex.PERIODS.items():
            r = ac.per(spy_r, p)
            on = r[r.index.isin(days)]
            off = r[~r.index.isin(days)]
            diff_t = (on.mean() - off.mean()) / np.sqrt(on.var() / max(len(on), 1) + off.var() / len(off)) if len(on) > 2 else float("nan")
            out.append(f"| {name} | {pname} | {on.mean() * 100:.3f}% | {off.mean() * 100:.3f}% | {diff_t:.2f} | {len(on)} |")
    out += ["", "### 계획한 포트폴리오(카나리아 70 + 저변동성 30)에 얹으면\n",
            "그날만 SPY 100%로 바꾸고 다음 날 되돌림. 바꿀 때마다 25bp씩(왕복 50bp) 비용.\n",
            "| 방식 | 2006~07 | 2008~14 | 2015~ | 세 구간 모두 기본보다 샤프↑ |", "|---|---|---|---|---|"]
    base_cells = [ex.stats(ac.per(base_r, p), irx) for p in ex.PERIODS.values()]
    out.append("| 기본 (얹지 않음) | " + " | ".join(f"{ex.pct(a)} / {ex.pct(b)} / {s:.2f}" for a, b, s in base_cells) + " | - |")
    for name, days in events.items():
        flag = pd.Series(c.index.isin(days), index=c.index)
        for cost in (COST, 5.0):
            r = base_r.where(~flag, spy_r)
            switches = flag.astype(int).diff().abs().fillna(0)
            r = r - switches * cost / 10_000
            cells = [ex.stats(ac.per(r, p), irx) for p in ex.PERIODS.values()]
            ok = all(x[2] > y[2] for x, y in zip(cells, base_cells))
            out.append(f"| {name} (비용 {cost:g}bp) | " + " | ".join(f"{ex.pct(a)} / {ex.pct(b)} / {s:.2f}" for a, b, s in cells)
                       + f" | {'예' if ok else '아니오'} |")
    return out


# ---------- B. pacing ----------

def multiplier(spy: pd.Series) -> pd.Series:
    dd = spy / spy.cummax() - 1
    hot = spy / spy.rolling(200).mean() - 1 > 0.15
    m = pd.Series(1.0, index=spy.index)
    m[dd <= -0.10] = 1.5
    m[dd <= -0.20] = 2.0
    m[dd <= -0.30] = 3.0
    m[hot] = 0.5
    return m


def irr(flows: list[float]) -> float:
    """Monthly flows (negative = money in), last one = final value. Annualised."""
    lo, hi = -0.99, 1.0
    f = np.array(flows)
    t = np.arange(len(f))
    for _ in range(200):
        mid = (lo + hi) / 2
        v = (f / (1 + mid) ** t).sum()
        lo, hi = (mid, hi) if v > 0 else (lo, mid)
    return (1 + mid) ** 12 - 1


def simulate(asset_r: pd.Series, cash_r: pd.Series, mult: pd.Series, start, years=10, paced=True, keep=0.0):
    """Month by month: deposit 1, invest m (or 1), rest waits in cash_r."""
    r = asset_r.loc[start:]
    ends = r.groupby(r.index.to_period("M")).tail(1).index[: years * 12 + 1]
    if len(ends) < years * 12 + 1:
        return None
    inv = res = 0.0
    flows = []
    prev = None
    reserve_share = []
    for d in ends:
        if prev is not None:
            inv *= float((1 + asset_r.loc[prev:d].iloc[1:]).prod())
            res *= float((1 + cash_r.loc[prev:d].iloc[1:]).prod())
        if d == ends[-1]:
            flows.append(inv + res)
            break
        res += 1.0
        want = float(mult.loc[d]) if paced else 1.0
        if paced and want == 1.0:
            want = 1.0 - keep  # build a standing reserve on normal months
        put = min(want, res)
        inv += put
        res -= put
        flows.append(-1.0)
        reserve_share.append(res / (inv + res))
        prev = d
    deposits = years * 12
    return {"배수": (inv + res) / deposits, "IRR": irr(flows), "대기 비중": float(np.mean(reserve_share))}


def pacing_section(c, spy_r, base_r) -> list[str]:
    cash_r = c["SHY"].pct_change().fillna(0.0)
    mult = multiplier(c["SPY"])
    out = ["", "## B. 매수 금액 완급 조절\n",
           "매달 1씩 입금. 일정 적립은 매달 1을 그대로 투자, 완급 조절은 규칙대로 0.5~3배 투자(대기 자금은 SHY). "
           "1월에 시작하는 10년 구간마다 비교.\n",
           "| 투자 대상 | 구간 수 | 완급 조절이 이긴 비율 | 평균 IRR (조절 / 일정) | 평균 최종 배수 (조절 / 일정) | 평균 대기 비중 |",
           "|---|---|---|---|---|---|"]
    detail = ["", "### 구간별 (SPY)\n", "| 시작 | 조절 IRR | 일정 IRR | 조절 배수 | 일정 배수 |", "|---|---|---|---|---|"]
    for name, r in (("SPY", spy_r), ("카나리아 70 + 저변동성 30", base_r)):
        rows = []
        for y in range(2006, 2017):
            a = simulate(r, cash_r, mult, f"{y}-01-01", paced=True)
            b = simulate(r, cash_r, mult, f"{y}-01-01", paced=False)
            if a and b:
                rows.append((y, a, b))
                if name == "SPY":
                    detail.append(f"| {y} | {ex.pct(a['IRR'])} | {ex.pct(b['IRR'])} | {a['배수']:.2f} | {b['배수']:.2f} |")
        if not rows:
            continue
        win = np.mean([a["배수"] > b["배수"] for _, a, b in rows])
        out.append(f"| {name} | {len(rows)} | {win:.0%} | {ex.pct(np.mean([a['IRR'] for _, a, _ in rows]))} / "
                   f"{ex.pct(np.mean([b['IRR'] for _, _, b in rows]))} | {np.mean([a['배수'] for _, a, _ in rows]):.2f} / "
                   f"{np.mean([b['배수'] for _, _, b in rows]):.2f} | {ex.pct(np.mean([a['대기 비중'] for _, a, _ in rows]))} |")
    out += ["", "### 대기 자금을 미리 모아 두면 (추가 시험)\n",
            "위 규칙은 '과열' 달(3%)에만 대기 자금이 생겨서, 하락장에 더 살 돈이 거의 없었어요. "
            "그래서 평소 달에도 입금의 일부를 대기 자금으로 남기는 버전을 따로 봤어요. 결과를 본 뒤 추가한 시험이에요.\n",
            "| 투자 대상 | 평소 남기는 비율 | 이긴 비율 | 평균 IRR (조절 / 일정) | 평균 최종 배수 (조절 / 일정) | 평균 대기 비중 |",
            "|---|---|---|---|---|---|"]
    for name, r in (("SPY", spy_r), ("카나리아 70 + 저변동성 30", base_r)):
        for keep in (0.1, 0.2, 0.3):
            rows = []
            for y in range(2006, 2017):
                a = simulate(r, cash_r, mult, f"{y}-01-01", paced=True, keep=keep)
                b = simulate(r, cash_r, mult, f"{y}-01-01", paced=False)
                if a and b:
                    rows.append((a, b))
            out.append(f"| {name} | {keep:.0%} | {np.mean([a['배수'] > b['배수'] for a, b in rows]):.0%} | "
                       f"{ex.pct(np.mean([a['IRR'] for a, _ in rows]))} / {ex.pct(np.mean([b['IRR'] for _, b in rows]))} | "
                       f"{np.mean([a['배수'] for a, _ in rows]):.2f} / {np.mean([b['배수'] for _, b in rows]):.2f} | "
                       f"{ex.pct(np.mean([a['대기 비중'] for a, _ in rows]))} |")
    share = mult.loc["2006":].groupby(mult.loc["2006":]).size() / len(mult.loc["2006":])
    out += detail
    out += ["", "규칙별 시간 비중(2006~, 매일 기준): " + ", ".join(f"{k:g}배 {v:.0%}" for k, v in share.items()) + "\n"]
    return out


def main():
    c, o, irx, high, low, vix, canary, macro = ex.load_all()
    lv = run_backtest(c, ns.low_vol_sectors(c), COST, o).returns
    base_r = 0.7 * canary + 0.3 * lv
    spy_r = c["SPY"].pct_change().fillna(0.0)
    out = ["# 경제 일정 효과 + 매수 금액 완급 조절 (연구)\n",
           f"데이터 {c.index[0].date()} ~ {c.index[-1].date()}. 규칙은 결과를 보기 전에 고정.\n"]
    try:
        out += event_section(c, spy_r, base_r, irx)
    except Exception as e:  # noqa: BLE001
        out += ["## A. 경제 일정 효과\n", f"FOMC 날짜를 읽지 못했어요: {e}\n"]
    out += pacing_section(c, spy_r, base_r)
    Path("reports").mkdir(exist_ok=True)
    Path("reports/event_pacing.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
