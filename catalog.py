"""Persistent book catalog with REST queries and inventory/price updates."""

import logging
import os
import sqlite3
import threading
from uuid import uuid4
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests
from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException


# Resolve relative to this file so running from another folder uses the same DB.
DATABASE_PATH = Path(os.environ.get("CATALOG_DATABASE_PATH", Path(__file__).resolve().parent / "data" / "catalog.db"))

CATALOG_ROLE = os.environ.get("CATALOG_ROLE", "standalone")
CATALOG_PEER_URL = os.environ.get("CATALOG_PEER_URL", "").rstrip("/")
CATALOG_CACHE_URL = os.environ.get("CATALOG_CACHE_URL", "").rstrip("/")
WRITE_LOCK = threading.Lock()

if CATALOG_ROLE not in ("standalone", "primary", "backup"):
    raise ValueError("Invalid CATALOG_ROLE")
if CATALOG_ROLE == "primary" and not CATALOG_PEER_URL:
    raise ValueError("Primary requires CATALOG_PEER_URL")

# Initial quantities and prices are sample choices; the lab does not fix them.
# Store money in integer cents: 4000 cents means a price of 40.00.
BOOKS = [
    (1, "How to get a good grade in DOS in 40 minutes a day.", "distributed systems", 4000, 10),
    (2, "RPCs for Noobs.", "distributed systems", 5000, 10),
    (3, "Xen and the Art of Surviving Undergraduate School.", "undergraduate school", 3500, 10),
    (4, "Cooking for the Impatient Undergrad.", "undergraduate school", 2500, 10),
    (5, "How to finish Project 3 on time", "distributed systems", 3000, 10),
    (6, "Why theory classes are so hard.", "undergraduate school", 3500, 10),
    (7, "Spring in the Pioneer Valley", "undergraduate school", 2500, 10),
]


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
    """Create missing storage and insert books without resetting existing data."""
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)

    # closing releases the file handle; 'with connection' commits or rolls back.
    with closing(sqlite3.connect(DATABASE_PATH)) as connection:
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS books (
                    id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
                    quantity INTEGER NOT NULL CHECK (quantity >= 0)
                )
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS catalog_operations (
                    operation_id TEXT PRIMARY KEY,
                    item_id INTEGER NOT NULL,
                    stock_delta INTEGER NOT NULL,
                    requested_price INTEGER,
                    price_cents INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    synced INTEGER NOT NULL
                )
            """)

            # Each ID is unique. Existing books keep their current price/stock.
            connection.executemany("""
                INSERT OR IGNORE INTO books
                    (id, title, topic, price_cents, quantity)
                VALUES (?, ?, ?, ?, ?)
            """, BOOKS)


@app.get("/query/topic/<topic>")
def search_by_topic(topic):
    """Return IDs and titles for books matching a topic, ignoring case."""
    with closing(sqlite3.connect(DATABASE_PATH)) as connection:
        books = connection.execute(
            """
            SELECT id, title
            FROM books
            WHERE lower(topic) = lower(?)
            ORDER BY id
            """,
            (topic,),
        ).fetchall()

    results = [
        {"id": book_id, "title": title}
        for book_id, title in books
    ]
    return jsonify(results)


@app.get("/query/item/<int:item_id>")
def query_by_item(item_id):
    """Return a book's details for stock checks and user information."""
    if item_id > 2**63 - 1:
        return jsonify(error="Book not found"), 404
    with closing(sqlite3.connect(DATABASE_PATH)) as connection:
        book = connection.execute(
            """
            SELECT id, title, topic, price_cents, quantity
            FROM books
            WHERE id = ?
            """,
            (item_id,),
        ).fetchone()

    if book is None:
        return jsonify(error="Book not found"), 404

    book_id, title, topic, price_cents, quantity = book
    return jsonify(
        id=book_id,
        title=title,
        topic=topic,
        price=price_cents / 100,
        quantity=quantity,
    )


@app.patch("/update/<int:item_id>")
def update_book(item_id):
    if CATALOG_ROLE == "backup":
        return jsonify(error="Updates require Catalog Primary"), 403
    # Keep the lock until the backup and frontend confirm the update.
    with WRITE_LOCK:
        return execute_update(item_id)


def execute_update(item_id):
    """Validate an update and apply it at most once for each operation ID."""
    data = request.get_json(silent=True)
    if (not isinstance(data, dict)
            or not ({"stock_delta", "price"} & data.keys())
            or set(data) - {"stock_delta", "price", "operation_id"}):
        return jsonify(error="Provide stock_delta and/or price as JSON"), 400

    operation_id = data.get("operation_id")
    if operation_id is None and "operation_id" not in data and CATALOG_ROLE == "standalone":
        operation_id = str(uuid4())
    if not valid_operation_id(operation_id):
        return jsonify(error="Provide a valid operation_id"), 400

    # SQLite stores signed 64-bit integers. Reject booleans and fractional stock.
    max_integer = 2**63 - 1
    delta = data.get("stock_delta", 0)
    if type(delta) is not int or abs(delta) > max_integer:
        return jsonify(error="stock_delta must be a supported integer"), 400

    price_cents = None
    if "price" in data:
        if type(data["price"]) not in (int, float):
            return jsonify(error="price must be a number"), 400
        try:
            cents = Decimal(str(data["price"])) * 100
            if (not cents.is_finite() or cents < 0 or cents > max_integer
                    or cents != cents.to_integral_value()):
                raise ValueError()
            price_cents = int(cents)
        except (InvalidOperation, ValueError):
            return jsonify(error="price must be nonnegative with at most two decimal places"), 400

    if item_id > max_integer:
        return jsonify(error="Book not found"), 404

    with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT item_id, stock_delta, requested_price, price_cents, quantity, synced "
                "FROM catalog_operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()

            if previous is not None:
                if previous[:3] != (item_id, delta, price_cents):
                    return jsonify(error="Conflicting operation_id"), 409
                new_price_cents, new_quantity, synced = previous[3:]
            else:
                if CATALOG_ROLE == "primary" and connection.execute(
                    "SELECT 1 FROM catalog_operations WHERE synced != 1 LIMIT 1"
                ).fetchone():
                    return jsonify(error="A previous update is awaiting completion"), 503

                book = connection.execute(
                    "SELECT price_cents, quantity FROM books WHERE id = ?",
                    (item_id,),
                ).fetchone()
                if book is None:
                    return jsonify(error="Book not found"), 404

                old_price, quantity = book
                new_quantity = quantity + delta
                if new_quantity < 0:
                    return jsonify(error="Insufficient stock"), 409
                if new_quantity > max_integer:
                    return jsonify(error="Stock exceeds supported limit"), 400

                new_price_cents = old_price if price_cents is None else price_cents
                # Persist the intent first, so a lost invalidation reply is recoverable.
                synced = -1 if CATALOG_ROLE == "primary" else 1
                if CATALOG_ROLE == "standalone":
                    connection.execute(
                        "UPDATE books SET quantity = ?, price_cents = ? WHERE id = ?",
                        (new_quantity, new_price_cents, item_id),
                    )
                # Store the planned values (or committed values in standalone mode).
                connection.execute(
                    "INSERT INTO catalog_operations VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (operation_id, item_id, delta, price_cents,
                     new_price_cents, new_quantity, synced),
                )

            title, topic = connection.execute(
                "SELECT title, topic FROM books WHERE id = ?", (item_id,)
            ).fetchone()

    invalidated = False
    if CATALOG_ROLE == "primary" and synced == -1:
        if not notify_cache("/invalidate", item_id, operation_id):
            return jsonify(error="Cache invalidation unconfirmed; retry the same operation_id",
                           operation_id=operation_id), 503
        invalidated = True
        with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "UPDATE books SET quantity = ?, price_cents = ? WHERE id = ?",
                    (new_quantity, new_price_cents, item_id),
                )
                connection.execute(
                    "UPDATE catalog_operations SET synced = 0 WHERE operation_id = ?",
                    (operation_id,),
                )
        synced = 0

    if CATALOG_ROLE == "primary" and synced == 0:
        # Reassert the guard when recovering an unfinished replication.
        if not invalidated and not notify_cache("/invalidate", item_id, operation_id):
            return jsonify(error="Cache invalidation unconfirmed; retry the same operation_id",
                           operation_id=operation_id), 503
        record = {
            "operation_id": operation_id,
            "item_id": item_id,
            "stock_delta": delta,
            "requested_price": price_cents,
            "price_cents": new_price_cents,
            "quantity": new_quantity,
        }
        if not replicate_to_backup(record):
            return jsonify(
                error="Update saved on primary; replication unconfirmed. Retry with the same operation_id.",
                operation_id=operation_id,
            ), 503

        with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
            with connection:
                connection.execute(
                    "UPDATE catalog_operations SET synced = 2 WHERE operation_id = ?",
                    (operation_id,),
                )
        synced = 2

    # State 2 means both databases agree, but the frontend has not confirmed completion.
    if CATALOG_ROLE == "primary" and synced == 2:
        if not notify_cache("/update-complete", item_id, operation_id):
            return jsonify(error="Replicas updated; cache completion unconfirmed. Retry the same operation_id.",
                           operation_id=operation_id), 503

        with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
            with connection:
                connection.execute(
                    "UPDATE catalog_operations SET synced = 1 WHERE operation_id = ?",
                    (operation_id,),
                )

    return jsonify(
        id=item_id, title=title, topic=topic,
        price=new_price_cents / 100, quantity=new_quantity,
    )


def valid_operation_id(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 128 and len(value) <= 128


def notify_cache(endpoint, item_id, operation_id):
    if not CATALOG_CACHE_URL:
        return True
    try:
        response = requests.post(
            CATALOG_CACHE_URL + endpoint,
            json={"item_id": item_id, "operation_id": operation_id},
            timeout=5,
        )
        return response.status_code == 200
    except requests.RequestException:
        return False


def replicate_to_backup(record):
    try:
        response = requests.post(
            CATALOG_PEER_URL + "/internal/replicate/catalog",
            json=record,
            timeout=5,
        )
        return response.status_code == 200
    except requests.RequestException:
        return False


@app.post("/internal/replicate/catalog")
def replicate_catalog():
    if CATALOG_ROLE != "backup":
        return jsonify(error="Replication requires Catalog Backup"), 403

    record = request.get_json(silent=True)
    fields = ("operation_id", "item_id", "stock_delta", "requested_price",
              "price_cents", "quantity")
    if not isinstance(record, dict) or set(record) != set(fields):
        return jsonify(error="Invalid replication record"), 400

    max_integer = 2**63 - 1
    if (not valid_operation_id(record["operation_id"])
            or type(record["item_id"]) is not int
            or not 0 < record["item_id"] <= max_integer
            or type(record["stock_delta"]) is not int
            or abs(record["stock_delta"]) > max_integer
            or any(type(record[key]) is not int or not 0 <= record[key] <= max_integer
                   for key in ("price_cents", "quantity"))
            or (record["requested_price"] is not None
                and (type(record["requested_price"]) is not int
                     or not 0 <= record["requested_price"] <= max_integer))):
        return jsonify(error="Invalid replication fields"), 400

    values = tuple(record[field] for field in fields)
    with closing(sqlite3.connect(DATABASE_PATH, timeout=15)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT item_id, stock_delta, requested_price, price_cents, quantity "
                "FROM catalog_operations WHERE operation_id = ?",
                (record["operation_id"],),
            ).fetchone()
            if previous is not None:
                if previous != values[1:]:
                    return jsonify(error="Conflicting operation_id"), 409
                return jsonify(status="already_replicated")

            cursor = connection.execute(
                "UPDATE books SET price_cents = ?, quantity = ? WHERE id = ?",
                (record["price_cents"], record["quantity"], record["item_id"]),
            )
            if cursor.rowcount != 1:
                return jsonify(error="Book not found"), 404

            connection.execute(
                "INSERT INTO catalog_operations VALUES (?, ?, ?, ?, ?, ?, 1)",
                values,
            )
    return jsonify(status="replicated")


# Initialize for both direct execution and Flask's CLI / WSGI imports.
initialize_database()

if __name__ == "__main__":
    port = int(os.environ.get("CATALOG_PORT", "5001"))
    app.run(host="127.0.0.1", port=port)
