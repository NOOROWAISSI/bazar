# Frontend cache and routing

The default is single-service routing using `CATALOG_URL` and `ORDER_URL`, with caching disabled. Set `CACHE_ENABLED=true` to cache successful book-information responses. `GET /cache/stats` reports hits, misses, and hit ratio. Restarting the frontend clears the in-memory cache and counters.

For replicated routing, set `REPLICATED_MODE=true`, `CATALOG_URLS` to the two Catalog URLs, and `ORDER_URLS` with Order Primary first. Configure Catalog Primary's `CATALOG_CACHE_URL` to reach this frontend before enabling replicated reads or caching. The frontend must be a single instance and its callbacks must remain reachable; use matching initial replicas. During an unfinished write, a frontend restart loses its guard and requires reconciliation before serving reads. See `day4-8-noor.md` for the callback and recovery contract. Purchases go only to Order Primary and are never automatically retried.
