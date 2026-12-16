import numpy as np
import pandas as pd
import pytest

from scripts.ai_risk_paper import (ScoreError, apply_overlay, ledger, parse_reply,
                                   score_series)


def test_parse_reply_reads_json_inside_text():
    out = parse_reply('Here:\n```json\n{"score": 72, "top_risks": ["a", "b", "c", "d"], '
                      '"summary_ko": "위험"}\n```')
    assert out == {"score": 72, "top_risks": ["a", "b", "c"], "summary_ko": "위험"}


@pytest.mark.parametrize("text", ["no json", '{"score": 140}', '{"score": "high"}', '{"score": true}'])
def test_parse_reply_rejects_bad_answers(text):
    with pytest.raises(ScoreError):
        parse_reply(text)


def test_score_applies_from_its_own_day_and_expires():
    idx = pd.bdate_range("2026-12-14", "2026-12-24")
    s = score_series([{"date": "2026-12-15", "score": 80}], idx)
    assert np.isnan(s["2026-12-14"])          # nothing before the first score
    assert s["2026-12-15"] == 80 and s["2026-12-18"] == 80
    assert np.isnan(s["2026-12-21"])          # 6 days old -> off


def test_overlay_only_moves_leveraged_etfs_to_ief():
    idx = pd.bdate_range("2026-12-14", periods=3)
    w = pd.DataFrame({"QQQ": 0.25, "TQQQ": 0.25, "UPRO": 0.25, "IEF": 0.0, "GLD": 0.23}, index=idx)
    out = apply_overlay(w, pd.Series([50, 75, 90], index=idx, dtype=float))
    assert out.iloc[0].equals(w.iloc[0])
    assert out.iloc[1][["TQQQ", "UPRO", "IEF"]].tolist() == [0.125, 0.125, 0.25]
    assert out.iloc[2][["TQQQ", "UPRO", "IEF"]].tolist() == [0.0, 0.0, 0.5]
    assert np.allclose(out.sum(axis=1), w.sum(axis=1))
    assert (out["QQQ"] == w["QQQ"]).all() and (out["GLD"] == w["GLD"]).all()


def test_ledger_uses_score_only_from_next_session():
    idx = pd.bdate_range("2026-12-14", periods=4)
    close = pd.DataFrame({"TQQQ": [100, 50, 50, 25], "IEF": [100, 100, 100, 100]}, index=idx, dtype=float)
    w = pd.DataFrame({"TQQQ": 1.0, "IEF": 0.0}, index=idx)
    rows = ledger(close, w, [{"date": "2026-12-15", "score": 90}], "2026-12-14", idx[-1])
    by = {r["date"]: r for r in rows}
    # 12/15's fall happens before the score can act; both accounts lose it.
    assert by["2026-12-15"]["canary"] == by["2026-12-15"]["ai"] == 50_000
    # From 12/15's close the AI account is in IEF (sell + buy = 2 x 0.25%) and skips 12/17's halving.
    assert by["2026-12-17"]["canary"] == 25_000
    assert by["2026-12-17"]["ai"] == pytest.approx(50_000 * (1 - 2 * 0.0025), rel=1e-9)
