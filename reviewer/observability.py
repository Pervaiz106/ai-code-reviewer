"""Cost, per-review metrics (SQLite) and optional Langfuse tracing."""
import logging
import sqlite3
from contextlib import contextmanager

from . import config

log = logging.getLogger("reviewer")

SCHEMA = """CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, mode TEXT, verify INTEGER,
    files INTEGER, findings INTEGER, dropped INTEGER, agent_calls INTEGER,
    input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, seconds REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP)"""


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * config.PRICE_INPUT_PER_M + output_tokens * config.PRICE_OUTPUT_PER_M) / 1_000_000


@contextmanager
def _db():
    conn = sqlite3.connect(config.METRICS_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


def record(result, source: str = "api"):
    """Best effort: an unwritable metrics file must not cost the user a finished review."""
    try:
        with _db() as c:
            c.execute("INSERT INTO reviews(source, mode, verify, files, findings, dropped, agent_calls, input_tokens,"
                      " output_tokens, cost_usd, seconds) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (source, result.mode, int(result.verify), len(result.reviewed),
                       len(result.inline) + len(result.general), len(result.dropped), len(result.usage),
                       result.input_tokens, result.output_tokens, result.cost_usd, round(result.seconds, 2)))
    except sqlite3.Error as e:
        log.warning("Could not save review metrics: %s", e)


def summary() -> dict:
    with _db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM reviews")]
    if not rows:
        return {"reviews": 0}
    n = len(rows)
    secs = sorted(r["seconds"] for r in rows)
    return {"reviews": n,
            "avg_files": round(sum(r["files"] for r in rows) / n, 1),
            "avg_findings": round(sum(r["findings"] for r in rows) / n, 2),
            "avg_dropped_by_verifier": round(sum(r["dropped"] for r in rows) / n, 2),
            "avg_agent_calls": round(sum(r["agent_calls"] for r in rows) / n, 1),
            "avg_tokens": round(sum(r["input_tokens"] + r["output_tokens"] for r in rows) / n),
            "avg_cost_usd": round(sum(r["cost_usd"] for r in rows) / n, 5),
            "seconds_p50": secs[n // 2], "seconds_p95": secs[min(n - 1, int(round(0.95 * (n - 1))))]}


_langfuse_ready: bool | None = None


def tracing_callbacks() -> list:
    """Langfuse callback if keys are set. Tracing must never break a review."""
    global _langfuse_ready
    if not (config.LANGFUSE_PUBLIC_KEY and config.LANGFUSE_SECRET_KEY) or _langfuse_ready is False:
        return []
    try:
        from langfuse import Langfuse
        from langfuse.langchain import CallbackHandler
        if _langfuse_ready is None:
            Langfuse()
            _langfuse_ready = True
        return [CallbackHandler()]
    except Exception as e:
        print(f"Langfuse tracing disabled: {e}")
        _langfuse_ready = False
        return []
