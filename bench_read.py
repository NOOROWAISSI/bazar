"""Measure frontend reads; cold mode evicts with the real callback protocol."""
import argparse
import csv
import math
import statistics
import time
from pathlib import Path
from uuid import uuid4

import requests


def summarize(values):
    if not values:
        return None
    ordered = sorted(values)
    return {'mean_ms': statistics.mean(values), 'median_ms': statistics.median(values),
            'p95_ms': ordered[math.ceil(.95 * len(ordered)) - 1],
            'min_ms': ordered[0], 'max_ms': ordered[-1]}


def run(base, items, count, mode, timeout, output, label, baseline=None):
    base = base.rstrip('/')
    def stats():
        response = requests.get(base + '/cache/stats', timeout=timeout)
        response.raise_for_status()
        return response.json()
    before_warm = stats()
    if mode == 'warm':
        if not before_warm['enabled']:
            raise ValueError('warm mode requires an enabled cache')
        for item in dict.fromkeys(items):
            response = requests.get(f'{base}/info/{item}', timeout=timeout)
            response.raise_for_status()
    before = stats()
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    values, failures = [], 0
    with output.open('a', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, fieldnames=['label', 'mode', 'request', 'item_id', 'status', 'elapsed_ms'])
        if file.tell() == 0:
            writer.writeheader()
        for index in range(count):
            item = items[index % len(items)]
            if mode == 'cold':
                payload = {'item_id': item, 'operation_id': str(uuid4())}
                for endpoint in ('invalidate', 'update-complete'):
                    result = requests.post(f'{base}/{endpoint}', json=payload, timeout=timeout)
                    result.raise_for_status()
            start = time.perf_counter()
            try:
                response = requests.get(f'{base}/info/{item}', timeout=timeout)
                status = response.status_code
            except requests.RequestException:
                status = 'network_error'
            elapsed = (time.perf_counter() - start) * 1000
            writer.writerow(dict(label=label, mode=mode, request=index + 1, item_id=item,
                                 status=status, elapsed_ms=f'{elapsed:.6f}'))
            file.flush()
            if status == 200:
                values.append(elapsed)
            else:
                failures += 1
    after = stats()
    hits, misses = after['hits'] - before['hits'], after['misses'] - before['misses']
    result = {'label': label, 'mode': mode, 'enabled': before['enabled'], 'successful': len(values),
              'failed': failures, 'hits': hits, 'misses': misses,
              'hit_ratio': hits / (hits + misses) if hits + misses else 0.0,
              'latency': summarize(values)}
    if baseline is not None and values and result['latency']['mean_ms'] > 0:
        result['speedup'] = baseline / result['latency']['mean_ms']
        result['latency_reduction_percent'] = 100 * (1 - result['latency']['mean_ms'] / baseline)
    return result


def main():
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frontend', default='http://127.0.0.1:5000')
    parser.add_argument('--items', default='1', help='Comma-separated positive book IDs')
    parser.add_argument('--count', type=int, default=100)
    parser.add_argument('--mode', choices=('cold', 'warm'), required=True)
    parser.add_argument('--label', required=True)
    parser.add_argument('--timeout', type=float, default=10)
    parser.add_argument('--output', default='.verification/bench_read.csv')
    parser.add_argument('--baseline-mean', type=float)
    args = parser.parse_args()
    try:
        items = [int(part) for part in args.items.split(',')]
        if not items or min(items) < 1 or args.count < 1 or not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError()
        if args.baseline_mean is not None and (not math.isfinite(args.baseline_mean) or args.baseline_mean <= 0):
            raise ValueError()
    except ValueError:
        parser.error('items, count, timeout and baseline must be positive')
    result = run(args.frontend, items, args.count, args.mode, args.timeout, args.output, args.label, args.baseline_mean)
    print(json.dumps(result, indent=2))
    if result['failed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
