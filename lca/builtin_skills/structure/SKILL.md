# Swing Structure, BOS, CHoCH, and Liquidity Sweeps
Version: 2.0.0
Tags: structure

## Objective
Interpret confirmed swing highs/lows, Break of Structure (BOS), Change of Character (CHoCH), and sweeps.

## Scope
Closed OHLC candles across 1D, 4H, 1H, and 15m.

## Methodology
A confirmed pivot requires two closed bars on each side. A candle close beyond a prior pivot marks a break; a wick beyond that closes back inside marks a sweep.

## Conditions
Unconfirmed pivots provide context only. Use confirmation timestamps for historical audits.

## Procedure
Compare recent swing highs/lows against prior swings of the same type. Confirm break direction before labeling CHoCH.

## Example
A wick above a swing high followed by a close below indicates rejection during that bar.

## Limitations
OHLC bars alone cannot confirm resting liquidity or forced liquidations.

## References
lca/structure.py
