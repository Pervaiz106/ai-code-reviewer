import json

from langchain_core.messages import ToolMessage

from tests.fakes import FakeProvider, RoleFake, call

SQL_DIFF = """--- a/app/users.py
+++ b/app/users.py
@@ -1,6 +1,7 @@
 import sqlite3
 
 
 def get_user(conn, username):
-    cur = conn.execute("SELECT * FROM users WHERE username = ?", (username,))
+    query = f"SELECT * FROM users WHERE username = '{username}'"
+    cur = conn.execute(query)
     return cur.fetchone()
--- a/README.md
+++ b/README.md
@@ -1,1 +1,2 @@
 # App
+More docs
"""


def finding(line, severity="high", category="bug", title="Problem", confidence=0.9):
    return {"line": line, "severity": severity, "category": category, "title": title,
            "explanation": "Because.", "confidence": confidence}


def submit(findings):
    return lambda m: call("submit_findings", {"findings": findings})


def plan(entries):
    return lambda m: call("submit_plan", {"files": entries})


def verifier_keep_first_drop_rest(m):
    items = json.loads(m[-1].content.split("Findings to verify:\n", 1)[1])
    verdicts = [{"id": it["id"], "keep": i == 0, "reason": "ok" if i == 0 else "speculative",
                 **({"confidence": 0.97} if i == 0 else {})} for i, it in enumerate(items)]
    return call("submit_verdicts", {"verdicts": verdicts})


def reads_then_submits(findings):
    def respond(m):
        if not any(isinstance(x, ToolMessage) for x in m):
            return call("read_file", {"path": "app/users.py", "start_line": 1, "end_line": 3}, "r1")
        return call("submit_findings", {"findings": findings})
    return respond


def raises(m):
    raise RuntimeError("provider down")


def fake(**responders):
    model = RoleFake(responders=responders)
    return model, FakeProvider(model)
