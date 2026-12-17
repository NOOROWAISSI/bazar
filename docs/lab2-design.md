# Bazar Lab 2 — Unified design

Distributed Operating Systems · Fall 2026
Sara Abd Aldayem and Noor Owaissi

## Architecture and request flow

The bookstore has five services communicating over HTTP/JSON. Clients contact one non-replicated frontend; its public and callback listeners run in the same process and share one cache. Catalog and Order each have a primary and a backup with separate SQLite databases. The same image and service code run on both replicas.

```text
 Clients -> Frontend / cache -- RR reads --> Catalog Primary --> Catalog Backup
                |     ^                          |
                |     +-- invalidation ----------+
                +-- RR purchases --> Order Primary --> Order Backup (replication)
                |                       ^    |
                +-----------------------|----|------> Order Backup (ingress)
                                        |    |              |
                                        +----|--------------+ forward same ID
                                             +--> Catalog Primary
```

The frontend serves search, book information and purchase routes. In replicated mode, Catalog reads alternate across both replicas; item lookups first consult an in-memory cache containing the book ID, title, price, quantity and topic. Only valid successful item responses are cached. Purchases are never cached or automatically retried. Their ingress alternates between both Order replicas; Order Backup forwards the same request identity to Order Primary, the sole writer, which queries and updates Catalog Primary. Catalog writes synchronize with its backup; Order Primary sends the saved order to its backup before acknowledging success.

## Replication and consistency

Catalog Primary serializes writes and persists an operation ID, requested change and synchronization state. It asks the frontend to invalidate the relevant item before changing the book row, applies the update, replicates it to Catalog Backup, then signals completion. Reusing the same operation ID and payload resumes or returns the original operation; a conflicting payload is rejected. Direct writes to the backup are rejected. The primary blocks later writes while an earlier operation is unresolved.

For a purchase, Order Primary records a request ID and distinct stable Catalog reservation and compensation IDs before decrementing stock. Repeated completed requests with the same ID return the same receipt; the ID cannot be reused for another item. The primary saves an order and its state atomically, then replicates the record. If replication is unconfirmed, the same request can be explicitly resumed after restoring the backup. Ambiguous stock operations require manual reconciliation rather than blind retries. Purchase identity records are held only by the primary, not replicated to Order Backup.

<!-- PAGE BREAK -->

## Cache, guards and deployment

Each invalidation evicts the item, advances its generation once per operation and activates a guard before acknowledgment. Reads during an update return retryable HTTP 503. A response from a Catalog read that crosses a generation change is rejected rather than cached. A cache hit is accepted only after a locked generation and guard check; an invalidation after this acceptance point may overlap response delivery. Completion releases only the matching guard, and repeated callbacks are idempotent. The cache lock is never held while awaiting a backend HTTP request. These guards remain active when cache storage is disabled.

In Docker, public requests use port 5000. An internal-only callback listener on port 5005 has a separate Waitress worker pool in the same frontend process. This prevents public workers waiting for purchases from occupying callback capacity. The internal port is not published to the host; the Compose network is assumed trusted. Both listeners share one cache, generation map and guard map. Order Backup similarly uses a separate internal replication worker pool on port 5006, avoiding a circular wait when its public workers are forwarding purchases to Primary.

| Service | Default port | Storage |
| --- | --- | --- |
| Frontend | 5000; callback 5005 internal | in memory |
| Catalog primary / backup | 5001 / 5003 | separate SQLite volumes |
| Order primary / backup | 5002 / 5004 | separate SQLite volumes |

## Run and verify

Install Docker Desktop, then from the repository:

```text
docker compose -f compose.lab2.yaml -p bazar-lab2 up --build -d --wait
docker compose -f compose.lab2.yaml -p bazar-lab2 ps
python client.py search "distributed systems"
python client.py info 5
python client.py purchase 5
python client.py purchase 5 --request-id EXISTING-REQUEST-ID
```

Run tests in PowerShell with installed dependencies and fresh temporary database paths:

```text
python -m pip install -r requirements.txt
$d = Join-Path $env:TEMP ('bazar-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $d | Out-Null
$env:CATALOG_DATABASE_PATH = Join-Path $d 'catalog.db'
$env:ORDER_DATABASE_PATH = Join-Path $d 'order.db'
$env:CATALOG_ROLE = 'standalone'; $env:ORDER_ROLE = 'standalone'
$env:CATALOG_CACHE_URL = ''
python -B -m unittest discover -s tests -v
```

The CLI generates and displays a purchase request ID; reuse it only for an explicit recovery attempt after inspecting an uncertain outcome. It does not automatically retry. Use a fresh Compose project name for disposable experiments. The four named volumes are project-scoped; `docker compose -f compose.lab2.yaml -p bazar-lab2 down` removes containers and network while retaining volumes. The separate `compose.yaml` retains the Lab 1 configuration. Native startup, environment variables and recovery instructions are in `docs/lab2/sara-final-report.md`.

<!-- PAGE BREAK -->

## Design tradeoffs and recovery

One writer per backend avoids multi-primary conflicts and makes a fixed operation order straightforward. Catalog reads and Order purchase ingress are balanced. Backup forwards purchases to the primary without local execution; the primary deduplicates by request ID and remains the sole writer. This distributes incoming requests, not write execution. The 74-test native regression passed. The Docker concurrency run at a02c343 accepted eight purchases with four entering each replica, matching order records and stock two on both Catalog replicas. Confirm that ingress balancing meets the exact assignment wording.

There is no automatic failover, full resynchronization, or consensus. Both Catalog databases must start with matching data. A frontend restart during an unfinished write loses its in-memory guards: stop traffic, inspect pending operation states, and reconcile replicas before serving reads. Restore failed components and repeat the same Catalog operation ID and payload when the documented Catalog protocol calls for it. For an Order replication-pending record, explicitly repeat the same purchase ID after restoring the backup. Do not blindly repeat uncertain stock operations. Internal endpoints assume a trusted network and are not authenticated. Completed callback-operation identities are kept without a bound, preserving idempotency at the cost of growing memory.

Possible improvements include durable frontend guards and startup reconciliation; a persistent, bounded idempotency ledger with safe retention; explicit health-aware admission and end-to-end deadlines; and a consensus-backed log or equivalent coordinated protocol before enabling multi-writer failover. Such changes require failure and concurrency tests rather than merely rotating purchase destinations.

## Measurements and attribution

The December 17 run after Order ingress balancing used disposable databases and five real native services. All 280 timed requests succeeded. Warm cached lookups averaged 14.888 ms versus 42.340 ms with caching disabled; purchases averaged 199.749 ms and 226.753 ms respectively. Twenty updates averaged 94.833 ms with callbacks versus 65.800 ms without. Ten real update–miss–hit sequences returned fresh replicated data; the first lookup after each update averaged 41.396 ms. These are small sequential local runs, not a capacity study; purchase timing differences are not evidence of a causal cache benefit. See `docs/lab2/measurements/order-balanced-results.md` for the updated summary. The raw CSV is committed as `docs/lab2/measurements/order-balanced-raw.csv`; all 280 individual results and averages have been checked.

Noor implemented Catalog primary/backup synchronization, the Catalog callback sender and operation protocol, the round-robin utility, Catalog tests and write benchmark. Sara implemented Order replication and purchase identities, frontend cache and invalidation receiver, routing integration, read benchmark, five-service deployment and integration verification. Both contributors' existing detailed reports remain available in `docs/lab2/`.
