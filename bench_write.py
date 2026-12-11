import argparse
import csv
from pathlib import Path
from statistics import mean
from time import perf_counter
from uuid import uuid4

import requests


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["update", "buy"], required=True)
    parser.add_argument("--label", required=True, help="Experiment configuration")
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--item", type=int, default=1)
    parser.add_argument("--catalog", default="http://127.0.0.1:5001")
    parser.add_argument("--frontend", default="http://127.0.0.1:5000")
    parser.add_argument("--output", default=".verification/bench_write.csv")
    parser.add_argument("--disposable", action="store_true",
                        help="Confirm that the services use disposable test databases")
    args = parser.parse_args()
    if not args.disposable:
        parser.error("Use disposable databases and pass --disposable")
    if args.count < 2 or args.item < 1:
        parser.error("Count must be at least 2 and item must be positive")
    if args.mode == "update" and args.count % 2:
        parser.error("Update count must be even so stock can return to its initial value")

    catalog = args.catalog.rstrip("/")
    frontend = args.frontend.rstrip("/")
    initial = requests.get(f"{catalog}/query/item/{args.item}", timeout=5)
    initial.raise_for_status()
    if args.mode == "buy" and initial.json()["quantity"] < args.count:
        parser.error("Not enough stock for this run; restock the disposable databases first")

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    fields = ["label", "mode", "request", "operation_id", "status", "elapsed_ms"]
    timings = []
    with output.open("a", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        if file.tell() == 0:
            writer.writeheader()
        for number in range(1, args.count + 1):
            operation_id = str(uuid4())
            start = perf_counter()
            try:
                if args.mode == "update":
                    response = requests.patch(
                        f"{catalog}/update/{args.item}",
                        json={"stock_delta": 1 if number % 2 else -1,
                              "operation_id": operation_id},
                        timeout=30,
                    )
                    expected = 200
                else:
                    response = requests.post(
                        f"{frontend}/purchase/{args.item}",
                        json={"request_id": operation_id}, timeout=30,
                    )
                    expected = 201
                status = response.status_code
            except requests.RequestException:
                status = "network_error"
            elapsed = (perf_counter() - start) * 1000
            writer.writerow(dict(label=args.label, mode=args.mode, request=number,
                                 operation_id=operation_id, status=status,
                                 elapsed_ms=round(elapsed, 3)))
            file.flush()
            if status != expected:
                print(f"Stopped at request {number}: {status}. Do not retry automatically.")
                break
            timings.append(elapsed)

    if timings:
        print(f"Successful requests: {len(timings)}/{args.count}")
        print(f"Mean latency: {mean(timings):.3f} ms")
    print(f"Raw measurements: {output}")
    if len(timings) != args.count:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
