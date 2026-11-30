#!/usr/bin/env python3
"""
sample_ma_crossover_strategy.py - Example Moving Average Crossover Strategy for Tradex AutoTrader.

Demonstrates how easy it is to plug in your custom strategy logic!
"""
from strategy_base import BaseStrategy
import logging

class MovingAverageCrossoverStrategy(BaseStrategy):
    def __init__(self, symbol, risk_manager, trader_engine, fast_period=5, slow_period=20):
        super().__init__("MA_Crossover_Strategy", symbol, risk_manager, trader_engine)
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.prices = []

    def on_tick(self, tick):
        ltp = float(tick.get("ltp", 0))
        if not ltp:
            return

        self.prices.append(ltp)
        if len(self.prices) > 200:
            self.prices.pop(0)

        # Wait until we have enough ticks for MA calculations
        if len(self.prices) < self.slow_period:
            return

        fast_ma = sum(self.prices[-self.fast_period:]) / self.fast_period
        slow_ma = sum(self.prices[-self.slow_period:]) / self.slow_period

        # Evaluate open position against current tick
        if hasattr(self.engine, "on_tick"):
            self.engine.on_tick(ltp)

        # Strategy Entry Signal Logic:
        if fast_ma > slow_ma and not getattr(self.engine, "position", None):
            # Fast MA crossed above Slow MA -> BUY Signal
            sl_price = round(ltp - 20.0, 2)     # 20 points Stop-Loss
            target_price = round(ltp + 40.0, 2) # 40 points Target
            logging.info(f"[{self.name}] BUY Signal! Fast MA ({fast_ma:.2f}) > Slow MA ({slow_ma:.2f}) @ LTP {ltp:.2f}")
            self.buy(qty=1, current_ltp=ltp, sl_price=sl_price, target_price=target_price)

        elif fast_ma < slow_ma and not getattr(self.engine, "position", None):
            # Fast MA crossed below Slow MA -> SELL Signal
            sl_price = round(ltp + 20.0, 2)     # 20 points Stop-Loss
            target_price = round(ltp - 40.0, 2) # 40 points Target
            logging.info(f"[{self.name}] SELL Signal! Fast MA ({fast_ma:.2f}) < Slow MA ({slow_ma:.2f}) @ LTP {ltp:.2f}")
            self.sell(qty=1, current_ltp=ltp, sl_price=sl_price, target_price=target_price)
