"""Probe which Korean-listed ETFs Yahoo has, and from when (research helper)."""
import yfinance as yf
import pandas as pd
T = {
 "069500.KS": "KODEX 200", "102110.KS": "TIGER 200", "133690.KS": "TIGER 미국나스닥100",
 "360750.KS": "TIGER 미국S&P500", "379800.KS": "KODEX 미국S&P500TR", "379810.KS": "KODEX 미국나스닥100TR",
 "409820.KS": "KODEX 미국나스닥100레버리지(합성 H)", "225040.KS": "TIGER 미국S&P500레버리지(합성 H)",
 "122630.KS": "KODEX 레버리지", "114260.KS": "KODEX 국고채3년", "148070.KS": "KOSEF 국고채10년",
 "305080.KS": "TIGER 미국채10년선물", "304660.KS": "KODEX 미국채울트라30년선물(H)",
 "132030.KS": "KODEX 골드선물(H)", "411060.KS": "ACE KRX금현물", "261240.KS": "KODEX 미국달러선물",
 "153130.KS": "KODEX 단기채권", "214980.KS": "KODEX 단기채권PLUS", "458730.KS": "TIGER 미국배당다우존스",
 "195930.KS": "TIGER 유로스탁스50(합성 H)", "195980.KS": "ARIRANG 신흥국MSCI(합성 H)",
 "143850.KS": "TIGER 미국S&P500선물(H)", "238720.KS": "KINDEX 일본Nikkei225(H)", "192090.KS": "TIGER 차이나CSI300",
 "130680.KS": "TIGER 원유선물Enhanced(H)", "139260.KS": "TIGER 200 IT", "091160.KS": "KODEX 반도체",
 "229200.KS": "KODEX 코스닥150", "251340.KS": "KODEX 코스닥150선물인버스", "114800.KS": "KODEX 인버스",
 "273130.KS": "KODEX 종합채권(AA-이상)액티브", "136340.KS": "KBSTAR 중기우량회사채",
 "381170.KS": "TIGER 미국테크TOP10 INDXX", "390390.KS": "KODEX 미국반도체MV", "161510.KS": "ARIRANG 고배당주",
 "211560.KS": "TIGER 배당성장", "266160.KS": "KODEX 고배당", "152380.KS": "KODEX 국채선물10년",
}
rows = []
for t, n in T.items():
    try:
        d = yf.download(t, start="2000-01-01", auto_adjust=True, progress=False)["Close"].dropna()
        d = d.iloc[:, 0] if isinstance(d, pd.DataFrame) else d
        rows.append(f"| {t} | {n} | {d.index[0].date() if len(d) else '-'} | {len(d)} | {float(d.iloc[-1]) if len(d) else '-'} |")
    except Exception as e:  # noqa: BLE001
        rows.append(f"| {t} | {n} | 오류 {e} | | |")
out = "| 코드 | 이름(추정) | 시작일 | 일수 | 최근가 |\n|---|---|---|---|---|\n" + "\n".join(rows)
open("reports/krx_probe.md", "w").write(out + "\n")
print(out)
