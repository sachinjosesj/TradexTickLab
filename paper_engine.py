#!/usr/bin/env python3
"""
paper_engine.py - Simulated Paper Trading Engine for Tradex AutoTrader.

Features:
1. Simulates fills, slippage, and execution without real money.
2. Auto-evaluates Stop-Loss and Target price hits on incoming live market ticks.
3. Tracks open positions, trade history, and Realized/Unrealized PnL.
"""
import time, logging

class PaperEngine:
    def __init__(self, initial_capital=100000.0, slippage_ticks=1.0):
        self.capital = initial_capital
        self.slippage = slippage_ticks
        self.position = None  # Current open position dict
        self.trade_history = []
        self.realized_pnl = 0.0

    def place_order(self, symbol, side, qty, entry_price, sl_price, target_price=None):
        """Simulates placing a new paper order."""
        if self.position:
            logging.warning("[PAPER] Position already open. Close existing position before opening new one.")
            return False, "Position already open"

        # Apply slippage
        fill_price = entry_price + (self.slippage if side.upper() in ("BUY", "LONG") else -self.slippage)

        self.position = {
            "symbol": symbol,
            "side": side.upper(),
            "qty": qty,
            "entry_price": fill_price,
            "sl_price": sl_price,
            "target_price": target_price,
            "entry_time": time.strftime("%Y-%m-%d %H:%M:%S")
        }

        logging.info(f"[PAPER ORDER] Opened {side.upper()} {qty} lot(s) {symbol} @ {fill_price:.2f} (SL: {sl_price}, Target: {target_price})")
        return True, self.position

    def on_tick(self, ltp, high=None, low=None):
        """Evaluates open positions against incoming live market prices."""
        if not self.position:
            return None

        pos = self.position
        side = pos["side"]
        sl = pos["sl_price"]
        target = pos["target_price"]
        qty = pos["qty"]
        entry = pos["entry_price"]

        close_reason = None
        exit_price = ltp

        # Check Stop-Loss and Target hits
        if side in ("BUY", "LONG"):
            if sl and ltp <= sl:
                close_reason = "STOP_LOSS"
                exit_price = sl
            elif target and ltp >= target:
                close_reason = "TARGET"
                exit_price = target
        elif side in ("SELL", "SHORT"):
            if sl and ltp >= sl:
                close_reason = "STOP_LOSS"
                exit_price = sl
            elif target and ltp <= target:
                close_reason = "TARGET"
                exit_price = target

        if close_reason:
            pnl = (exit_price - entry) * qty * 100 if side in ("BUY", "LONG") else (entry - exit_price) * qty * 100
            self.realized_pnl += pnl
            trade_record = {
                **pos,
                "exit_price": exit_price,
                "exit_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "reason": close_reason,
                "pnl": pnl
            }
            self.trade_history.append(trade_record)
            self.position = None
            logging.info(f"[PAPER CLOSED] {close_reason} hit! {side} @ {exit_price:.2f} | Trade PnL: {pnl:+.2f} | Total PnL: {self.realized_pnl:+.2f}")
            return trade_record

        return None

    def close_position(self, current_ltp, reason="MANUAL_CLOSE"):
        """Manually closes open paper position."""
        if not self.position:
            return None
        return self.on_tick(current_ltp) or self._force_close(current_ltp, reason)

    def _force_close(self, current_ltp, reason):
        pos = self.position
        side = pos["side"]
        qty = pos["qty"]
        entry = pos["entry_price"]
        pnl = (current_ltp - entry) * qty * 100 if side in ("BUY", "LONG") else (entry - current_ltp) * qty * 100
        self.realized_pnl += pnl
        trade_record = {
            **pos,
            "exit_price": current_ltp,
            "exit_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": reason,
            "pnl": pnl
        }
        self.trade_history.append(trade_record)
        self.position = None
        logging.info(f"[PAPER CLOSED] {reason} | Exit @ {current_ltp:.2f} | PnL: {pnl:+.2f}")
        return trade_record
