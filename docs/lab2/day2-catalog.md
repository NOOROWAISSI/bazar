# Day 2 - Adding books

Date: December 9, 2026

Added three books (IDs 5, 6 and 7) to the existing BOOKS list in catalog.py. The existing INSERT OR IGNORE statement inserts missing books without replacing existing rows.

## Manual tests

Started Catalog 1 on port 5001 and Catalog 2 on port 5003 using the existing separate databases.

| Book ID | Price | Catalog 1 quantity | Catalog 2 quantity |
| --- | ---: | ---: | ---: |
| 1 | 40 | 10 | 10 |
| 2 | 50 | 10 | 10 |
| 3 | 35 | 10 | 10 |
| 4 | 25 | 10 | 10 |
| 5 | 30 | 10 | 10 |
| 6 | 35 | 10 | 10 |
| 7 | 25 | 10 | 10 |

All 14 item queries returned HTTP 200. The two copies returned matching book details. Existing books retained their observed prices and quantities.

Topic search results:
- Catalog 1, distributed systems: 1, 2, 5.
- Catalog 2, undergraduate school: 3, 4, 6, 7.

## Regression tests

Command: `python -m unittest discover -s tests -v`

```text
Ran 23 tests in 7.870s

OK
```

All existing tests passed. The Catalog tests include a check that reinitialization does not restore depleted stock.

The new books' prices, quantities and topics are initial choices. Confirm the titles against the course handout and agree on the data with the team. Replication and load balancing are not implemented yet.
