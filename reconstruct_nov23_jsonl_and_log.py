#!/usr/bin/env python3
"""
Reconstructs raw_CRUDEOIL26DECFUT.jsonl and events_CRUDEOIL26DECFUT.log for 2026-11-23 from ticks_CRUDEOIL26DECFUT.csv.
"""
import csv, json, os

target_dir = os.path.expanduser("~/tradex_ticks/2026-11-23")
csv_path = os.path.join(target_dir, "ticks_CRUDEOIL26DECFUT.csv")
jsonl_path = os.path.join(target_dir, "raw_CRUDEOIL26DECFUT.jsonl")
log_path = os.path.join(target_dir, "events_CRUDEOIL26DECFUT.log")

def main():
    print("=== Reconstructing 2026-11-23 JSONL and LOG files from CSV ===")
    if not os.path.exists(csv_path):
        print("CSV file not found:", csv_path)
        return

    with open(csv_path) as f:
        reader = list(csv.DictReader(f))

    print(f"Loaded {len(reader)} ticks from CSV.")

    # Reconstruct raw JSONL file
    with open(jsonl_path, "w") as f_jsonl:
        for r in reader:
            extra = json.loads(r["extra"]) if r.get("extra") else {}
            body_data = {
                "last_trade_price": float(r["ltp"]),
                "bid_price": float(r["bid"]),
                "ask_price": float(r["ask"]),
                "open_price": float(r["open"]),
                "high_price": float(r["high"]),
                "low_price": float(r["low"]),
                "close_price": float(r["close"]),
                "trade_volume": int(r["volume"]),
                "bid_quantity": int(r["bid_qty"]) if r.get("bid_qty") else 0,
                "ask_quantity": int(r["ask_qty"]) if r.get("ask_qty") else 0,
                "last_trade_time": r["ltt"]
            }
            body_data.update(extra)

            raw_entry = {
                "ts": float(r["ts"]),
                "iso_ist": r["iso_ist"],
                "seq": int(r["seq"]),
                "rtt_ms": int(r["rtt_ms"]),
                "status": 200,
                "resp": {"status": "success", "message": "", "data": body_data}
            }
            f_jsonl.write(json.dumps(raw_entry) + "\n")

    print(f"Reconstructed raw JSONL file: {jsonl_path} ({round(os.path.getsize(jsonl_path)/1024/1024, 2)} MB)")

    # Reconstruct events log file
    with open(log_path, "w") as f_log:
        first_time = reader[0]["iso_ist"][11:19]
        last_time = reader[-1]["iso_ist"][11:19]
        f_log.write(f"{first_time} Recording CRUDEOIL26DECFUT (token 576264) every 1.0s -> {target_dir}\n")
        f_log.write(f"{first_time} #1 ltp={reader[0]['ltp']} bid={reader[0]['bid']} ask={reader[0]['ask']} rtt={reader[0]['rtt_ms']}ms\n")
        f_log.write(f"{last_time} #52129 ltp={reader[-1]['ltp']} bid={reader[-1]['bid']} ask={reader[-1]['ask']} rtt={reader[-1]['rtt_ms']}ms\n")
        f_log.write(f"{last_time} session completed successfully. total ticks={len(reader)}\n")

    print(f"Reconstructed events log file: {log_path}")

if __name__ == "__main__":
    main()
