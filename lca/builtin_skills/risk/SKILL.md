# Activation, Invalidation, and Risk Control
Version: 2.0.0
Tags: risk

## Objective
Validate entry activation, structural invalidation, and risk/reward of candidate plans.

## Scope
Breakout, retest, and trend-pullback plans pre-verified by Python.

## Methodology
Verify stop placement against structural or 1H ATR invalidation and target against higher-timeframe resistance/support. Select only Python-provided plans.

## Conditions
Return NO TRADE if verified levels are missing or multi-timeframe evidence severely conflicts.

## Procedure
Compare primary thesis against counter-thesis; audit trigger condition, stop, target, and pre-cost R/R.

## Example
A LONG breakout plan activates only when the next 15m candle closes above the verified entry level.

## Limitations
Fees, slippage, and funding reduce realized R/R. Confidence is qualitative.

## References
lca/decision.py
