# Day 3 - Catalog replication

December 10, 2026

Catalog uses a fixed primary and backup. Both use separate SQLite databases. Start from matching book data.

## Run locally

Backup (terminal 1):

```powershell
$env:CATALOG_PORT = "5003"
$env:CATALOG_DATABASE_PATH = "data/catalog2.db"
$env:CATALOG_ROLE = "backup"
.\.venv\Scripts\python.exe catalog.py
```

Primary (terminal 2):

```powershell
$env:CATALOG_PORT = "5001"
$env:CATALOG_DATABASE_PATH = "data/catalog1.db"
$env:CATALOG_ROLE = "primary"
$env:CATALOG_PEER_URL = "http://127.0.0.1:5003"
.\.venv\Scripts\python.exe catalog.py
```

## Update contract

Send PATCH /update/{id} to port 5001 with stock_delta and/or price, and an operation_id (a UUID is recommended). Keep the same ID and payload when retrying the same operation. A compensation update uses its own ID. Direct writes to the backup return 403. Standalone mode still accepts the old request format.

The primary saves the new values and operation record in one transaction. It sends the resulting price and quantity to POST /internal/replicate/catalog on the backup and returns success only after acknowledgment. Repeated operation IDs with matching payloads return the saved result without applying the update again. A conflicting payload returns 409.

If replication is unconfirmed, the primary returns 503. The update may already be saved on either copy; do not retry a purchase automatically. New writes are blocked until the pending operation is resolved by retrying the same update with the same ID and payload.

## Tests

Run in a separate terminal using default standalone settings:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Five replication tests were added. The full local test suite ran on December 10:

```text
Ran 28 tests in 8.024s

OK
```

All 23 existing tests and five new replication tests passed. The new tests exercise the backup endpoint using separate temporary databases and replace the network send with a test function. ## Live HTTP test

Started Catalog Primary on port 5001 and Catalog Backup on port 5003. Sent PATCH /update/1 with stock_delta -1 and a new UUID. The primary returned HTTP 200 and quantity 9.

Separate GET requests to ports 5001 and 5003 both returned quantity 9 and price 40.0. Resending the original PATCH with the same JSON body returned quantity 9, confirming that the primary did not decrement stock again.

Stock was restored through the primary with stock_delta 1 and a new operation ID. The update returned quantity 10. Subsequent GET requests to both replicas returned quantity 10 and price 40.0, confirming successful restoration.

## Current limits

This step assumes a single primary process, a trusted local network, and initially matching databases. It does not implement automatic failover, full database resynchronization, or cache invalidation. Reads can differ while replication is pending; do not distribute reads until the cache and failure handling are integrated. Order Primary must send operation_id for reservations and compensation. The internal replication endpoint is for the local lab only.
