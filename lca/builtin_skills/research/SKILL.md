# Backtest Integrity and Look-Ahead Audit
Version: 2.0.0
Tags: research,backtest

## Objective
Verify causal signal generation, prevent look-ahead bias, and test cost robustness.

## Scope
Deterministic rule-based strategy replay and walk-forward evaluation.

## Methodology
Align signal availability timestamps with execution timestamps. Split data strictly chronologically and test under taker fees, slippage, and real funding.

## Conditions
Never tune rules on out-of-sample validation data. Apply known fees, slippage, and historical funding.

## Procedure
Compare full-series runs against prefix runs to detect repainting. Review out-of-sample Net PnL, Profit Factor, and Max Drawdown.

## Example
When stop loss and take profit are both touched within the same 15m bar, assume stop loss triggers first.

## Limitations
Historical replay reflects past regimes and execution assumptions only.

## References
https://www.freqtrade.io/en/stable/lookahead-analysis/
