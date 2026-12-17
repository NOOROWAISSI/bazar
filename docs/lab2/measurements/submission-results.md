# Previous implementation: required experiments (historical)

For measurements after Order ingress balancing, see [the updated results](order-balanced-results.md). The raw CSV and plot linked below are historical until the new files are uploaded.

Run on December 17, 2026 against implementation `e6dedc1`, using the installed Python 3.13 on Windows and five native Flask processes. Every cluster used fresh temporary SQLite files and random loopback ports; the integration harness uses two local read proxies between the frontend and Catalogs. Runs were sequential, not randomized. They are small local samples and are not a production capacity study. The earlier results and implementation labels remain in [results.md](results.md).

The repeatable command is `python -B verify_lab2_submission.py` from the repository. It creates and cleans up its own service processes and databases, overwrites `submission-raw.csv`, and prints the actual execution trace. Its assertions stop the run on a failed request; the CSV retains statuses for requests made before a failure. This recorded run completed with zero failures. [Actual output](../output/native-experiments.txt) includes startup/readiness, searches, exact new-book responses, purchases, replica checks and each consistency cycle.

| Experiment | Successful / attempted | Mean latency |
| --- | ---: | ---: |
| Information query, cache disabled | 100 / 100 | 36.870 ms |
| Information query, cache enabled and warm | 100 / 100 | 13.085 ms |
| Purchase, cache disabled | 10 / 10 | 200.029 ms |
| Purchase, cache enabled | 10 / 10 | 245.555 ms |
| Catalog update, callbacks disabled | 20 / 20 | 85.574 ms |
| Catalog update, callbacks enabled | 20 / 20 | 108.539 ms |
| Real consistency-cycle update | 10 / 10 | 128.746 ms |
| First lookup after that real update | 10 / 10 | 36.278 ms |

Both query configurations primed the same seven IDs and measured the same 100-ID sequence; enabled requests were 100 cache hits while disabled requests were misses. Average warm query latency was about 2.818 times faster in this run. Each purchase run started from ten copies and fresh Order databases; both finished with zero copies and ten matching replicated orders. The purchase result is not evidence that the cache caused the observed difference: purchase processing does not read the frontend cache, the runs were small and sequential, and no causal isolation was performed.

The update comparison used fresh matching replicas and alternating +1/−1 changes. The observed callback-enabled mean was 22.965 ms greater; this is the difference in whole update latency, not a direct measurement of callback CPU time. Callback and replica network coordination, scheduling and run variation are included. Cache storage was disabled in both update runs, and the disabled-callback run intentionally had no frontend invalidation; that run is only a baseline on disposable data.

For each of ten consistency cycles, the test populated the cache, verified a subsequent hit by counter delta, performed a real price update through Catalog Primary, compared both Catalog responses, timed the first frontend lookup and checked that the miss counter advanced and the response matched the replicas, then checked another lookup was a hit. All statuses and values passed. The price alternated between 40 and 41; the first update set 40, its initial value, and still exercised the write protocol. The first-miss timing includes frontend-to-proxy-to-Catalog round trips and excludes the preceding update.

![Measured mean response times](submission-performance.png)

[Raw individual statuses and elapsed times](submission-raw.csv) accompany this table. [Docker concurrency output](../output/docker-concurrency.txt) is a separate functional verification, not part of these timings. It shows eight successful concurrent requests, equal order counts and stock on both replicas, and no unresolved purchase state. [Final suite output](../output/final-tests.txt) records the independent full regression run.
