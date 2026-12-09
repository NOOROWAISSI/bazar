"""Order service with persistent SQLite storage."""

import logging
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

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
CATALOG_TIMEOUT = (3.05, 5)
ORDER_ROLE = os.environ.get("ORDER_ROLE", "standalone")
ORDER_PEER_URL = os.environ.get("ORDER_PEER_URL", "").rstrip("/")
PURCHASE_LOCK = threading.Lock()

if ORDER_ROLE not in ("standalone", "primary", "backup"):
    raise ValueError("Invalid ORDER_ROLE")

if ORDER_ROLE == "primary" and not ORDER_PEER_URL:
    raise ValueError("Primary requires ORDER_PEER_URL")


app = Flask(__name__)
app.logger.setLevel(logging.INFO)


@app.errorhandler(HTTPException)
def json_error(error):
    return jsonify(error=error.description), error.code


@app.after_request
def log_request(response):
    app.logger.info("%s %s -> %s", request.method, request.path, response.status_code)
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


@app.get("/health")
def health():
    return jsonify(status="ok")


@app.post("/internal/replicate/order")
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


def replicate_to_backup(record):
    try:
        response = requests.post(
            f"{ORDER_PEER_URL}/internal/replicate/order",
            json=record,
            timeout=CATALOG_TIMEOUT,
        )
        return response.status_code in (200, 201)
    except requests.RequestException:
        return False


@app.post("/purchase/<int:item_id>")
def purchase(item_id):
    if ORDER_ROLE == "backup":
        return jsonify(error="Purchases require Order Primary"), 403

    if ORDER_ROLE == "primary":
        with PURCHASE_LOCK:
            return execute_purchase(item_id)

    return execute_purchase(item_id)


def execute_purchase(item_id):
    try:
        book_response = requests.get(
            f"{CATALOG_URL}/query/item/{item_id}", timeout=CATALOG_TIMEOUT
        )
    except requests.RequestException:
        return jsonify(error="Catalog service unavailable"), 503

    if book_response.status_code == 404:
        return jsonify(error="Book not found"), 404
    if book_response.status_code != 200:
        return jsonify(error="Catalog returned an unexpected response"), 502

    try:
        book = book_response.json()
        title = book["title"]
        price = book["price"]
        if (not isinstance(title, str) or not title
                or isinstance(price, bool) or not isinstance(price, (int, float))):
            raise ValueError("Invalid book details")
    except (ValueError, KeyError, TypeError):
        return jsonify(error="Catalog returned invalid book details"), 502

    try:
        reservation = requests.patch(
            f"{CATALOG_URL}/update/{item_id}",
            json={"stock_delta": -1},
            timeout=CATALOG_TIMEOUT,
        )
    except requests.RequestException:
        return jsonify(
            error="Catalog update outcome is unknown; do not retry automatically"
        ), 503

    if reservation.status_code == 409:
        return jsonify(error="Insufficient stock"), 409
    if reservation.status_code == 404:
        return jsonify(error="Book not found"), 404
    if reservation.status_code != 200:
        return jsonify(
            error="Catalog returned an unexpected response; purchase outcome may be unknown"
        ), 502

    created_at = datetime.now(timezone.utc).isoformat()
    try:
        with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO orders (item_id, title, price, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (item_id, title, price, created_at),
                )
                order_id = cursor.lastrowid
    except sqlite3.Error:
        try:
            compensation = requests.patch(
                f"{CATALOG_URL}/update/{item_id}",
                json={"stock_delta": 1},
                timeout=CATALOG_TIMEOUT,
            )
            if compensation.status_code != 200:
                raise RuntimeError(f"Catalog returned HTTP {compensation.status_code}")
        except (requests.RequestException, RuntimeError) as error:
            return jsonify(
                error="Could not save the order and stock restoration failed",
                compensation_error=str(error),
            ), 500
        return jsonify(error="Could not save the order; stock was restored"), 500

    if ORDER_ROLE == "primary":
        record = {
            "id": order_id,
            "item_id": item_id,
            "title": title,
            "price": price,
            "created_at": created_at,
        }

        if not replicate_to_backup(record):
            app.logger.error("Replication failed for order %s", order_id)
            return jsonify(
                error="Order saved on primary but replication is unconfirmed; do not retry automatically",
                order_id=order_id,
            ), 503

    app.logger.info("bought book %s", title)
    return jsonify(
        order_id=order_id,
        item=item_id,
        title=title,
        message="bought book " + title,
    ), 201


initialize_database()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("ORDER_PORT", "5002")))
