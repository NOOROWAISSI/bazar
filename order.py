"""Order service with persistent SQLite storage."""

import logging
import math
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import requests
from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException


DATABASE_PATH = Path(
    os.environ.get(
        "ORDER_DATABASE_PATH",
        Path(__file__).resolve().parent / "data" / "orders.db",
    )
)
CATALOG_URL = os.environ.get("CATALOG_URL", "http://127.0.0.1:5001").rstrip("/")
CATALOG_TIMEOUT = (3.05, 45)
ORDER_REPLICATION_TIMEOUT = (3.05, 8)
PURCHASE_QUEUE_TIMEOUT = 10
ORDER_ROLE = os.environ.get("ORDER_ROLE", "standalone")
ORDER_PEER_URL = os.environ.get("ORDER_PEER_URL", "").rstrip("/")
ORDER_PRIMARY_URL = os.environ.get("ORDER_PRIMARY_URL", "").rstrip("/")
ORDER_FORWARD_TIMEOUT = (3.05, 175)
PURCHASE_LOCK = threading.Lock()

if ORDER_ROLE not in ("standalone", "primary", "backup"):
    raise ValueError("Invalid ORDER_ROLE")

if ORDER_ROLE == "primary" and not ORDER_PEER_URL:
    raise ValueError("Primary requires ORDER_PEER_URL")


app = Flask(__name__)
replication_app = Flask("order_replication")
app.logger.setLevel(logging.INFO)


@app.errorhandler(HTTPException)
def json_error(error):
    return jsonify(error=error.description), error.code


@app.after_request
def log_request(response):
    app.logger.info("%s %s -> %s", request.method, request.path, response.status_code)
    if request.endpoint == "purchase":
        response.headers["X-Order-Ingress"] = ORDER_ROLE
    return response


def initialize_database():
    """Create the orders database and table when they do not exist."""
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    price REAL NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)


            connection.execute("""
                CREATE TABLE IF NOT EXISTS purchase_requests (
                    request_id TEXT PRIMARY KEY, item_id INTEGER NOT NULL,
                    operation_id TEXT NOT NULL UNIQUE, compensation_id TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL, order_id INTEGER, error TEXT, status INTEGER
                )
            """)
@app.get("/health")
def health():
    return jsonify(status="ok")


def replicate_order():
    if ORDER_ROLE != "backup":
        return jsonify(error="Replication requires backup role"), 403

    record = request.get_json(silent=True)
    fields = ("id", "item_id", "title", "price", "created_at")

    if not isinstance(record, dict) or set(record) != set(fields):
        return jsonify(error="Invalid order record"), 400

    if (
        type(record["id"]) is not int
        or record["id"] <= 0
        or type(record["item_id"]) is not int
        or record["item_id"] <= 0
        or not isinstance(record["title"], str)
        or type(record["price"]) not in (int, float)
        or not isinstance(record["created_at"], str)
    ):
        return jsonify(error="Invalid order fields"), 400

    values = tuple(record[field] for field in fields)

    try:
        with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT id, item_id, title, price, created_at "
                    "FROM orders WHERE id = ?",
                    (record["id"],),
                ).fetchone()

                if existing is not None:
                    if existing != values:
                        return jsonify(error="Conflicting order record"), 409
                    return jsonify(status="already_replicated"), 200

                connection.execute(
                    "INSERT INTO orders "
                    "(id, item_id, title, price, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    values,
                )
    except (sqlite3.Error, OverflowError):
        return jsonify(error="Replication storage failed"), 500

    return jsonify(status="replicated"), 201


replication_app.add_url_rule("/internal/replicate/order", view_func=replicate_order, methods=["POST"])
replication_app.add_url_rule("/health", view_func=health, methods=["GET"])
if os.environ.get("ORDER_REPLICATION_INTERNAL_ONLY", "false").lower() not in ("1", "true", "yes"):
    app.add_url_rule("/internal/replicate/order", view_func=replicate_order, methods=["POST"])


def replicate_to_backup(record):
    try:
        response = requests.post(
            f"{ORDER_PEER_URL}/internal/replicate/order",
            json=record,
            timeout=ORDER_REPLICATION_TIMEOUT,
        )
        return response.status_code in (200, 201)
    except requests.RequestException:
        return False


@app.post("/purchase/<int:item_id>")
def purchase(item_id):
    if request.data:
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"request_id"}:
            return jsonify(error="Provide request_id as JSON"), 400
        request_id = data["request_id"]
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            return jsonify(error="Provide a valid request_id"), 400
    else:
        request_id = str(uuid4())
    if ORDER_ROLE == "backup":
        if not ORDER_PRIMARY_URL:
            return purchase_error("Purchases require configured Order Primary", 403, request_id)
        return forward_purchase(item_id, request_id)
    if not PURCHASE_LOCK.acquire(timeout=PURCHASE_QUEUE_TIMEOUT):
        return purchase_error("Order is busy; purchase was not started", 503, request_id)
    try:
        return execute_purchase(item_id, request_id)
    finally:
        PURCHASE_LOCK.release()


def forward_purchase(item_id, request_id):
    """Forward once, preserving identity; only Primary executes the purchase."""
    try:
        response = requests.post(
            f"{ORDER_PRIMARY_URL}/purchase/{item_id}",
            json={"request_id": request_id},
            timeout=ORDER_FORWARD_TIMEOUT,
            allow_redirects=False,
        )
    except requests.RequestException:
        return purchase_error("Primary unavailable or outcome unknown; do not retry automatically",
                              503, request_id)
    try:
        payload = response.json()
        if not isinstance(payload, dict) or 300 <= response.status_code < 400:
            raise ValueError("Invalid primary response")
    except ValueError:
        return purchase_error("Invalid primary response; outcome may be unknown", 502, request_id)
    return jsonify(payload), response.status_code


def purchase_error(message, status, request_id, operation_id=None, compensation_id=None, **extra):
    payload = dict(error=message, request_id=request_id, **extra)
    if operation_id:
        payload["operation_id"] = operation_id
    if compensation_id:
        payload["compensation_id"] = compensation_id
    return jsonify(payload), status


def execute_purchase(item_id, request_id):
    operation_id, compensation_id = str(uuid4()), str(uuid4())
    try:
        with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT item_id, operation_id, compensation_id, state, order_id, error, status "
                    "FROM purchase_requests WHERE request_id = ?", (request_id,)).fetchone()
                if row:
                    old_item, operation_id, compensation_id, state, order_id, error, status = row
                    if old_item != item_id:
                        return purchase_error("request_id already used for a different item", 409, request_id)
                    if state in ("completed", "replication_pending"):
                        record = connection.execute(
                            "SELECT id, item_id, title, price, created_at FROM orders WHERE id = ?",
                            (order_id,)).fetchone()
                        if record is None:
                            return purchase_error("Order record missing; manual recovery required", 500,
                                                  request_id, operation_id, compensation_id)
                    elif state == "failed":
                        return purchase_error(error, status, request_id, operation_id, compensation_id)
                    else:
                        return purchase_error("Purchase outcome is unknown; manual recovery required; do not retry automatically",
                                              503, request_id, operation_id, compensation_id)
                else:
                    if ORDER_ROLE == "primary" and connection.execute(
                        "SELECT 1 FROM purchase_requests "
                        "WHERE state IN ('started', 'compensating', 'replication_pending') LIMIT 1"
                    ).fetchone():
                        return purchase_error(
                            "A previous purchase has unresolved processing; manual recovery is required",
                            503,
                            request_id,
                        )
                    connection.execute(
                        "INSERT INTO purchase_requests (request_id, item_id, operation_id, compensation_id, state) "
                        "VALUES (?, ?, ?, ?, 'started')", (request_id, item_id, operation_id, compensation_id))
                    state = "started"
    except (sqlite3.Error, OverflowError):
        return purchase_error("Could not persist purchase identity", 500, request_id)

    if state in ("completed", "replication_pending"):
        return finish_order(record, state, request_id, operation_id, compensation_id)

    def fail(message, status):
        try:
            with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
                with connection:
                    connection.execute("UPDATE purchase_requests SET state='failed', error=?, status=? WHERE request_id=?",
                                       (message, status, request_id))
        except sqlite3.Error:
            return purchase_error("Could not persist purchase failure; manual recovery required", 500,
                                  request_id, operation_id, compensation_id)
        return purchase_error(message, status, request_id, operation_id, compensation_id)

    try:
        book_response = requests.get(f"{CATALOG_URL}/query/item/{item_id}", timeout=CATALOG_TIMEOUT)
    except requests.RequestException:
        return fail("Catalog service unavailable", 503)
    if book_response.status_code == 404:
        return fail("Book not found", 404)
    if book_response.status_code != 200:
        return fail("Catalog returned an unexpected response", 502)
    try:
        book = book_response.json()
        title, price = book["title"], book["price"]
        if (not isinstance(title, str) or not title or isinstance(price, bool)
                or not isinstance(price, (int, float))):
            raise ValueError("Invalid book details")
    except (ValueError, KeyError, TypeError):
        return fail("Catalog returned invalid book details", 502)
    try:
        reservation = requests.patch(f"{CATALOG_URL}/update/{item_id}",
            json={"stock_delta": -1, "operation_id": operation_id}, timeout=CATALOG_TIMEOUT)
    except requests.RequestException:
        return purchase_error("Catalog update outcome is unknown; do not retry automatically", 503,
                              request_id, operation_id, compensation_id)
    if reservation.status_code in (404, 409):
        try:
            detail = reservation.json().get("error")
        except (ValueError, AttributeError):
            detail = None
        if reservation.status_code == 404 and detail == "Book not found":
            return fail("Book not found", 404)
        if reservation.status_code == 409 and detail == "Insufficient stock":
            return fail("Insufficient stock", 409)
    if reservation.status_code != 200:
        return purchase_error("Catalog returned an unexpected response; purchase outcome may be unknown", 502,
                              request_id, operation_id, compensation_id)

    # The reservation can reflect a price change since the initial query.
    # Older Catalog implementations omit price from this response.
    try:
        reservation_data = reservation.json()
        if not isinstance(reservation_data, dict):
            raise ValueError("Invalid reservation response")
        if "price" in reservation_data:
            reserved_price = reservation_data["price"]
            if (type(reserved_price) not in (int, float)
                    or not math.isfinite(reserved_price) or reserved_price < 0):
                raise ValueError("Invalid reservation price")
            price = reserved_price
    except (ValueError, TypeError, OverflowError):
        return purchase_error("Catalog reservation response is invalid; purchase outcome is unknown",
                              502, request_id, operation_id, compensation_id)
    created_at = datetime.now(timezone.utc).isoformat()
    try:
        with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
            with connection:
                cursor = connection.execute(
                    "INSERT INTO orders (item_id, title, price, created_at) VALUES (?, ?, ?, ?)",
                    (item_id, title, price, created_at))
                order_id = cursor.lastrowid
                state = "replication_pending" if ORDER_ROLE == "primary" else "completed"
                connection.execute("UPDATE purchase_requests SET state=?, order_id=? WHERE request_id=?",
                                   (state, order_id, request_id))
    except sqlite3.Error:
        # Verify the transaction did not commit before attempting compensation.
        try:
            with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
                saved = connection.execute("SELECT state FROM purchase_requests WHERE request_id=?",
                                           (request_id,)).fetchone()
        except sqlite3.Error:
            return purchase_error("Order storage outcome unknown; manual recovery required", 500,
                                  request_id, operation_id, compensation_id)
        if saved != ("started",):
            return purchase_error("Order storage outcome unknown; manual recovery required", 500,
                                  request_id, operation_id, compensation_id)
        try:
            with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
                with connection:
                    connection.execute("UPDATE purchase_requests SET state='compensating' WHERE request_id=?", (request_id,))
            compensation = requests.patch(f"{CATALOG_URL}/update/{item_id}",
                json={"stock_delta": 1, "operation_id": compensation_id}, timeout=CATALOG_TIMEOUT)
            if compensation.status_code != 200:
                raise RuntimeError(f"Catalog returned HTTP {compensation.status_code}")
        except (requests.RequestException, RuntimeError, sqlite3.Error) as error:
            return purchase_error("Could not save the order and stock restoration failed", 500,
                                  request_id, operation_id, compensation_id, compensation_error=str(error))
        return fail("Could not save the order; stock was restored", 500)
    return finish_order((order_id, item_id, title, price, created_at), state,
                        request_id, operation_id, compensation_id)


def finish_order(row, state, request_id, operation_id, compensation_id):
    order_id, item_id, title, price, created_at = row
    if state == "replication_pending":
        record = dict(id=order_id, item_id=item_id, title=title, price=price, created_at=created_at)
        if not replicate_to_backup(record):
            return purchase_error("Order saved on primary but replication is unconfirmed; do not retry automatically",
                                  503, request_id, operation_id, compensation_id, order_id=order_id)
        try:
            with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
                with connection:
                    connection.execute("UPDATE purchase_requests SET state='completed' WHERE request_id=?", (request_id,))
        except sqlite3.Error:
            return purchase_error("Order replicated but completion storage failed; repeat the same request explicitly",
                                  503, request_id, operation_id, compensation_id, order_id=order_id)
    return jsonify(order_id=order_id, item=item_id, title=title,
                   message="bought book " + title, request_id=request_id), 201

initialize_database()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("ORDER_PORT", "5002")))
