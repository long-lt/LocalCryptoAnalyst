# Funding, Open Interest, and Taker Flow
Version: 2.0.0
Tags: futures

## Objective
Contextualize perpetual futures metrics alongside price action.

## Scope
Binance USD-M Futures funding rate, open interest, taker buy share, and order book snapshot.

## Methodology
Compare current funding against recent history. Cross-check OI changes with price and volume at the same timestamp. Use taker buy share and order book imbalance as supplementary pressure context.

## Conditions
Ignore stale or missing feeds. Explicitly note missing fields and observation windows.

## Procedure
Check alignment among funding, OI, price, and volume. Treat order book imbalance strictly as a single-point snapshot.

## Example
Rising price with rising OI can align with fresh positioning, though aggregated feeds do not identify passive vs. aggressive sides.

## Limitations
Funding and OI do not guarantee future positioning. Order book snapshots change rapidly.

## References
https://developers.binance.com/en/docs/catalog
