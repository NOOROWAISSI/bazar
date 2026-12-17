# Lab 2 assignment compliance review

This matrix uses the relevant requirements supplied by the user after reviewing `Lab2-v2.pdf` outside the repository. The assignment itself is not in the repository, so the matrix is not an independent review of its full text.

| Supplied requirement | Evidence and assessment |
| --- | --- |
| Add three named books | Catalog seeds IDs 5–7 as “How to finish Project 3 on time”, “Why theory classes are so hard.” and “Spring in the Pioneer Valley”. [Actual searches and lookups](output/native-experiments.txt) returned those titles. Confirm exact assignment punctuation against the original PDF. |
| Two Catalog and two Order replicas; replicated code and database files | Met for normal operation: the same service images run independently with four separate persistent database volumes; primaries synchronize operations or order records to backups. No automatic full database file copy, resynchronization, or failover is implemented. |
| One non-replicated frontend | Met: the Docker deployment has one frontend process. Its public and internal callback listeners share one in-memory cache and are not separate frontend replicas. |
| Frontend load balancing among replicas | **Implemented and verified for incoming requests.** Catalog reads and Order purchase ingress alternate across their respective replicas. Order Backup forwards the original request ID to Order Primary, which remains the sole writer. This distributes incoming requests, not write execution. The 74-test native suite passed, and the Docker run at a02c343 accepted all eight concurrent purchases with four entering each replica, eight matching order records and stock two on both Catalog replicas. Confirm against the original assignment whether ingress balancing is sufficient. |
| Cache book lookups with ID, stock, cost; check before forwarding | Met for book-information queries: cache holds the complete validated response and is checked before Catalog. Cache storage is unbounded. |
| Do not cache writes | Met: only successful item-information responses are stored. |
| Backend-pushed invalidation before database writes | Met for replicated Catalog writes when callbacks are configured: Catalog persists operation intent, then obtains frontend invalidation acknowledgment before changing the book row. The prior intent insert is itself a database write. Standalone mode may run with callbacks disabled. |
| Synchronize writes across replicas | Met for normal primary operation with acknowledgment and recovery states; failures can leave pending work requiring manual recovery. |
| REST communication | Met: frontend, Catalog and Order use HTTP/JSON endpoints. |
| Optional Docker packaging | Met: `compose.lab2.yaml` provides five services; [Docker output](output/docker-concurrency.txt) records the isolated concurrent regression. |
| Average query and buy response times with and without caching | Measured again after Order ingress balancing: all 280 timed requests succeeded; see [updated summary](measurements/order-balanced-results.md). The [new raw CSV](measurements/order-balanced-raw.csv) is committed and verified. |
| Cache consistency, coordination overhead, subsequent miss | Ten real update–miss–hit cycles succeeded; see the updated summary. The [new raw CSV](measurements/order-balanced-raw.csv) is committed and verified. |
| Tables, plots and program output | See the updated measurement summary and [updated plot](measurements/order-balanced-performance.svg). Earlier [actual output](output/) remains available; the [new raw CSV](measurements/order-balanced-raw.csv) is committed and verified. |
| Separate two-to-three-page design document | See [unified design](../lab2-design.pdf) and its [source](../lab2-design.md). |

The project assumes one primary per service, matching initial Catalog data, a trusted network and a single frontend. It does not implement automatic failover, full resynchronization, or replicated Order purchase identities. A frontend restart during an unfinished write requires manual reconciliation. Automatic failover, bounded cache size and full resynchronization were not among the explicit requirements supplied by the user.
