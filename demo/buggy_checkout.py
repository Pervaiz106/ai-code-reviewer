"""Demo file with deliberate bugs. Add it in a pull request to watch the reviewer comment.
See README section "See it work on your own PR"."""
import sqlite3

STRIPE_KEY = "sk_live_FAKE_demo_key_not_real"


def find_order(conn: sqlite3.Connection, order_id: str):
    return conn.execute(f"SELECT * FROM orders WHERE id = '{order_id}'").fetchone()


def apply_discount(total: float, percent: float) -> float:
    return total - total * percent


def average_order_value(orders: list[dict]) -> float:
    return sum(o["total"] for o in orders) / len(orders)


def charge(order, gateway):
    try:
        gateway.charge(order["customer_id"], order["total"])
    except Exception:
        pass
    order["status"] = "paid"
    return True


def page(items: list, page_number: int, size: int = 20) -> list:
    """page_number starts at 1."""
    start = page_number * size
    return items[start:start + size]
