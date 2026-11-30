#!/usr/bin/env python3
"""
strategy_base.py - Base Strategy Template Class for Tradex AutoTrader.

Plug your custom strategy rules into this class:
- `on_tick(tick)`: Called every second on every new market tick.
- `buy(...)` / `sell(...)`: Triggers buy or sell orders via Risk Manager & Engine.
"""
from abc import ABC, abstractmethod
import logging

class BaseStrategy(ABC):
    def __init__(self, name, symbol, risk_manager, trader_engine):
        self.name = name
        self.symbol = symbol
        self.risk_manager = risk_manager
        self.engine = trader_engine
        self.ticks_history = []

    @abstractmethod
    def on_tick(self, tick):
        """
        Custom Strategy Logic goes here!
        `tick` dictionary contains:
        - `ltp`, `bid`, `ask`, `spread`, `volume`, `open`, `high`, `low`, `close`, `iso_ist`
        """
        pass

    def buy(self, qty, current_ltp, sl_price, target_price=None):
        """Triggers a BUY order after passing risk manager safety checks."""
        valid, msg = self.risk_manager.validate_order(self.symbol, "BUY", qty, current_ltp, sl_price, current_ltp)
        if not valid:
            logging.warning(f"[{self.name}] BUY Order Rejected by Risk Manager: {msg}")
            return False, msg

        self.risk_manager.record_order_sent()
        return self.engine.place_order(self.symbol, "BUY", qty, current_ltp, sl_price, target_price)

    def sell(self, qty, current_ltp, sl_price, target_price=None):
        """Triggers a SELL order after passing risk manager safety checks."""
        valid, msg = self.risk_manager.validate_order(self.symbol, "SELL", qty, current_ltp, sl_price, current_ltp)
        if not valid:
            logging.warning(f"[{self.name}] SELL Order Rejected by Risk Manager: {msg}")
            return False, msg

        self.risk_manager.record_order_sent()
        return self.engine.place_order(self.symbol, "SELL", qty, current_ltp, sl_price, target_price)
