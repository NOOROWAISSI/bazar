# Bazar.com — Lab 2

Distributed and Operating Systems · Fall 2026

- Noor Owaissi — 12217844
- Sara Abd Aldayem — 12340856

## Submissions

| Lab | Version | Report |
| --- | --- | --- |
| Lab 1 | [Original three-service implementation](https://github.com/NOOROWAISSI/bazar/tree/lab1-final) | [Lab 1 PDF](https://github.com/NOOROWAISSI/bazar/blob/lab1-final/docs/design.pdf) |
| Lab 2 | Current implementation on `main` | [Lab 2 PDF](docs/lab2-design.pdf) |

Lab 1 is preserved unchanged at commit `3ba3472` in the `lab1-final` branch, including its own README, code, report and tests.

## Lab 2 submission

- [Design report (PDF)](docs/lab2-design.pdf)
- [Design source](docs/lab2-design.md)
- [Final measured results](docs/lab2/measurements/order-balanced-results.md)
- [Final performance chart](docs/lab2/measurements/order-balanced-performance.svg)
- [Raw performance measurements (280 requests)](docs/lab2/measurements/order-balanced-raw.csv)
- [Order load balancing and verification](docs/lab2/order-ingress-balancing.md)
- [Assignment compliance review](docs/lab2/assignment-compliance.md)

The Lab 2 implementation consists of one frontend, two Catalog replicas and two Order replicas. Catalog reads and Order purchase ingress use round robin; the Order backup forwards purchase requests to the primary, which remains the sole writer. Cache invalidation guards and synchronous replication preserve consistency during normal operation.

### Run Lab 2

```powershell
git clone -b main https://github.com/NOOROWAISSI/bazar.git
cd bazar
docker compose -f compose.lab2.yaml -p bazar-lab2 up --build -d --wait
python -m pip install -r requirements.txt
python client.py search "distributed systems"
python client.py info 5
python client.py purchase 5
```

### Verification

Recorded on December 17, 2026: 74/74 native tests, 8/8 concurrent Docker purchases (four entering each Order replica), and 280/280 measured requests. The report and measurement summary explain the scope and limitations. Use fresh disposable databases for tests.

```powershell
$d = Join-Path $env:TEMP ('bazar-tests-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $d | Out-Null
$env:CATALOG_DATABASE_PATH = Join-Path $d 'catalog.db'
$env:ORDER_DATABASE_PATH = Join-Path $d 'order.db'
$env:CATALOG_ROLE = 'standalone'
$env:ORDER_ROLE = 'standalone'
$env:CATALOG_CACHE_URL = ''
python -B -m unittest discover -s tests -v
python verify_docker_concurrency.py
python -B verify_lab2_submission.py
```

The final benchmark overwrites its working raw CSV; preserve any historical samples first. For Lab 1, use the separate archived branch (`git clone -b lab1-final https://github.com/NOOROWAISSI/bazar.git`) and follow its original README. Do not run Lab 1 instructions against the Lab 2 source tree.

