"""ISA idea: strategies built only from Korean-listed ETFs, measured in KRW.

Price series (KRW): the real Korean ETF from its listing date, and before that
a stand-in chained onto it (US ETF x USD/KRW, or a related Korean ETF):
  NDX   TIGER 미국나스닥100 133690       (before: QQQ x USDKRW)
  SP    TIGER 미국S&P500 360750          (before: SPY x USDKRW)
  K200  KODEX 200 069500
  SEMI  KODEX 반도체 091160
  KTB10 KOSEF 국고채10년 148070         (before: KODEX 국고채3년 114260)
  UST10 TIGER 미국채10년선물 305080      (before: IEF x USDKRW)
  GOLD  KODEX 골드선물(H) 132030         (before: GLD in USD, i.e. hedged)
  USD   KODEX 미국달러선물 261240        (before: USDKRW)
  CASH  KODEX 단기채권 153130            (before: KODEX 국고채3년)
  NDX2X KODEX 미국나스닥100레버리지(합성 H) 409820 (before: 2x QQQ daily, hedged, 1%/yr cost)
  KLEV  KODEX 레버리지 122630
US prices are taken from the previous US session (known before Seoul opens).

Strategies (fixed before looking at results), signals at the close, traded
the next day, one-way cost 10bp, monthly in 4 tranches where they rotate:
  S1 원화 올웨더 (fixed): NDX 25, SP 15, K200 10, KTB10 25, GOLD 15, USD 10
  S2 원화 듀얼모멘텀: top 2 by 13612W of NDX, SP, K200, SEMI, GOLD, UST10;
     a pick with momentum <= 0 goes to KTB10
  S3 원화 카나리아: S2, but when EEM's 13612W <= 0 everything goes to
     KTB10 50 + USD 25 + GOLD 25
  S4 원화 카나리아 + 레버리지: like the US paper strategy. Half = best 1 of
     NDX, SP, K200, GOLD, UST10; half = best 2 of NDX2X, KLEV, GOLD, UST10;
     the EEM gate sends everything to the S3 defence.
Compared with: the US plan (canary 70 + low-vol 30) converted to KRW, TIGER
나스닥100 held, KODEX 200 held, and a KRW 60/40.

Usage: python scripts/krx_research.py   (writes reports/krx.md)
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quant import new_strategies as ns  # noqa: E402
from quant.backtest import run_backtest  # noqa: E402
from quant.data import load_prices  # noqa: E402
from quant.strategies import _period_ends, momentum_13612  # noqa: E402
from scripts import audit_canary as ac  # noqa: E402
from scripts import explore_new as ex  # noqa: E402

COST = 10.0
KRX = {"NDX": "133690.KS", "SP": "360750.KS", "K200": "069500.KS", "SEMI": "091160.KS",
       "KTB10": "148070.KS", "KTB3": "114260.KS", "UST10": "305080.KS", "GOLD": "132030.KS",
       "USD": "261240.KS", "CASH": "153130.KS", "NDX2X": "409820.KS", "KLEV": "122630.KS"}
PERIODS = {"2011~14": ("2011-01-01", "2014-12-31"), "2015~19": ("2015-01-01", "2019-12-31"),
           "2020~": ("2020-01-01", None), "전체 2011~": ("2011-01-01", None)}


def chain(real: pd.Series, proxy: pd.Series) -> pd.Series:
    """Real series where it exists, proxy returns before it, on one level."""
    real = real.dropna()
    if real.empty:
        return proxy
    t0 = real.index[0]
    pr = proxy.loc[:t0].pct_change().fillna(0.0)
    before = (1 + pr).cumprod()
    before = before / before.iloc[-1] * real.iloc[0]
    return pd.concat([before.iloc[:-1], real]).sort_index()


def load_krw():
    raw = load_prices(list(KRX.values()), "2006-01-01")
    raw = raw.rename(columns={v: k for k, v in KRX.items()})
    idx = raw["K200"].dropna().index
    us = load_prices(["QQQ", "SPY", "IEF", "GLD", "EEM", "KRW=X"], "2006-01-01")
    fx = us["KRW=X"].where(us["KRW=X"].pct_change().abs() < 0.08)
    us = us.drop(columns="KRW=X").ffill()
    fx = fx.ffill()
    # previous US session for each Seoul day
    prev = idx - pd.Timedelta(days=1)
    usd = us.reindex(us.index.union(prev)).ffill().reindex(prev)
    usd.index = idx
    fxk = fx.reindex(fx.index.union(prev)).ffill().reindex(prev)
    fxk.index = idx
    r = raw.reindex(idx)
    q2 = (1 + 2 * usd["QQQ"].pct_change().fillna(0) - 0.01 / 252).cumprod()
    p = pd.DataFrame(index=idx)
    p["NDX"] = chain(r["NDX"], usd["QQQ"] * fxk)
    p["SP"] = chain(r["SP"], usd["SPY"] * fxk)
    p["K200"] = r["K200"]
    p["SEMI"] = r["SEMI"]
    p["KTB3"] = r["KTB3"]
    p["KTB10"] = chain(r["KTB10"], r["KTB3"])
    p["UST10"] = chain(r["UST10"], usd["IEF"] * fxk)
    p["GOLD"] = chain(r["GOLD"], usd["GLD"])
    p["USD"] = chain(r["USD"], fxk)
    p["CASH"] = chain(r["CASH"], r["KTB3"])
    p["NDX2X"] = chain(r["NDX2X"], q2)
    p["KLEV"] = r["KLEV"]
    p = p.ffill()
    eem = usd["EEM"]
    return p, eem, fxk


def rotate(p, assets, top_n, safe_mix, gate=None, offset=0):
    """Monthly (at month end + offset): top_n by 13612W; a pick <= 0 -> safe_mix.
    gate (bool Series): True = risk off -> everything to safe_mix."""
    mom = momentum_13612(p[assets])
    ends = _period_ends(p.index, "M", offset)
    w = pd.DataFrame(np.nan, index=p.index, columns=p.columns)
    for d in ends:
        row = mom.loc[d].dropna()
        out = pd.Series(0.0, index=p.columns)
        if row.empty:
            continue
        if gate is not None and bool(gate.get(d, False)):
            for a, s in safe_mix.items():
                out[a] += s
        else:
            for a, v in row.nlargest(top_n).items():
                if v > 0:
                    out[a] += 1 / top_n
                else:
                    for b, s in safe_mix.items():
                        out[b] += s / top_n
        w.loc[d] = out
    return w.ffill().fillna(0.0)


def tranched(build):
    return sum(build(k * 5) for k in range(4)) / 4


def backtest(p, w):
    return run_backtest(p, w.shift(1).fillna(0.0), COST).returns


def main():
    p, eem, fxk = load_krw()
    p = p.loc["2009-01-01":]
    gate = (momentum_13612(eem.to_frame())["EEM"] <= 0).reindex(p.index).fillna(False).astype(bool)
    defence = {"KTB10": 0.5, "USD": 0.25, "GOLD": 0.25}
    rf = (p["KTB3"].pct_change().fillna(0) * 252)  # approx risk-free for Sharpe

    fixed = pd.DataFrame(0.0, index=p.index, columns=p.columns)
    for a, s in {"NDX": .25, "SP": .15, "K200": .10, "KTB10": .25, "GOLD": .15, "USD": .10}.items():
        fixed[a] = s
    s2 = tranched(lambda o: rotate(p, ["NDX", "SP", "K200", "SEMI", "GOLD", "UST10"], 2, {"KTB10": 1.0}, offset=o))
    # EEM gate on each tranche's rebalance day -> defence mix until the next one
    def with_defence(build_assets, top_n, half=1.0):
        def b(o):
            w = rotate(p, build_assets, top_n, {"KTB10": 1.0}, None, o)
            ends = _period_ends(p.index, "M", o)
            g = gate.where(gate.index.isin(ends)).ffill().fillna(False).astype(bool)
            d = pd.DataFrame(0.0, index=p.index, columns=p.columns)
            for a, s in defence.items():
                d[a] = s
            keep = pd.DataFrame(np.repeat((~g.values)[:, None], w.shape[1], 1), index=w.index, columns=w.columns)
            return w.where(keep, d) * half
        return tranched(b)
    s3 = with_defence(["NDX", "SP", "K200", "SEMI", "GOLD", "UST10"], 2)
    s4 = with_defence(["NDX", "SP", "K200", "GOLD", "UST10"], 1, 0.5) + with_defence(["NDX2X", "KLEV", "GOLD", "UST10"], 2, 0.5)

    sixty = pd.DataFrame(0.0, index=p.index, columns=p.columns)
    sixty["K200"], sixty["NDX"], sixty["KTB10"] = 0.3, 0.3, 0.4

    # US plan converted to KRW
    c, o, irx, high, low, vix, canary, macro = ex.load_all()
    lv = run_backtest(c, ns.low_vol_sectors(c), 25.0, o).returns
    us_plan = 0.7 * canary + 0.3 * lv
    us_eq = (1 + us_plan).cumprod()
    prev = p.index - pd.Timedelta(days=1)
    us_eq_k = us_eq.reindex(us_eq.index.union(prev)).ffill().reindex(prev)
    us_eq_k.index = p.index
    us_krw = (us_eq_k * fxk.reindex(p.index)).pct_change().fillna(0.0)

    table = {
        "S1 원화 올웨더 (고정)": backtest(p, fixed),
        "S2 원화 듀얼모멘텀": backtest(p, s2),
        "S3 원화 카나리아": backtest(p, s3),
        "S4 원화 카나리아 + 레버리지": backtest(p, s4),
        "미국 계획(카나리아 70+저변동성 30) 원화 환산": us_krw,
        "TIGER 미국나스닥100 보유": p["NDX"].pct_change().fillna(0),
        "KODEX 200 보유": p["K200"].pct_change().fillna(0),
        "원화 60/40 (코스피 30, 나스닥 30, 국고채 40)": backtest(p, sixty),
    }
    out = ["# ISA용 국내 상장 ETF 전략 (연구)\n",
           f"데이터 {p.index[0].date()} ~ {p.index[-1].date()} (한국 거래일). 원화 기준, 세금 전. "
           "국내 ETF 상장 전 구간은 미국 ETF x 환율 등으로 대신함(설명은 스크립트 맨 위). "
           "신호는 종가, 체결은 다음 날, 편도 10bp. 샤프는 국고채3년 수익률을 뺀 근사치.\n",
           "| 전략 | " + " | ".join(PERIODS) + " |", "|---|" + "---|" * len(PERIODS)]
    for name, r in table.items():
        cells = []
        for a, b in PERIODS.values():
            seg = r.loc[a:b] if b else r.loc[a:]
            m = ac.metrics(seg, rf)
            cells.append(f"{ex.pct(m['연수익(CAGR)'])} / {ex.pct(m['최대낙폭'])} / {m['샤프']:.2f}")
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    yearly = pd.DataFrame({n: (1 + r).groupby(r.index.year).prod() - 1 for n, r in table.items()}).loc[2011:]
    out += ["", "## 연도별\n", "| 연도 | " + " | ".join(table) + " |", "|---|" + "---|" * len(table)]
    out += [f"| {y} | " + " | ".join(ex.pct(v) for v in row) + " |" for y, row in yearly.iterrows()]
    first = {k: str(v.dropna().index[0].date()) for k, v in load_prices(list(KRX.values()), "2006-01-01").items()}
    out += ["", "실제 국내 ETF 시작일: " + ", ".join(f"{k} {first[v]}" for k, v in KRX.items()) + "\n"]
    Path("reports").mkdir(exist_ok=True)
    Path("reports/krx.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
