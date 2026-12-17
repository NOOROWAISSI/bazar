# Bazar.com — Lab 2

Distributed and Operating Systems · Fall 2026

Noor Owaissi and Sara Abd Aldayem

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
git clone -b lab2-order-balancing https://github.com/NOOROWAISSI/bazar.git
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

The final benchmark overwrites its working raw CSV; preserve any historical samples first. The original Lab 1 instructions are retained below.

---

# Bazar.com

Distributed and Operating Systems - Lab 1

- Noor Owaissi - 12217844
- Sara Abd Aldayem - 12340856

A small bookstore with three services:
- Catalog stores the four books, prices and stock.
- Order handles purchases and saves orders.
- Frontend receives requests and sends them to Catalog or Order.

The services use Flask, HTTP/JSON and SQLite. There is no GUI.

## Run

Install Docker Desktop with Linux containers, then run:

```powershell
git clone https://github.com/NOOROWAISSI/bazar.git
cd bazar
docker compose up --build -d --wait
```

Frontend runs at http://127.0.0.1:5000. To use the client on your computer:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe client.py search "distributed systems"
.\.venv\Scripts\python.exe client.py info 2
.\.venv\Scripts\python.exe client.py purchase 2
```

A purchase buys one copy. If port 5000 is busy, set `$env:FRONTEND_PORT = '5050'` before starting Compose and add `--base-url http://127.0.0.1:5050` before the client command.

## API

| Service | Request |
| --- | --- |
| Frontend | GET /search/<topic> |
| Frontend | GET /info/<id> |
| Frontend | POST /purchase/<id> |
| Catalog | GET /query/topic/<topic> |
| Catalog | GET /query/item/<id> |
| Catalog | PATCH /update/<id> |
| Order | POST /purchase/<id> |

Catalog updates accept `{"stock_delta": 5}` to add stock, `{"stock_delta": -1}` to remove a copy, or `{"price": 45}` to change the price. Catalog and Order are internal to Docker. For example, restock from the Catalog container:

```powershell
docker compose exec catalog python -c "import json,urllib.request; r=urllib.request.Request('http://127.0.0.1:5001/update/2',data=json.dumps({'stock_delta':5}).encode(),method='PATCH',headers={'Content-Type':'application/json'}); print(urllib.request.urlopen(r).read().decode())"
```

A missing book returns 404, insufficient stock returns 409, and invalid update data returns 400.

## Tests and files

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

There are 23 tests. `verify_docker.py` also checks the real services, concurrent purchases and saved data in temporary containers. Detailed test files go into the ignored `.verification` directory.

The [report](docs/design.pdf) explains the design and limitations. [output.txt](docs/output.txt) contains actual client output, sample service logs and test results.

To see logs, run `docker compose logs --no-color`. To stop, run `docker compose down`. Data stays in named volumes. Adding `-v` deletes both databases, so only use it for an intentional reset.

Stock updates are protected against concurrent requests. A crash between reducing stock and saving an order may still need manual checking; the report explains this case.
