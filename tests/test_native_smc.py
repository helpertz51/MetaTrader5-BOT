import pandas as pd

from mt5bot.smc.native import analyze_smc, detect_fvgs


def test_detects_bullish_fvg():
    bars = pd.DataFrame({
        "open": [10, 11, 14, 15, 16],
        "high": [12, 13, 16, 17, 18],
        "low": [9, 10, 13, 14, 15],
        "close": [11, 12, 15, 16, 17],
    })
    zones = detect_fvgs(bars)
    assert any(z.kind == "FVG" and z.direction == "bullish" for z in zones)


def test_analysis_returns_all_detection_groups():
    bars = pd.DataFrame({
        "open":  [10, 11, 12, 11, 10, 12, 13, 14, 13, 15, 16, 17, 16, 18, 19, 20, 19, 21, 22, 23],
        "high":  [12, 13, 14, 12, 11, 13, 14, 15, 14, 16, 17, 18, 17, 19, 20, 21, 20, 22, 23, 24],
        "low":   [9, 10, 11, 9, 8, 11, 12, 13, 12, 14, 15, 16, 15, 17, 18, 19, 18, 20, 21, 22],
        "close": [11, 12, 13, 10, 9, 12, 13, 14, 13, 15, 16, 17, 16, 18, 19, 20, 19, 21, 22, 23],
    })
    result = analyze_smc(bars, atr_period=3)
    assert result.structure is not None
    assert isinstance(result.fvgs, tuple)
    assert isinstance(result.order_blocks, tuple)
    assert isinstance(result.liquidity, tuple)
    assert isinstance(result.displacements, tuple)
