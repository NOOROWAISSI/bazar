# Lab 2 implementation and verification

## Contributions

Sara's work covers independent Order instances, primary-to-backup Order replication, persistent purchase identities and Order consistency handling, stable Catalog reservation and compensation IDs, the frontend book cache and guarded callbacks, frontend routing and request-ID forwarding, integration with Noor's load balancer, five-service Docker configuration, five-process integration tests, and the read benchmark and measurements. Noor's work includes the Catalog primary/backup replication and persisted operation protocol, callback sender and synchronization, the load balancer module, Catalog concurrency and replication tests, the write benchmark, and her Lab 2 documentation. Sara integrated those interfaces; the existing Noor documents remain the authority for their original implementation and limitations.

## Architecture and routing

| Service | Default port | Storage and role |
| --- | ---: | --- |
| Frontend | 5000 | In-memory cache, generation counters, operation guards |
| Catalog Primary | 5001 | Own SQLite database; handles writes and sends callbacks |
| Catalog Backup | 5003 | Separate SQLite database; receives replicated operations |
| Order Primary | 5002 | Own SQLite database; handles purchases |
| Order Backup | 5004 | Separate SQLite database; receives replicated order records |

In replicated mode the frontend rotates Catalog reads with Noor's thread-safe round robin selector and sends purchases only to the first Order URL. Order Primary reads and writes Catalog Primary. Catalog Primary persists operation identity, coordinates frontend invalidation, updates and replicates to Catalog Backup, and reports completion to the frontend. Order Primary persists the purchase request ID plus separate reservation and compensation operation IDs before changing stock; it persists the order and waits for backup acknowledgment before returning success. Repeated completed purchases with the same request ID return the same receipt on the primary, and conflicting item IDs are rejected. Order Backup stores order records, not purchase identity state; it rejects direct purchases.

The frontend cache stores defensive copies of valid successful book information responses. `/cache/stats` exposes enabled state, hits, misses, and hit ratio. `/invalidate` marks an item guarded, evicts it and advances its generation; `/update-complete` releases the matching operation guard. Callbacks are idempotent. Reads during a guard and in-flight responses crossing a generation change receive retryable 503 responses. Guards remain active when cache storage is disabled. No cache lock is held across network requests. Topic searches are not cached. Purchases are never automatically retried.

## Docker startup

Install Docker Desktop and from the repository run:

```powershell
docker compose -f compose.lab2.yaml -p bazar-lab2 up --build -d --wait
docker compose -f compose.lab2.yaml -p bazar-lab2 ps
```

This separate configuration uses four project-scoped named volumes and binds the five ports to loopback. Set `CATALOG_PRIMARY_PORT`, `CATALOG_BACKUP_PORT`, `ORDER_PRIMARY_PORT`, `ORDER_BACKUP_PORT`, or `FRONTEND_PORT` to change host ports. Use a fresh project name for disposable experiments; do not point tests at existing databases. `docker compose -f compose.lab2.yaml -p bazar-lab2 down` stops and removes the containers and network while preserving volumes. The original `compose.yaml` remains the three-service Lab 1 configuration.

## Native startup

Install `requirements.txt`, create a fresh disposable directory, and start each command below in its own PowerShell terminal from the repository. Set `$d` in each terminal to the same newly created absolute directory. Start the two backups first, then the two primaries, then the frontend. Each database filename is distinct. These commands use the installed Python executable; ensure the ports are free.

```powershell
# Catalog backup
$env:CATALOG_ROLE='backup'; $env:CATALOG_PORT='5003'; $env:CATALOG_DATABASE_PATH="$d/catalog-backup.db"
& 'C:\Users\user\AppData\Local\Programs\Python\Python313\python.exe' catalog.py

# Catalog primary, separate terminal
$env:CATALOG_ROLE='primary'; $env:CATALOG_PORT='5001'; $env:CATALOG_DATABASE_PATH="$d/catalog-primary.db"
$env:CATALOG_PEER_URL='http://127.0.0.1:5003'; $env:CATALOG_CACHE_URL='http://127.0.0.1:5000'
& 'C:\Users\user\AppData\Local\Programs\Python\Python313\python.exe' catalog.py

# Order backup, separate terminal
$env:ORDER_ROLE='backup'; $env:ORDER_PORT='5004'; $env:ORDER_DATABASE_PATH="$d/order-backup.db"
& 'C:\Users\user\AppData\Local\Programs\Python\Python313\python.exe' order.py

# Order primary, separate terminal
$env:ORDER_ROLE='primary'; $env:ORDER_PORT='5002'; $env:ORDER_DATABASE_PATH="$d/order-primary.db"
$env:ORDER_PEER_URL='http://127.0.0.1:5004'; $env:CATALOG_URL='http://127.0.0.1:5001'
& 'C:\Users\user\AppData\Local\Programs\Python\Python313\python.exe' order.py

# Frontend, separate terminal
$env:REPLICATED_MODE='true'; $env:CACHE_ENABLED='true'
$env:CATALOG_URLS='http://127.0.0.1:5001,http://127.0.0.1:5003'
$env:ORDER_URLS='http://127.0.0.1:5002,http://127.0.0.1:5004'
& 'C:\Users\user\AppData\Local\Programs\Python\Python313\python.exe' frontend.py
```

`CATALOG_DATABASE_PATH`, `ORDER_DATABASE_PATH`, `CATALOG_ROLE`, `ORDER_ROLE`, `CATALOG_PEER_URL`, `ORDER_PEER_URL`, `CATALOG_CACHE_URL`, `CATALOG_URL`, `CATALOG_URLS`, `ORDER_URLS`, `CATALOG_PORT`, `ORDER_PORT`, `REPLICATED_MODE`, and `CACHE_ENABLED` configure these paths. `ORDER_URL` and `CATALOG_URL` remain available for standalone frontend mode. Cache storage defaults off and replicated routing defaults off. Enable callbacks before relying on replicated reads or caching; do not send writes until the frontend is ready. Native Flask servers are for local lab use.

## Verification and measurements

The final full Python unittest suite passed 63 tests in 27.643 seconds, including five real native service processes with disposable databases. The integration test covers seven-book search, routing and caching, invalidation and delayed reads, duplicate requests, stock and Order replication, oversell prevention, and explicit recovery after an Order backup interruption. A separate Docker smoke test verified the cached read and purchase path. The [measurement report](measurements/results.md) records the actual run, methodology, failures, and raw CSV links. In that run 100 warm reads averaged 14.103 ms versus 21.927 ms with cache disabled; results are local and not a general performance guarantee.

Run tests with disposable default database paths, for example from a fresh PowerShell terminal:

```powershell
$testDir=Join-Path $env:TEMP ('bazar-tests-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $testDir | Out-Null
$env:CATALOG_DATABASE_PATH=Join-Path $testDir 'catalog.db'
$env:ORDER_DATABASE_PATH=Join-Path $testDir 'orders.db'
$env:CATALOG_ROLE='standalone'; $env:ORDER_ROLE='standalone'; $env:CATALOG_CACHE_URL=''
& 'C:\Users\user\AppData\Local\Programs\Python\Python313\python.exe' -B -m unittest discover -s tests -v
```

Choose fresh unused temporary filenames for each run; tests use their own temporary databases for service scenarios.

## Recovery and limitations

The design assumes one primary process per service, matching initial Catalog data, a trusted local network, and one frontend instance. It has no automatic failover, full resynchronization, or distributed consensus. The frontend's cache and guards are in memory. A frontend restart during an unfinished write loses its guard: stop client traffic, inspect and reconcile any pending Catalog and Order operations before allowing reads again. Do not assume that restarting the frontend reconstructs a guard.

If a backup or callback fails, restore its availability and inspect primary and backup database states, logs, and the stored operation/request IDs. Catalog records unsynchronized operations; its documented recovery repeats the same Catalog operation ID and payload after the failure is resolved. For an Order `replication_pending` record, restoring the backup and explicitly repeating the same purchase request ID can complete replication without another stock decrement. A `started` or `compensating` purchase, or an ambiguous Catalog response, may require manual reconciliation; do not blindly resubmit a purchase or invent a new ID. Preserve evidence and verify both Catalog inventories and both Order records before resuming traffic. Purchase identity state is primary-only, so promotion of the backup does not preserve deduplication guarantees.
