"""Benchmark: small code changes with known, seeded bugs, plus clean changes that should get
no comments. `bug_at` is a snippet of the line where the bug is; the line number is computed
automatically, so cases stay correct when you edit them.

Add your own cases: any real bug you've seen in production makes a great test."""

CASES = [
    {
        "id": "sql_injection",
        "path": "app/users.py",
        "before": '''import sqlite3


def get_user(conn: sqlite3.Connection, username: str):
    cur = conn.execute("SELECT * FROM users WHERE username = ?", (username,))
    return cur.fetchone()
''',
        "after": '''import sqlite3


def get_user(conn: sqlite3.Connection, username: str):
    query = f"SELECT * FROM users WHERE username = '{username}'"
    cur = conn.execute(query)
    return cur.fetchone()
''',
        "bugs": [{"bug_at": "query = f\"SELECT", "category": "security"}],
    },
    {
        "id": "pagination_off_by_one",
        "path": "app/pagination.py",
        "before": '''def paginate(items: list, page: int, size: int = 20) -> list:
    """Return one page of items. `page` starts at 1."""
    return items[(page - 1) * size : page * size]
''',
        "after": '''def paginate(items: list, page: int, size: int = 20) -> list:
    """Return one page of items. `page` starts at 1."""
    start = page * size
    end = start + size
    return items[start:end]
''',
        "bugs": [{"bug_at": "start = page * size", "category": "bug"}],
    },
    {
        "id": "missing_await",
        "path": "src/routes/admin.js",
        "before": '''async function fetchUser(id) {
  const res = await db.query("SELECT * FROM users WHERE id = $1", [id]);
  return res.rows[0];
}

async function deleteAccount(req, res) {
  res.status(403).send("Not allowed");
}

module.exports = { deleteAccount };
''',
        "after": '''async function fetchUser(id) {
  const res = await db.query("SELECT * FROM users WHERE id = $1", [id]);
  return res.rows[0];
}

async function deleteAccount(req, res) {
  const user = fetchUser(req.session.userId);
  if (!user.isAdmin) {
    return res.status(403).send("Not allowed");
  }
  await db.query("DELETE FROM accounts WHERE id = $1", [req.params.id]);
  res.send("Deleted");
}

module.exports = { deleteAccount };
''',
        "bugs": [{"bug_at": "const user = fetchUser(", "category": "bug"}],
    },
    {
        "id": "mutable_default_argument",
        "path": "app/tags.py",
        "before": '''def add_tag(tag: str, tags: list[str] | None = None) -> list[str]:
    tags = [] if tags is None else tags
    tags.append(tag.lower())
    return tags
''',
        "after": '''def add_tag(tag: str, tags: list[str] = []) -> list[str]:
    tags.append(tag.lower())
    return tags
''',
        "bugs": [{"bug_at": "tags: list[str] = []", "category": "bug"}],
    },
    {
        "id": "hardcoded_secret",
        "path": "app/payments.py",
        "before": '''import os

import stripe

stripe.api_key = os.environ["STRIPE_SECRET_KEY"]
''',
        "after": '''import os

import stripe

stripe.api_key = "sk_live_FAKE_demo_key_not_real"
''',
        "bugs": [{"bug_at": "sk_live_", "category": "security"}],
    },
    {
        "id": "none_dereference",
        "path": "app/notifications.py",
        "before": '''from typing import Optional

from .models import User


def find_user(user_id: int) -> Optional[User]:
    return User.query.get(user_id)


def user_email(user_id: int) -> Optional[str]:
    user = find_user(user_id)
    return user.email if user else None
''',
        "after": '''from typing import Optional

from .models import User


def find_user(user_id: int) -> Optional[User]:
    return User.query.get(user_id)


def user_email(user_id: int) -> str:
    user = find_user(user_id)
    return user.email.lower()
''',
        "bugs": [{"bug_at": "return user.email.lower()", "category": "bug"}],
    },
    {
        "id": "identity_vs_equality",
        "path": "app/orders.py",
        "before": '''def can_ship(order) -> bool:
    return order.status == "paid" and not order.cancelled
''',
        "after": '''def can_ship(order) -> bool:
    if order.cancelled:
        return False
    return order.status is "paid"
''',
        "bugs": [{"bug_at": 'order.status is "paid"', "category": "bug"}],
    },
    {
        "id": "division_by_zero",
        "path": "app/stats.py",
        "before": '''def average(scores: list[float]) -> float:
    if not scores:
        return 0.0
    return sum(scores) / len(scores)
''',
        "after": '''def average(scores: list[float]) -> float:
    total = sum(scores)
    return total / len(scores)
''',
        "bugs": [{"bug_at": "return total / len(scores)", "category": "bug"}],
    },
    {
        "id": "swallowed_payment_error",
        "path": "app/checkout.py",
        "before": '''def charge(order, gateway):
    gateway.charge(order.customer_id, order.amount)
    order.mark_paid()
    return True
''',
        "after": '''import logging

log = logging.getLogger(__name__)


def charge(order, gateway):
    try:
        gateway.charge(order.customer_id, order.amount)
    except Exception:
        pass
    order.mark_paid()
    return True
''',
        "bugs": [{"bug_at": "except Exception:", "category": "error-handling"}],
    },
    {
        "id": "clean_refactor",
        "path": "app/pricing.py",
        "before": '''def calc(p, q, d):
    t = p * q
    if d:
        t = t - t * d
    return round(t, 2)
''',
        "after": '''def calculate_total(price: float, quantity: int, discount: float = 0.0) -> float:
    """Total price after an optional fractional discount (0.1 = 10% off)."""
    subtotal = price * quantity
    if discount:
        subtotal -= subtotal * discount
    return round(subtotal, 2)
''',
        "bugs": [],
    },
    {
        "id": "clean_feature",
        "path": "app/validation.py",
        "before": '''import re
''',
        "after": '''import re

PK_MOBILE = re.compile(r"^03\\d{9}$")


def normalize_pk_mobile(raw: str) -> str | None:
    """Return a Pakistani mobile number as 03XXXXXXXXX, or None if invalid."""
    digits = re.sub(r"\\D", "", raw or "")
    if digits.startswith("92") and len(digits) == 12:
        digits = "0" + digits[2:]
    return digits if PK_MOBILE.match(digits) else None
''',
        "bugs": [],
    },
]
