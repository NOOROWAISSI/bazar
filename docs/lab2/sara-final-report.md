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

In replicated mode the frontend rotates Catalog reads and Order purchase ingress with Noor's thread-safe round robin selectors. Backup forwards purchases to Primary with the original request ID; only Primary executes writes. Order Primary reads and writes Catalog Primary. Catalog Primary persists operation identity, coordinates frontend invalidation, updates and replicates to Catalog Backup, and reports completion to the frontend. Order Primary persists the purchase request ID plus separate reservation and compensation operation IDs before changing stock; it persists the order and waits for backup acknowledgment before returning success. Repeated completed purchases with the same request ID return the same receipt on the primary, and conflicting item IDs are rejected. Order Backup stores replicated order records, not purchase identity state; when configured with ORDER_PRIMARY_URL it accepts and forwards purchases without executing writes locally.

The frontend cache stores defensive copies of valid successful book information responses. `/cache/stats` exposes enabled state, hits, misses, and hit ratio. `/invalidate` marks an item guarded, evicts it and advances its generation; `/update-complete` releases the matching operation guard. Callbacks are idempotent. Reads during a guard and in-flight responses crossing a generation change receive retryable 503 responses. Guards remain active when cache storage is disabled. No cache lock is held across network requests. Topic searches are not cached. Purchases are never automatically retried.

For a cached hit, the locked generation recheck is its logical acceptance point. For a miss, the locked generation check and conditional store are the acceptance point. An invalidation before that point causes a retryable 503; an invalidation after acceptance can overlap response delivery. This does not promise that invalidation cannot occur after a read is accepted.

## Docker startup

Install Docker Desktop and from the repository run:

```powershell
docker compose -f compose.lab2.yaml -p bazar-lab2 up --build -d --wait
docker compose -f compose.lab2.yaml -p bazar-lab2 ps
```

This separate configuration uses four project-scoped named volumes and binds the five ports to loopback. Set `CATALOG_PRIMARY_PORT`, `CATALOG_BACKUP_PORT`, `ORDER_PRIMARY_PORT`, `ORDER_BACKUP_PORT`, or `FRONTEND_PORT` to change host ports. Use a fresh project name for disposable experiments; do not point tests at existing databases. `docker compose -f compose.lab2.yaml -p bazar-lab2 down` stops and removes the containers and network while preserving volumes. The original `compose.yaml` remains the three-service Lab 1 configuration.

The Docker frontend runs public Waitress on 5000 and an independent callback Waitress pool on internal-only port 5005, in the same process and sharing one cache and guard state. Catalog uses the internal listener; the public listener does not expose callback routes when `CALLBACK_INTERNAL_ONLY=true`. The internal listener is unauthenticated and assumes a trusted Compose network. The health check probes both listeners. The updated Order Backup has public ingress on 5004 and an internal replication listener on 5006, with separate worker pools. The primary sends replication to the internal port; it is not published on the host.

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
$env:ORDER_PRIMARY_URL='http://127.0.0.1:5002'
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

All recorded results below precede the Order ingress-balancing change. Rerun the updated test suite, Docker concurrency verification and submission measurements on the new branch before claiming final results.

The recorded full Python unittest suite passed 66 tests in 57.172 seconds, including five real native service processes with disposable databases. After the CLI identity change, a separate full run passed 68 tests in 50.973 seconds on December 17, 2026. The integration test covers seven-book search, routing and caching, invalidation and delayed reads, duplicate requests, stock and Order replication, oversell prevention, and explicit recovery after an Order backup interruption. The timeout regression delayed the actual invalidation and Catalog backup response handlers by 2.7 seconds each and completed a purchase in over five seconds with matching replicas. Existing tests verify conservative unknown-outcome handling for a Catalog timeout. The deterministic cache-hit race test rejects a response invalidated before acceptance.

The isolated Docker Waitress regression `python verify_docker_concurrency.py` was rerun after all three fixes: eight simultaneous purchases returned 201 in 2.265 seconds, both Catalogs held two copies, both Order databases held eight identical orders, all purchase states were completed, and the public callback route returned 404. The test creates and removes only its unique disposable Compose project. The [measurement report](measurements/results.md) records both the original and reliability rerun, including their distinct setups. Results are local and not a general performance guarantee.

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

Order bounds its purchase lock wait to 10 seconds and reports when a purchase was not started. Catalog callback and backup calls have five-second socket timeouts; Order's Catalog timeout is 45 seconds, its Order-backup timeout is eight seconds, the frontend purchase timeout is 180 seconds, and the CLI purchase timeout is 190 seconds. These are not total end-to-end deadlines: database locks, worker queues and network behavior can extend or shorten observed completion. The CLI sends a generated request ID and displays it on uncertain outcomes; `purchase ITEM --request-id ID` explicitly reuses it after reconciliation. There are no automatic purchase retries. Genuine uncertain outcomes still require manual reconciliation. The frontend retains completed callback operation IDs in memory without a bound to maintain idempotency; this grows with writes and needs a safe retention design for long-running deployments.

The original Lab 2 assignment is not in this repository, so complete assignment compliance cannot be verified from these documents.

If a backup or callback fails, restore its availability and inspect primary and backup database states, logs, and the stored operation/request IDs. Catalog records unsynchronized operations; its documented recovery repeats the same Catalog operation ID and payload after the failure is resolved. For an Order `replication_pending` record, restoring the backup and explicitly repeating the same purchase request ID can complete replication without another stock decrement. A `started` or `compensating` purchase, or an ambiguous Catalog response, may require manual reconciliation; do not blindly resubmit a purchase or invent a new ID. Preserve evidence and verify both Catalog inventories and both Order records before resuming traffic. Purchase identity state is primary-only, so promotion of the backup does not preserve deduplication guarantees.
