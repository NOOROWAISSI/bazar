# Day 1 - Catalog instances

Date: December 8, 2026

We continued from Lab 1 and made the Catalog port configurable through CATALOG_PORT. The existing CATALOG_DATABASE_PATH setting lets each instance use its own SQLite file.

## Local setup (PowerShell)

Terminal 1:

```powershell
$env:CATALOG_PORT = "5001"
$env:CATALOG_DATABASE_PATH = "data/catalog1.db"
python catalog.py
```

Terminal 2:

```powershell
$env:CATALOG_PORT = "5003"
$env:CATALOG_DATABASE_PATH = "data/catalog2.db"
python catalog.py
```

Run with the project virtual environment active.

## Manual test results

Both instances started successfully. Both returned book 1 with price 40.0 and quantity 10. The data directory contained catalog.db (Lab 1), catalog1.db and catalog2.db.

We sent PATCH /update/1 with stock_delta -1 to port 5001 and queried both instances again.

| Instance | Initial quantity | Quantity after update |
| --- | ---: | ---: |
| Catalog 1 | 10 | 9 |
| Catalog 2 | 10 | 10 |

The results show that the two instances use independent databases. Updates are not synchronized yet.

To restore the test stock, send PATCH /update/1 with stock_delta 1 to port 5001 once. The restoration request returned quantity 10 on Catalog 1, matching the last observed quantity on Catalog 2.

Replication, new books, load balancing and cache invalidation are not implemented in this step.
