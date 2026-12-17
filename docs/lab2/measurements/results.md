# Lab 2 measurements — December 17, 2026

These are one local run on Windows, Python 3.13, with five independent native Flask service processes and loopback HTTP. They are illustrative, not a capacity study. Each configuration used freshly seeded disposable SQLite databases. The four database files were distinct; no real project database was used. The callbacks and guards remained enabled for both cache configurations. Runs were sequential rather than randomized, and include OS scheduling and HTTP overhead.

The original results below were recorded at implementation `fd95280`, before the final reliability changes; the original raw files are preserved.

Read runs used `bench_read.py`, item sequence 1–7 repeated, 100 timed requests per configuration and a 10-second timeout. In both disabled and enabled cold runs, each timed request was preceded by an untimed matching invalidation/completion callback pair, forcing a miss without changing inventory. The warm run primed all seven entries outside the measured sample. Cache counts are differences in the actual frontend counters around the measured interval. p95 uses the nearest-rank method. No measured reads failed.

| Configuration | Hits/misses | Mean ms | Median ms | p95 ms | Min ms | Max ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Disabled | 0/100 | 21.927 | 21.160 | 43.921 | 7.041 | 53.127 |
| Enabled, cold | 0/100 | 21.940 | 20.704 | 37.594 | 6.861 | 40.468 |
| Enabled, warm | 100/0 | 14.103 | 14.995 | 28.577 | 2.701 | 37.184 |

Relative to the disabled mean, warm reads were 1.555× as fast, a 35.681% mean latency reduction. Cold reads were 0.999× as fast, a 0.062% increase in mean latency. The eviction callbacks are outside read timing, so these numbers do not include the cost of producing a cold state.

`bench_write.py` used separate freshly seeded clusters for each configuration. Updates alternated +1 and −1 on item 1, 20 requests each; cache storage was disabled for both, and Catalog callbacks were disabled in the first run and enabled in the second. Purchases used ten distinct request IDs for item 1, with ten copies initially available in both replicas, and fresh Order databases. Both purchase configurations kept callbacks active. All operations succeeded; no purchase was automatically retried.

| Experiment | Successful | Mean ms |
| --- | ---: | ---: |
| Update, no callbacks | 20/20 | 93.347 |
| Update, callbacks | 20/20 | 120.683 |
| Purchase, cache disabled | 10/10 | 207.789 |
| Purchase, cache enabled | 10/10 | 219.714 |

The observed callback update difference was +27.336 ms; the purchase difference was +11.925 ms with cache enabled. These are differences between small sequential runs, not isolated causal estimates. Purchase requests do not read through the frontend cache.

The Docker smoke test used a separate freshly created Compose project and four isolated volumes. All five containers became healthy. A repeated info request produced a hit; a purchase and repeat with the same request ID both returned 201 and the same receipt; quantity changed from 10 to 9 once on both Catalogs; the subsequent info request missed and returned 9. The project's disposable containers and volumes were removed after the test. This Docker smoke test was functional, not a timing measurement.

Raw data: [read.csv](read.csv), [write.csv](write.csv), [summary.json](summary.json), and [docker-smoke.json](docker-smoke.json). The CSVs retain every response status and elapsed time. For a comparable read run, start five services with disposable matching databases and the required callbacks, then run `python bench_read.py --frontend http://127.0.0.1:5000 --items 1,2,3,4,5,6,7 --count 100 --mode cold --label disabled --output read.csv` with `CACHE_ENABLED=false`; repeat on a fresh cluster with caching enabled and label `cold`, then use `--mode warm --label warm`. Pass `--baseline-mean` with the measured disabled mean to calculate comparisons. Use `bench_write.py --help` and its required `--disposable` flag for write runs.

## Reliability-change read rerun

At implementation `e8e7d00`, the affected warm path was measured again with five native Flask processes and the integration harness's two Catalog read proxies. Both configurations used item IDs 1–7 repeated and 100 successful reads, with no failures. Warm: 100 hits, mean 19.856 ms, median 18.746 ms, p95 41.355 ms. Disabled: 100 misses, mean 36.675 ms, median 36.116 ms, p95 62.633 ms. The warm run ran first, then the frontend restarted with caching disabled; the database remained unchanged. The disabled requests used untimed callback evictions. These runs include the proxy overhead on misses and are not directly comparable to the original direct native measurements above. Raw results are in [reliability-read.csv](reliability-read.csv) and [reliability-read-summary.json](reliability-read-summary.json).

The cold-mode benchmark calls the public callback routes and therefore works with the documented native configuration. In the hardened Docker configuration callbacks are internal-only, so cold mode cannot be run from the host against the public frontend without a separate trusted test setup; do not expose the internal listener merely for production benchmarking.
