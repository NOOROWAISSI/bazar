# Order-balanced implementation — final measurement summary

Measured by Noor on December 17, 2026, on Windows, at commit d35b0c7. The native experiment harness launched five services with separate temporary SQLite databases. All 280 timed requests succeeded. These averages, rounded to three decimal places, were independently recalculated from the [280 original per-request measurements](order-balanced-raw.csv) uploaded at commit 14c8382. Every HTTP status matches its expected success code. The earlier submission CSV and plot in this directory describe the previous implementation, not this run.

| Experiment | Success / attempts | Mean (ms) |
| --- | ---: | ---: |
| Information query, cache disabled | 100/100 | 42.340 |
| Information query, cache enabled (warm) | 100/100 | 14.888 |
| Purchase, cache disabled | 10/10 | 226.753 |
| Purchase, cache enabled | 10/10 | 199.749 |
| Catalog update, callbacks disabled | 20/20 | 65.800 |
| Catalog update, callbacks enabled | 20/20 | 94.833 |
| Consistency-cycle update | 10/10 | 85.442 |
| First lookup after update | 10/10 | 41.396 |

Warm queries reduced mean latency by 64.84% (2.84x speedup). With caching enabled, 100 timed lookups hit; seven initial priming misses gave an overall hit ratio of 100/107 (93.46%). With caching disabled, all 107 lookups missed. Purchases averaged 27.004 ms less in the enabled run; purchase processing does not use the frontend cache, so the sequential experiment does not establish causation. Callback-enabled updates averaged 29.033 ms more than the no-callback baseline, including network coordination and scheduling variation.

Both purchase runs finished with zero stock and ten matching orders. All ten update/miss/hit cycles passed with matching Catalog replicas and alternating prices 40 and 41. Searches returned seven books, and IDs 5, 6 and 7 returned HTTP 200 with their expected titles.

## Functional verification (separate from timing)

- Native regression at 0a16604: 74/74 tests, 52.072 seconds.
- Docker regression at a02c343: 8/8 purchases (HTTP 201), 0.609 seconds total, 4 primary ingress and 4 backup ingress, 8 matching order rows, stock 2 on each Catalog, 8 completed purchase identities, public callback HTTP 404. The script also checked that public backup replication is inaccessible.
- Primary remains the sole writer. The result proves distribution of incoming purchase requests, not independent execution or failover.

[Updated performance chart](order-balanced-performance.svg) and [final design PDF](../../lab2-design.pdf) are committed. The [raw samples](order-balanced-raw.csv) are committed and verified. No individual timings have been reconstructed from averages.
