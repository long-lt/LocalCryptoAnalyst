# Market Regime and Strategy Selection
Version: 2.0.0
Tags: regime

## Objective
Interpret the deterministic market regime and select only plans aligned with that regime.

## Scope
Six canonical regimes (TRENDING_UP, TRENDING_DOWN, RANGE, HIGH_VOLATILITY, DISLOCATED, UNKNOWN) across closed 1D, 4H, 1H, and 15m candles.

## Methodology
Python computes ADX14 (+DI/-DI) on 1H, ATR14% and 100-bar ATR percentile, 20-bar Bollinger width percentile, Hurst exponent on log returns, and multi-timeframe EMA alignment. Adaptive Strategy Selector already filters out counter-trend and range-pullback plans before LLM review.

## Conditions
DISLOCATED and UNKNOWN always require NO TRADE. RANGE blocks trend-pullback plans. HIGH_VOLATILITY requires higher R/R and 4H trend alignment with 50% reduced risk budget. Select only plan_ids present in plans.

## Procedure
Read regime and reasons first. Cross-check timeframe trends and structure. If a lower timeframe conflicts with the macro regime, document it in counter_thesis instead of reversing direction.

## Example
In TRENDING_DOWN with ADX1H > 25 and -DI > +DI, prefer short-pullback or short-breakout; a brief 15m bounce is a risk note, not a LONG trigger.

## Limitations
Regime indicators lag sudden news shocks. Hurst has higher variance on short windows. Regime confidence is an internal score, not a calibrated probability.

## References
lca/regime.py
