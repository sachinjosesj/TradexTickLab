#!/usr/bin/env python3
"""
main_trader.py - Main Automated Trading Runner for Tradex AutoTrader.

Usage:
  python main_trader.py --mode paper     # Run in Paper Trading Mode (Simulated, 100% Risk-Free)
  python main_trader.py --mode live      # Run in Live Execution Mode (Real Orders with Safety Guards)
"""
import argparse, logging, time, os, sys
import tradex_client as tc
from risk_manager import RiskManager
from paper_engine import PaperEngine
from sample_ma_crossover_strategy import MovingAverageCrossoverStrategy

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler("autotrader.log")]
)

def main():
    parser = argparse.ArgumentParser(description="Tradex Automated Trading Engine")
    parser.add_argument("--mode", choices=["paper", "live"], default="paper", help="Execution mode: paper or live")
    parser.add_argument("--symbol", default=tc.DEFAULT_SYMBOL, help="Trading instrument symbol")
    parser.add_argument("--interval", type=float, default=1.0, help="Market tick polling interval in seconds")
    args = parser.parse_args()

    logging.info("==================================================")
    logging.info(f"   TRADEX AUTOMATED TRADING ENGINE INITIALIZING   ")
    logging.info(f"   Mode: {args.mode.upper()} | Symbol: {args.symbol}")
    logging.info("==================================================")

    # Initialize Risk Manager
    risk_mgr = RiskManager(max_lots=1, min_order_gap_sec=5, max_daily_loss=5000)

    # Initialize Execution Engine
    if args.mode == "paper":
        engine = PaperEngine(initial_capital=100000.0)
        logging.info("[ENGINE] Paper Trading Engine active (Simulated execution).")
    else:
        # Live Mode
        logging.warning("!!! WARNING: LIVE TRADING MODE SELECTED !!!")
        confirm = input("Type 'YES' to confirm live order placement: ")
        if confirm.strip() != "YES":
            sys.exit("Live trading not confirmed. Exiting.")
        engine = tc.Tradex()
        logging.info("[ENGINE] Live Tradex Order Engine active.")

    # Initialize Strategy
    strategy = MovingAverageCrossoverStrategy(symbol=args.symbol, risk_manager=risk_mgr, trader_engine=engine)
    logging.info(f"[STRATEGY] {strategy.name} loaded and active.")

    # Main Market Tick Loop
    cli = tc.Tradex()
    logging.info("[LOOP] Starting live market tick stream evaluation loop...")

    try:
        while not risk_mgr.kill_switch_triggered:
            r = cli.s.get(tc.BASE_URL + tc.EP["mcx_futopt"], params={"token": tc.CRUDE_TOKEN}, timeout=tc.TIMEOUT)
            if r.status_code == 200:
                d = (r.json() or {}).get("data") or {}
                ltp = tc.num(d.get("last_trade_price"))
                if ltp:
                    tick = {
                        "ltp": ltp,
                        "bid": tc.num(d.get("bid_price")),
                        "ask": tc.num(d.get("ask_price")),
                        "volume": d.get("trade_volume"),
                        "open": tc.num(d.get("open_price")),
                        "high": tc.num(d.get("high_price")),
                        "low": tc.num(d.get("low_price")),
                        "close": tc.num(d.get("close_price")),
                        "iso_ist": time.strftime("%H:%M:%S")
                    }
                    strategy.on_tick(tick)

            time.sleep(args.interval)

    except KeyboardInterrupt:
        logging.info("[LOOP] AutoTrader stopped by user (Ctrl+C).")
    finally:
        logging.info("==================================================")
        logging.info("   TRADEX AUTOMATED TRADING ENGINE SHUTDOWN       ")
        if args.mode == "paper":
            logging.info(f"   Final Realized PnL: {engine.realized_pnl:+.2f}")
            logging.info(f"   Total Trades Executed: {len(engine.trade_history)}")
        logging.info("==================================================")

if __name__ == "__main__":
    main()
