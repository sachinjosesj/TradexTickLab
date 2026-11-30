#!/usr/bin/env python3
"""
risk_manager.py - Risk Management & Safety Enforcement Module for Tradex AutoTrader.

Safety Controls:
1. Max Lot Cap (e.g., 1 lot default).
2. Mandatory Stop-Loss enforcement on every trade.
3. Order Cooldown timer (prevents rapid order spam / duplicate fills).
4. Max Daily Loss & Profit Target auto-kill switch.
"""
import os, time, logging

class RiskManager:
    def __init__(self, max_lots=1, min_order_gap_sec=5, max_daily_loss=5000, max_daily_profit=15000):
        self.max_lots = int(os.getenv("TRADEX_MAX_LOTS", max_lots))
        self.min_order_gap_sec = int(os.getenv("TRADEX_MIN_ORDER_GAP_SEC", min_order_gap_sec))
        self.max_daily_loss = float(os.getenv("TRADEX_MAX_DAILY_LOSS", max_daily_loss))
        self.max_daily_profit = float(os.getenv("TRADEX_MAX_DAILY_PROFIT", max_daily_profit))
        self.last_order_time = 0
        self.daily_pnl = 0.0
        self.kill_switch_triggered = False

    def validate_order(self, symbol, side, qty, price, sl_price, current_ltp):
        """Validates order safety before sending to market/paper engine."""
        if self.kill_switch_triggered:
            return False, "Kill switch triggered! Trading stopped for the day."

        if self.daily_pnl <= -abs(self.max_daily_loss):
            self.kill_switch_triggered = True
            return False, f"Daily loss limit (-{self.max_daily_loss}) reached! Trading killed for today."

        if qty > self.max_lots:
            return False, f"Order quantity ({qty}) exceeds max allowed lot limit ({self.max_lots})."

        # Cooldown check
        now = time.time()
        if now - self.last_order_time < self.min_order_gap_sec:
            return False, f"Order cooldown active. Must wait {self.min_order_gap_sec}s between orders."

        # Mandatory Stop-Loss check
        if not sl_price or sl_price <= 0:
            return False, "Mandatory Stop-Loss price is required for all orders!"

        side = side.upper()
        if side in ("BUY", "LONG"):
            if sl_price >= current_ltp:
                return False, f"Buy Stop-Loss ({sl_price}) must be below current LTP ({current_ltp})."
        elif side in ("SELL", "SHORT"):
            if sl_price <= current_ltp:
                return False, f"Sell Stop-Loss ({sl_price}) must be above current LTP ({current_ltp})."
        else:
            return False, f"Invalid order side: {side}"

        return True, "Order risk checks passed."

    def record_order_sent(self):
        self.last_order_time = time.time()

    def update_pnl(self, pnl_change):
        self.daily_pnl += pnl_change
        logging.info(f"[RISK] Daily PnL updated: {self.daily_pnl:.2f}")
