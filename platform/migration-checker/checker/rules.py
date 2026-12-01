"""Backward-compatibility rules for MySQL migrations. Pure functions.

During a canary, OLD and NEW code run against the SAME database at the same
time. So a migration must not break the old code. The safe pattern is
expand/contract:

  1. expand:   add the new column (nullable or with a default), deploy code that writes both
  2. migrate:  backfill
  3. contract: once no running version reads the old column, drop it (separate release)

To intentionally do step 3, annotate the statement:
    -- patchday:allow drop_column reason="contract phase of #42; v1.8 no longer reads it"
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Violation:
    rule: str
    line: int
    statement: str
    detail: str

    def as_dict(self) -> dict:
        return {"rule": self.rule, "line": self.line, "statement": self.statement[:200], "detail": self.detail}


ALLOW_RE = re.compile(r"--\s*patchday:allow\s+([\w,]+)\s+reason=\"([^\"]{10,})\"", re.IGNORECASE)

RULES: list[tuple[str, re.Pattern, str]] = [
    ("rename_column", re.compile(r"\bRENAME\s+COLUMN\b", re.I),
     "old code still reads the old name; add a new column, dual-write, then drop later"),
    ("change_column", re.compile(r"\bALTER\s+TABLE\b.*\bCHANGE\s+(COLUMN\s+)?`?\w+`?\s+`?\w+`?", re.I | re.S),
     "CHANGE renames and/or retypes a column in one step; split into expand/contract"),
    ("drop_column", re.compile(r"\bDROP\s+(COLUMN\s+)?`?\w+`?\s*(,|;|$)", re.I),
     "old code may still read this column"),
    ("drop_table", re.compile(r"\bDROP\s+TABLE\b", re.I), "old code may still use this table"),
    ("rename_table", re.compile(r"\b(RENAME\s+TABLE|ALTER\s+TABLE\s+`?\w+`?\s+RENAME\s+(TO|AS)\b)", re.I),
     "old code uses the old table name"),
    ("modify_column", re.compile(r"\bMODIFY\s+(COLUMN\s+)?`?\w+`?", re.I),
     "type changes can truncate data or reject values old code writes; review carefully"),
]

ADD_NOT_NULL = re.compile(r"\bADD\s+(COLUMN\s+)?`?(\w+)`?\s+[^,;]*?\bNOT\s+NULL\b(?![^,;]*\bDEFAULT\b)", re.I)


def strip_comments(sql: str) -> list[tuple[int, str, set[str]]]:
    """Split into (line_number, statement, allowed_rules). Keeps allow-annotations."""
    statements: list[tuple[int, str, set[str]]] = []
    buf, allowed, start_line = [], set(), None
    in_block = False
    for lineno, raw in enumerate(sql.splitlines(), start=1):
        line = raw
        if in_block:
            if "*/" in line:
                line = line.split("*/", 1)[1]
                in_block = False
            else:
                continue
        if "/*" in line:
            before, _, after = line.partition("/*")
            if "*/" in after:
                line = before + after.split("*/", 1)[1]
            else:
                line, in_block = before, True
        match = ALLOW_RE.search(line)
        if match:
            allowed |= {r.strip().lower() for r in match.group(1).split(",")}
        code = line.split("--", 1)[0]
        if code.strip():
            if start_line is None:
                start_line = lineno
            buf.append(code)
        if ";" in code:
            statements.append((start_line or lineno, " ".join(buf).strip(), allowed))
            buf, allowed, start_line = [], set(), None
    if buf:
        statements.append((start_line or 1, " ".join(buf).strip(), allowed))
    return statements


def check_sql(sql: str) -> list[Violation]:
    violations: list[Violation] = []
    for line, stmt, allowed in strip_comments(sql):
        is_create = re.match(r"\s*CREATE\s+(TABLE|OR\s+REPLACE\s+VIEW|VIEW|INDEX|DATABASE)\b", stmt, re.I)
        if is_create:
            continue  # brand-new objects can't break old code
        is_alter = re.match(r"\s*ALTER\s+TABLE\b", stmt, re.I)
        for name, pattern, detail in RULES:
            if name in allowed:
                continue
            if name in ("drop_column", "modify_column", "change_column") and not is_alter:
                continue
            if pattern.search(stmt):
                violations.append(Violation(name, line, stmt, detail))
        if is_alter and "add_not_null" not in allowed:
            for m in ADD_NOT_NULL.finditer(stmt):
                violations.append(
                    Violation("add_not_null_without_default", line, stmt,
                              f"column {m.group(2)}: old code INSERTs without it and will fail; add a DEFAULT or make it NULL")
                )
    return violations
