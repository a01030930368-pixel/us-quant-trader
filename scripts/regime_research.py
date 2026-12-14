"""Market-regime switching strategy (research only; nothing here trades).

Idea: read the market's mood from five independent signals every day, sort it
into four regimes, and hold a different portfolio in each. Leave quickly when
things get worse, come back slowly when they get better.

Signals (each "bad" = 1), all known at the day's close, traded next open:
  1. Trend:   SPY below its 200-day average
  2. Fear:    VIX above `vix_level`, or VIX above VIX3M (short-term panic)
  3. Credit:  Baa-Treasury spread above its 1-year average AND wider than
              3 months ago (FRED BAA10Y, used one day late)
  4. Canary:  EEM 13612W momentum <= 0 (same signal as the paper strategy)
  5. Breadth: fewer than half of the 9 sector ETFs above their 200-day average

Regimes from the number of bad signals: 0 strong, 1 normal, 2-3 nervous,
4-5 crisis. A worse regime takes effect the next day; a better one only after
it has held for `up_days` days in a row (rolling max of the raw regime).

Portfolios:
  strong  QQQ 50%, TQQQ 25%, UPRO 25%  (2x US equity, like the canary's risk-on)
  normal  SPY 50%, QQQ 50%
  nervous low-volatility sectors 60%, GLD 20%, IEF 20%
  crisis  IEF 50%, GLD 25%, SHY 25%

Everything above was fixed before looking at any result. Judged in three
periods (2006-07, 2008-14, 2015~) against SPY and the paper canary, with the
same pass rule as scripts/explore_new.py: higher Sharpe and max drawdown no
more than 2 points deeper, in all three periods.

Usage: python scripts/regime_research.py   (writes reports/regime.md, reports/regime_returns.csv)
"""
from __future__ import annotations

import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quant import new_strategies as ns  # noqa: E402
from quant.backtest import run_backtest  # noqa: E402
from quant.strategies import momentum_13612  # noqa: E402
from scripts import audit_canary as ac  # noqa: E402
from scripts import explore_new as ex  # noqa: E402

COST = 25.0
NAMES = ["강세", "보통", "불안", "폭락"]
BASE = dict(vix_level=22.0, up_days=10, buckets=(0, 1, 2, 2, 3, 3), drop=())
PORTFOLIOS = {
    0: {"QQQ": 0.5, "QQQ3X": 0.25, "SPY3X": 0.25},
    1: {"SPY": 0.5, "QQQ": 0.5},
    2: {"LOWVOL": 0.6, "GLD": 0.2, "IEF": 0.2},
    3: {"IEF": 0.5, "GLD": 0.25, "SHY": 0.25},
}
NO_LEVERAGE = {**PORTFOLIOS, 0: {"QQQ": 0.5, "SPY": 0.5}}
SIGNALS = ["추세", "공포(VIX)", "신용", "카나리아(EEM)", "업종 폭"]
RECENT = ("2026-10-12", None)


def signals(c: pd.DataFrame, vix: pd.DataFrame, spread: pd.Series, vix_level: float) -> pd.DataFrame:
    spy = c["SPY"]
    trend = spy < spy.rolling(200).mean()
    v, v3 = vix["^VIX"], vix["^VIX3M"]
    fear = (v > vix_level) | (v > v3).fillna(False)
    sp = spread.reindex(c.index).ffill().shift(1)
    credit = (sp > sp.rolling(252).mean()) & (sp > sp.shift(63))
    canary = momentum_13612(c[["EEM"]])["EEM"] <= 0
    sec = c[ns.SECTORS]
    breadth = (sec > sec.rolling(200).mean()).mean(axis=1) < 0.5
    out = pd.DataFrame({"추세": trend, "공포(VIX)": fear, "신용": credit.fillna(False),
                        "카나리아(EEM)": canary, "업종 폭": breadth}).astype(float)
    return out


def regime(sig: pd.DataFrame, buckets, up_days: int, drop=()) -> pd.Series:
    cols = [s for s in SIGNALS if s not in drop]
    n = sig[cols].sum(axis=1)
    if drop:  # keep the same 0..5 scale when a signal is left out
        n = (n * len(SIGNALS) / len(cols)).round()
    raw = n.astype(int).clip(0, 5).map(lambda k: buckets[k])
    return raw.rolling(up_days, min_periods=1).max().astype(int)


def weights(c: pd.DataFrame, reg: pd.Series, lowvol: pd.DataFrame, portfolios=PORTFOLIOS) -> pd.DataFrame:
    w = pd.DataFrame(0.0, index=c.index, columns=c.columns)
    for k, mix in portfolios.items():
        on = (reg == k).astype(float)
        for asset, share in mix.items():
            if asset == "LOWVOL":
                w[ns.SECTORS] += lowvol[ns.SECTORS].mul(on * share, axis=0)
            else:
                w[asset] += on * share
    return w


def run(c, o, vix, spread, lowvol, params, portfolios=PORTFOLIOS):
    p = {**BASE, **params}
    sig = signals(c, vix, spread, p["vix_level"])
    reg = regime(sig, p["buckets"], p["up_days"], p["drop"])
    res = run_backtest(c, weights(c, reg, lowvol, portfolios), COST, o)
    return res.returns, reg, sig, res.turnover


def pct(x):
    return f"{x * 100:.1f}%"


def cells(r, irx, periods):
    return [ex.stats(ac.per(r, p), irx) for p in periods]


def main():
    c, o, irx, high, low, vix, canary, macro = ex.load_all()
    spread = macro["BAA10Y"]
    lowvol = ns.low_vol_sectors(c, tranches=1).reindex(columns=c.columns, fill_value=0.0)
    lv_ret = run_backtest(c, ns.low_vol_sectors(c), COST, o).returns
    spy = ac.fixed(c, o, {"SPY": 1.0})
    qqq = ac.fixed(c, o, {"QQQ": 1.0})
    mix = 0.7 * canary + 0.3 * lv_ret

    base_r, reg, sig, turn = run(c, o, vix, spread, lowvol, {})
    nolev_r, _, _, _ = run(c, o, vix, spread, lowvol, {}, NO_LEVERAGE)
    periods = list(ex.PERIODS.values())
    all_periods = {**ex.PERIODS, "2020~": ("2020-01-01", None), "2022년": ("2022-01-01", "2022-12-31"),
                   "최근 (10/12~)": RECENT}

    out = ["# 시장 분위기별 액티브 전략 (연구)\n",
           f"데이터 {c.index[0].date()} ~ {c.index[-1].date()}. 신호는 종가, 체결은 다음 날 시가, 편도 비용 25bp. "
           "샤프는 단기국채 금리를 뺀 기준. 3배 ETF는 2010-03 전 모의, 이후 실제 TQQQ/UPRO.\n",
           "설계(결과를 보기 전에 고정): 신호 5개(추세 200일선, VIX>22 또는 VIX>VIX3M, 회사채 금리차 상승, "
           "EEM 모멘텀, 업종 9개 중 200일선 위 절반 미만)의 '나쁨' 개수로 분위기를 나눔. "
           "0개 강세(QQQ 50 + TQQQ 25 + UPRO 25), 1개 보통(SPY 50 + QQQ 50), 2~3개 불안(저변동성 업종 60 + 금 20 + 중기국채 20), "
           "4~5개 폭락(중기국채 50 + 금 25 + 단기국채 25). 나빠지면 다음 날 바로, 좋아지면 10일 연속 유지돼야 이동.\n",
           "판정: 세 구간(2006~07 / 2008~14 / 2015~) 모두 비교 대상보다 샤프가 높고 최대낙폭이 2%p 넘게 깊지 않아야 통과.\n",
           "## 구간별 성적 (연수익 / 최대낙폭 / 샤프)\n",
           "| 전략 | " + " | ".join(all_periods) + " |",
           "|---|" + "---|" * len(all_periods)]
    table = {"분위기 전략": base_r, "분위기 전략 (레버리지 없음)": nolev_r, "EEM 카나리아 (지금 모의투자)": canary,
             "카나리아 70 + 저변동성 30": mix, "SPY": spy, "QQQ": qqq}
    for name, r in table.items():
        row = []
        for p in all_periods.values():
            seg = ac.per(r, p)
            if len(seg) < 5:
                row.append("-")
                continue
            a, b, s = ex.stats(seg, irx)
            row.append(f"{pct(a)} / {pct(b)} / {s:.2f}" if len(seg) > 250 else f"{pct(float((1 + seg).prod() - 1))} (누적) / {pct(b)}")
        out.append(f"| {name} | " + " | ".join(row) + " |")

    def verdict(r):
        a = cells(r, irx, periods)
        return {ref: all(x[2] > y[2] and x[1] >= y[1] - ex.MDD_SLACK for x, y in zip(a, cells(rr, irx, periods)))
                for ref, rr in (("SPY", spy), ("카나리아", canary))}
    v = verdict(base_r)
    vn = verdict(nolev_r)
    out += ["", f"**판정** 분위기 전략: SPY 대비 {'통과' if v['SPY'] else '탈락'}, 카나리아 대비 {'통과' if v['카나리아'] else '탈락'}. "
            f"레버리지 없는 버전: SPY 대비 {'통과' if vn['SPY'] else '탈락'}, 카나리아 대비 {'통과' if vn['카나리아'] else '탈락'}.\n"]

    # robustness: nearby settings and leave-one-signal-out
    grid = [dict(vix_level=vl, up_days=ud, buckets=b)
            for vl, ud, b in itertools.product([20.0, 22.0, 25.0], [5, 10, 21],
                                               [(0, 1, 2, 2, 3, 3), (0, 0, 1, 2, 3, 3), (0, 1, 1, 2, 3, 3), (0, 1, 2, 3, 3, 3)])]
    ok_spy = ok_can = 0
    for p in grid:
        r = run(c, o, vix, spread, lowvol, p)[0]
        vv = verdict(r)
        ok_spy += vv["SPY"]
        ok_can += vv["카나리아"]
    out += ["## 근처 설정으로 바꿔 보기\n",
            f"VIX 기준(20/22/25) x 재진입 대기(5/10/21일) x 분위기 나누는 기준 4가지 = {len(grid)}개 중 "
            f"SPY 대비 통과 {ok_spy}개, 카나리아 대비 통과 {ok_can}개.\n",
            "| 빼 본 신호 | 2006~07 | 2008~14 | 2015~ |", "|---|---|---|---|"]
    for s in SIGNALS:
        r = run(c, o, vix, spread, lowvol, dict(drop=(s,)))[0]
        out.append(f"| {s} | " + " | ".join(f"{pct(a)} / {pct(b)} / {x:.2f}" for a, b, x in cells(r, irx, periods)) + " |")

    # behaviour
    yrs = (reg.index[-1] - reg.index[252]).days / 365.25
    switches = int((reg.iloc[252:].diff().abs() > 0).sum())
    share = reg.iloc[252:].value_counts(normalize=True).reindex(range(4), fill_value=0)
    out += ["", "## 어떻게 움직이나\n",
            f"분위기가 바뀐 횟수: 연 {switches / yrs:.1f}회. 연간 회전율 {turn.iloc[252:].sum() / yrs:.1f}배 "
            f"(비용 약 {turn.iloc[252:].sum() / yrs * COST / 100:.1f}%/년).\n",
            "| 분위기 | 시간 비중 |", "|---|---|"]
    out += [f"| {NAMES[k]} | {pct(share[k])} |" for k in range(4)]
    last = sig.iloc[-1]
    out += ["", f"**지금({reg.index[-1].date()}) 분위기: {NAMES[int(reg.iloc[-1])]}** "
            f"(나쁜 신호: {', '.join(s for s in SIGNALS if last[s] > 0) or '없음'})\n",
            "최근 분위기 변화:\n"]
    chg = reg[reg.diff() != 0].loc["2026-09-01":]
    out += [f"- {d.date()}: {NAMES[int(k)]}" for d, k in chg.items()]

    yearly = pd.DataFrame({n: (1 + r).groupby(r.index.year).prod() - 1 for n, r in
                           (("분위기", base_r), ("카나리아", canary), ("SPY", spy))}).loc[2006:]
    out += ["", "## 연도별 수익률\n", "| 연도 | 분위기 전략 | 카나리아 | SPY |", "|---|---|---|---|"]
    out += [f"| {y} | {pct(row['분위기'])} | {pct(row['카나리아'])} | {pct(row['SPY'])} |" for y, row in yearly.iterrows()]

    Path("reports").mkdir(exist_ok=True)
    Path("reports/regime.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    pd.DataFrame({"regime_strategy": base_r, "regime_nolev": nolev_r, "canary": canary, "mix70_30": mix,
                  "spy": spy, "regime": reg}).to_csv("reports/regime_returns.csv")
    print("\n".join(out))


if __name__ == "__main__":
    main()
