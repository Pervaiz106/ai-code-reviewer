"""Turns a unified diff into something an LLM can reference reliably.

GitHub only accepts inline comments on lines that appear in the diff, and LLMs are bad at
counting lines. So we print the new-file line number next to every line, and later check
that each comment points to a real, commentable line."""
import re
from dataclasses import dataclass

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class ParsedPatch:
    annotated: str           # diff with new-file line numbers, shown to the LLM
    added_lines: set[int]    # lines the PR added or changed
    context_lines: set[int]  # unchanged lines shown around the changes

    @property
    def commentable(self) -> set[int]:
        return self.added_lines | self.context_lines


def parse_patch(patch: str) -> ParsedPatch:
    out, added, context = [], set(), set()
    new_ln = None
    for raw in patch.splitlines():
        if new_ln is None and raw.startswith(("---", "+++", "diff ", "index ")):
            continue  # file headers before the first hunk
        m = HUNK_RE.match(raw)
        if m:
            new_ln = int(m.group(3))
            out.append(raw)
            continue
        if new_ln is None or raw.startswith("\\"):  # "\ No newline at end of file"
            continue
        if raw.startswith("+"):
            added.add(new_ln)
            out.append(f"{new_ln:>5} + {raw[1:]}")
            new_ln += 1
        elif raw.startswith("-"):
            out.append(f"{'':>5} - {raw[1:]}")
        else:
            context.add(new_ln)
            out.append(f"{new_ln:>5}   {raw[1:] if raw.startswith(' ') else raw}")
            new_ln += 1
    return ParsedPatch("\n".join(out), added, context)


def snap_line(line: int, parsed: ParsedPatch, window: int = 3) -> int | None:
    """Return a line GitHub will accept for an inline comment, or None.
    Prefers the exact line, then the nearest added line within `window`."""
    if line in parsed.commentable:
        return line
    nearby = [a for a in parsed.added_lines if abs(a - line) <= window]
    return min(nearby, key=lambda a: abs(a - line)) if nearby else None


_GIT_HEADER = re.compile(r"^diff --git a/(.+?) b/(.+)$")


def split_unified_diff(text: str) -> list[tuple[str, str]]:
    """Split a multi-file diff (output of `git diff`) into [(path, patch), ...].
    Works with or without 'diff --git' lines; a single bare hunk becomes one unnamed file."""
    files, path, buf = [], None, []

    def flush():
        if path and any(line.startswith("@@") for line in buf):
            files.append((path, "\n".join(buf)))

    lines = (text or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _GIT_HEADER.match(line)
        new_file = m or (line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")
                         and (path is None or any(x.startswith("@@") for x in buf)))
        if new_file:
            flush()
            buf = []
            if m:
                path = m.group(2)
            else:
                target = lines[i + 1][4:].strip()
                path = target[2:] if target.startswith("b/") else target
                if path == "/dev/null":  # deleted file
                    path = lines[i][4:].strip().removeprefix("a/")
                buf += [line, lines[i + 1]]
                i += 2
                continue
        else:
            buf.append(line)
        i += 1
    flush()
    if not files and any(line.startswith("@@") for line in lines):
        files.append(("file", text))
    return files
