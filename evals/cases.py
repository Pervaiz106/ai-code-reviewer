"""Benchmark: code changes with planted bugs plus clean changes that should get no comments.
`bug_at` is a snippet of the buggy line; the line number is computed automatically.
Cases 1-11 are the v1 benchmark; 12-17 add specialist-targeted bugs and false-positive traps."""
from evals.cases_v1 import CASES as V1_CASES

NEW_CASES = [
    {
        "id": "path_traversal",
        "path": "app/files.py",
        "before": '''import os

from flask import request, send_file
from werkzeug.utils import secure_filename

UPLOAD_DIR = "/srv/uploads"


def download():
    name = secure_filename(request.args["name"])
    return send_file(os.path.join(UPLOAD_DIR, name))
''',
        "after": '''import os

from flask import request, send_file

UPLOAD_DIR = "/srv/uploads"


def download():
    name = request.args["name"]
    return send_file(os.path.join(UPLOAD_DIR, name))
''',
        "bugs": [{"bug_at": "return send_file(os.path.join(UPLOAD_DIR, name))", "category": "security"}],
    },
    {
        "id": "command_injection",
        "path": "app/thumbnails.py",
        "before": '''import subprocess


def make_thumbnail(filename: str) -> None:
    subprocess.run(["convert", filename, "-resize", "200x200", "thumb.png"], check=True)
''',
        "after": '''import subprocess


def make_thumbnail(filename: str) -> None:
    subprocess.run(f"convert {filename} -resize 200x200 thumb.png", shell=True, check=True)
''',
        "bugs": [{"bug_at": "shell=True", "category": "security"}],
    },
    {
        "id": "n_plus_one_query",
        "path": "shop/reports.py",
        "before": '''from .models import Order


def order_report():
    orders = Order.objects.select_related("customer").all()
    return [(o.id, o.customer.name, o.total) for o in orders]
''',
        "after": '''from .models import Customer, Order


def order_report():
    rows = []
    for o in Order.objects.all():
        customer = Customer.objects.get(id=o.customer_id)
        rows.append((o.id, customer.name, o.total))
    return rows
''',
        "bugs": [{"bug_at": "customer = Customer.objects.get(id=o.customer_id)", "category": "performance"}],
    },
    {
        "id": "blocking_call_in_async",
        "path": "api/prices.py",
        "before": '''import httpx


async def fetch_price(symbol: str) -> float:
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(f"https://prices.example.com/{symbol}")
        return r.json()["price"]
''',
        "after": '''import requests


async def fetch_price(symbol: str) -> float:
    r = requests.get(f"https://prices.example.com/{symbol}")
    return r.json()["price"]
''',
        "bugs": [{"bug_at": "r = requests.get(", "category": "performance"}],
    },
    {
        "id": "clean_parameterized_query",
        "path": "app/search.py",
        "before": '''def search(conn, term):
    return conn.execute("SELECT id, name FROM products").fetchall()
''',
        "after": '''def search(conn, term: str, limit: int = 50):
    """Products whose name contains `term` (case-insensitive), at most `limit` rows."""
    pattern = f"%{term.lower()}%"
    return conn.execute(
        "SELECT id, name FROM products WHERE lower(name) LIKE ? ORDER BY name LIMIT ?",
        (pattern, limit),
    ).fetchall()
''',
        "bugs": [],
    },
    {
        "id": "clean_docs_only",
        "path": "README.md",
        "before": '''# Shop API

Run the server with `make run`.
''',
        "after": '''# Shop API

Run the server with `make run`.

## Configuration

Set `DATABASE_URL` and `SECRET_KEY` as environment variables before starting.
''',
        "bugs": [],
    },
]

CASES = V1_CASES + NEW_CASES
