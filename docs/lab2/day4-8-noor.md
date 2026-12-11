# Lab 2 - Noor: synchronization and integration

December 11, 2026

## Design

Catalog 1 (5001) is the fixed writer, Catalog 2 (5003) is the backup. Order Primary is on 5002, Order Backup on 5004, and the frontend on 5000. Each replica uses its own SQLite file.

The Catalog write lock spans validation, local storage, replication and cache notification. SQLite transactions store each operation ID and its planned or applied values. A repeated ID with the same payload resumes an unfinished operation or returns the original result; a different payload with the same ID returns 409.

The operation's synced column records the following states:
- -1: intent stored; waiting for invalidation before changing stock.
- 0: primary updated; backup acknowledgment pending.
- 2: both replicas updated; frontend completion acknowledgment pending.
- 1: completed.

A different update cannot proceed while an earlier operation is unfinished. Retry the original Catalog request with the same ID and payload after recovering the failed service. Do not automatically retry purchases. Direct writes to Catalog Backup return 403.

## Frontend interface (proposed contract for Sara)

`load_balancer.py` provides `next_catalog()`, `next_order()` and `order_primary()`. The first two alternate between their respective service URLs with separate counters and locks. Configure comma-separated CATALOG_URLS and ORDER_URLS; the first Order URL must be the primary. Route purchases only through order_primary(). Use next_order() only for safe read endpoints if implemented. The existing Order service does not expose a user order-read endpoint.

For cache coordination, set CATALOG_CACHE_URL=http://127.0.0.1:5000 on Catalog Primary only after the frontend implements the following endpoints:

| Endpoint | JSON fields | Required behavior |
| --- | --- | --- |
| POST /invalidate | item_id, operation_id | Mark item as updating, remove cached item, advance generation once per operation, acknowledge HTTP 200 only after the guard is active |
| POST /update-complete | item_id, operation_id | Clear cached item, release matching guard, acknowledge HTTP 200 |

Both callbacks must be idempotent. A repeated start for an active operation must preserve the guard; a repeated completion must not clear another operation's guard. An item query started before invalidation must not be returned or inserted into cache if its generation changed. During the guard, return a retryable 503 for item reads rather than reading a potentially stale replica; use the guard even when cache storage is disabled. Do not hold the frontend cache lock while waiting for HTTP requests to Catalog or Order. Start from matching replicas and do not restart the frontend during an unfinished write without recovering its guard first. The current Catalog does not synchronize reads independently of the frontend guard.

Order must send a stable unique operation_id to PATCH /update/{id} on Catalog Primary; compensation requires its own stable ID. A repeated purchase must also use a stable purchase request ID and be deduplicated by Order. The benchmark sends request_id in the purchase JSON; agree on that field and forward it before measuring deduplicated purchases.

Do not enable the callback or load-balanced reads in the integrated frontend until Sara implements and tests the receiver and guard. With CATALOG_CACHE_URL unset, callbacks are disabled for standalone Catalog tests.

## Verification

From a fresh PowerShell terminal with no Catalog role variables set:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

New tests cover real HTTP Catalog processes with temporary databases, racing for the last copy, concurrent duplicate IDs, simultaneous price and stock changes, cache callback failures and recovery, and round robin selection under threads. Existing Day 3 tests cover replication with test doubles. The complete suite ran locally on December 11, 2026, at commit b86dafe:

```text
Ran 36 tests in 14.657s

OK
```

| Component | Passed |
| --- | ---: |
| Catalog | 3 |
| Catalog replication | 7 |
| Catalog concurrency (real HTTP processes) | 3 |
| Client | 6 |
| Load balancer | 3 |
| Order (existing tests) | 14 |
| Total | 36 |

The real HTTP tests confirmed that only one of eight concurrent reservations succeeds when one copy remains, eight concurrent requests with the same operation ID apply only once, and concurrent price/stock changes leave both replicas identical. Round robin returned 50 selections per URL across 100 concurrent calls. Cache notification failure/recovery tests used test doubles; actual frontend cache integration remains pending. The full five-service purchase path and performance measurements remain to be verified.

## Performance experiments

Use only disposable databases. Start both Catalog replicas with the same fresh data and separate database files, e.g. data/bench_catalog1.db and data/bench_catalog2.db. Do not reuse real order databases for purchases. For each configuration use the same item, counts, starting quantities and warm-up policy.

1. Run direct stock updates in pairs (+1 and -1) with callbacks disabled:
```powershell
.\.venv\Scripts\python.exe bench_write.py --mode update --label no_callback --count 20 --disposable
```
2. Restart both replicas with the same initial test data, enable callbacks on the primary, and run the same experiment with label callback. Keep frontend guard active.
3. With all five services running on disposable databases, run purchases through the frontend once with cache enabled and once disabled, using the same initial stock and fresh Order databases in each run. For the default stock use at most 10 purchases per run, or restock in advance:
```powershell
.\.venv\Scripts\python.exe bench_write.py --mode buy --label cache_on --count 10 --disposable
```
Repeat with label cache_off. Check both Catalog replicas and both Order records after each run. A failed or ambiguous request stops the benchmark; do not retry it automatically.

The script saves raw response status and elapsed milliseconds to .verification/bench_write.csv. Compare averages only for completed runs. The difference between callback and no_callback mean update latencies estimates the overhead of coordination (not pure network time). The difference between cache_on and cache_off mean purchase latencies measures purchase latency under those configurations. Save real measurements for the shared report. No values have been invented.

## Remaining shared integration

Sara owns frontend.py, cache.py and order.py. Integrate the load balancer and callback contract, verify Order operation IDs, and then run five real services and shared tests. This is not yet an end-to-end consistency guarantee: the lab assumes one primary process per service, trusted local HTTP, matching starting data, no automatic failover, and manual recovery of unfinished operations. A crash or frontend restart can require reconciliation. Do not merge into Lab 1 until the combined branch is reviewed.
