"""REST gateway: route user requests to Catalog or Order over HTTP."""

import json
import logging
import math
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from uuid import uuid4

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException
from cache import BookCache
import load_balancer


app = Flask(__name__)
callback_app = Flask('frontend_callbacks')
app.logger.setLevel(logging.INFO)
CATALOG_URL = os.environ.get("CATALOG_URL", "http://127.0.0.1:5001").rstrip("/")
ORDER_URL = os.environ.get("ORDER_URL", "http://127.0.0.1:5002").rstrip("/")
book_cache = BookCache(enabled=os.environ.get("CACHE_ENABLED", "false").lower() in ("1", "true", "yes"))
REPLICATED_MODE = os.environ.get("REPLICATED_MODE", "false").lower() in ("1", "true", "yes")
READ_TIMEOUT = 5
PURCHASE_TIMEOUT = 200


def catalog_url():
    return load_balancer.next_catalog() if REPLICATED_MODE else CATALOG_URL


def order_url():
    return load_balancer.next_order() if REPLICATED_MODE else ORDER_URL


@app.get("/cache/stats")
def cache_stats():
    return jsonify(book_cache.stats())


def callback_data():
    data = request.get_json(silent=True)
    if (not isinstance(data, dict) or set(data) != {"item_id", "operation_id"}
            or type(data["item_id"]) is not int or data["item_id"] <= 0
            or not isinstance(data["operation_id"], str)
            or not data["operation_id"].strip() or len(data["operation_id"]) > 128):
        return None
    return data


def invalidate():
    data = callback_data()
    if data is None:
        return jsonify(error="Invalid callback"), 400
    if not book_cache.invalidate(data["item_id"], data["operation_id"]):
        return jsonify(error="Conflicting update"), 409
    return jsonify(status="invalidated"), 200


def update_complete():
    data = callback_data()
    if data is None:
        return jsonify(error="Invalid callback"), 400
    if not book_cache.complete(data["item_id"], data["operation_id"]):
        return jsonify(error="Unknown or conflicting update"), 409
    return jsonify(status="complete"), 200


callback_app.add_url_rule('/invalidate', view_func=invalidate, methods=['POST'])
callback_app.add_url_rule('/update-complete', view_func=update_complete, methods=['POST'])
callback_app.add_url_rule('/health', view_func=lambda: ('ok', 200), methods=['GET'])
if os.environ.get('CALLBACK_INTERNAL_ONLY', 'false').lower() not in ('1', 'true', 'yes'):
    app.add_url_rule('/invalidate', view_func=invalidate, methods=['POST'])
    app.add_url_rule('/update-complete', view_func=update_complete, methods=['POST'])


def forward_request(url, method="GET", body=None):
    """Forward once, preserving JSON and status; never retry a purchase."""
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    upstream_request = Request(url, data=body, method=method, headers=headers)
    try:
        try:
            response = urlopen(upstream_request, timeout=PURCHASE_TIMEOUT if method == 'POST' else READ_TIMEOUT)
        except HTTPError as error:
            # A 404 or 409 is a valid backend result, not a connection failure.
            response = error
        with response:
            payload = json.load(response)
            result = jsonify(payload)
            ingress = getattr(response, "headers", {}).get("X-Order-Ingress")
            if method == "POST" and ingress in ("primary", "backup", "standalone"):
                result.headers["X-Order-Ingress"] = ingress
            return result, response.status
    except (ValueError, UnicodeError):
        return jsonify(error="Backend returned an invalid JSON response"), 502
    except (URLError, TimeoutError, OSError):
        return jsonify(
            error="Backend service unavailable. A purchase outcome may be unknown; do not retry automatically."
        ), 503


@app.get("/search/<topic>")
def search(topic):
    # Encode spaces and other URL characters before contacting Catalog.
    return forward_request(catalog_url() + "/query/topic/" + quote(topic, safe=""))


@app.get("/info/<int:item_id>")
def info(item_id):
    cached, generation, guarded = book_cache.lookup(item_id)
    if guarded:
        return jsonify(error="Item update in progress; retry later"), 503
    if cached is not None:
        # This locked generation check is the read's acceptance point. An
        # invalidation after it may overlap response delivery, as with misses.
        if not book_cache.is_current(item_id, generation):
            return jsonify(error="Item changed during read; retry later"), 503
        return jsonify(cached), 200
    response = forward_request(f"{catalog_url()}/query/item/{item_id}")
    payload, status = response
    data = payload.get_json()
    valid = (status == 200 and isinstance(data, dict) and type(data.get("id")) is int
             and data["id"] == item_id and isinstance(data.get("title"), str)
             and isinstance(data.get("topic"), str)
             and type(data.get("price")) in (int, float) and math.isfinite(data["price"])
             and data["price"] >= 0 and type(data.get("quantity")) is int and data["quantity"] >= 0)
    if valid:
        current = book_cache.store_if_current(item_id, data, generation)
    else:
        current = book_cache.is_current(item_id, generation)
    if not current:
        return jsonify(error="Item changed during read; retry later"), 503
    return response


@app.post("/purchase/<int:item_id>")
def purchase(item_id):
    body = request.get_data()
    if body:
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"request_id"}:
            return jsonify(error="Provide request_id as JSON"), 400
        request_id = data["request_id"]
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            return jsonify(error="Provide a valid request_id"), 400
    elif REPLICATED_MODE:
        # Assign an ID before selecting ingress, so unknown outcomes are traceable.
        request_id = str(uuid4())
        body = json.dumps({"request_id": request_id}).encode("utf-8")
    else:
        return forward_request(f"{order_url()}/purchase/{item_id}", method="POST")

    response, status = forward_request(f"{order_url()}/purchase/{item_id}", method="POST", body=body)
    if status >= 500:
        payload = response.get_json()
        if isinstance(payload, dict) and "request_id" not in payload:
            payload["request_id"] = request_id
            response.set_data(json.dumps(payload))
    return response, status


@app.errorhandler(HTTPException)
def json_error(error):
    return jsonify(error=error.description), error.code


@app.after_request
def log_request(response):
    app.logger.info("%s %s -> %s", request.method, request.path, response.status_code)
    return response


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
