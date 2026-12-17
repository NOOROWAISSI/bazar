# Order ingress balancing

This branch is based on lab2-sara, which already includes lab2-noor. It changes the remaining Order routing issue without merging or modifying either original branch.

- Frontend alternates purchase requests via next_order().
- Backup forwards once to the configured ORDER_PRIMARY_URL with the same request_id. It does not reserve stock, create a purchase identity or insert an order locally.
- Primary remains the sole writer and retains its persistent purchase identity and replication protocol.
- The X-Order-Ingress response header exposes the actual receiving role for successful upstream responses and forwarded errors.
- Docker Backup uses separate public (5004) and internal replication (5006) worker pools in one process. Primary replication goes to 5006, which is not exposed to the host. This removes the circular worker-pool dependency from synchronous forwarding. No automatic failover or write load balancing is introduced.
- Native Flask setup must configure ORDER_PRIMARY_URL on Backup; native replication continues to use 5004, and the public/internal split is a Docker configuration.

## Validation

The prior 66/68-test outputs and performance data describe the earlier implementation. On December 17, 2026, Noor ran the complete native suite on Windows at the Order balancing branch (0a16604): all 74 tests passed in 52.072 seconds. Real five-service tests verified alternating Order ingress, cross-ingress deduplication, primary interruption, replica equality and cache recovery. The initial Docker attempts exposed a missing build-context allowlist entry for order_backup_server.py. After fixing .dockerignore at a02c343, Noor reran the isolated Docker test successfully: eight HTTP 201 responses in 0.609 seconds, four requests entering each Order replica, eight matching order records, stock two on both Catalog replicas, eight completed purchase identities, and HTTP 404 for the public callback route. The script also asserted HTTP 404 for public access to the backup replication endpoint. The later native measurement run at d35b0c7 completed all 280 timed requests without failures. See [updated measurement summary](measurements/order-balanced-results.md). The raw CSV, updated chart and three-page design PDF have been committed. All 280 rows were checked against the reported averages. Run from a fresh terminal with temporary database paths:

```powershell
$d = Join-Path $env:TEMP ('bazar-tests-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $d | Out-Null
$env:CATALOG_DATABASE_PATH = Join-Path $d 'catalog.db'
$env:ORDER_DATABASE_PATH = Join-Path $d 'order.db'
$env:CATALOG_ROLE = 'standalone'
$env:ORDER_ROLE = 'standalone'
$env:CATALOG_CACHE_URL = ''
$env:ORDER_REPLICATION_INTERNAL_ONLY = 'false'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe verify_docker_concurrency.py
.\.venv\Scripts\python.exe -B verify_lab2_submission.py
```

The Docker script creates a disposable cluster and expects eight successful purchases, four entering each role, eight equal order rows and stock two on each Catalog. The native suite also checks cross-ingress deduplication and that Backup does not write if Primary is down. The performance script overwrites the submission raw CSV; preserve prior results if needed, and update the summary, plots, design PDF and final test output after collecting the new results.

This change addresses incoming request distribution, not independent write processing on both replicas. The original assignment PDF was not available in the repository for independent confirmation of the precise wording.
