# Multi-Timeframe Trend and Momentum
Version: 2.0.0
Tags: trend,momentum

## Objective
Assess directional trend, momentum, volatility, and participation across timeframes.

## Scope
Closed 1D, 4H, 1H, and 15m candles.

## Methodology
Read EMA20/50/200 alignment first. Supplement with RSI14, MACD histogram, ATR14%, and volume ratio.

## Conditions
Interpret only non-null indicator values bound to their closed timestamps.

## Procedure
Evaluate higher timeframes (1D, 4H) first, then use 1H and 15m for pullback/breakout timing. Flag cross-timeframe conflicts.

## Example
Bullish EMA alignment on 4H with a negative 15m MACD histogram signals short-term counter-momentum within an uptrend.

## Limitations
EMAs and ATR lag sudden reversals. Overbought/oversold RSI alone does not confirm a reversal.

## References
https://ta-lib.org/functions/
