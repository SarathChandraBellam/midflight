"""Reports from the document pipeline, kept in SQLite. Every read is scoped to the owner."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, task_id TEXT, source TEXT NOT NULL,
    company TEXT, unit TEXT, years TEXT, pages INTEGER, seconds REAL,
    summary TEXT, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_owner ON reports(owner, created_at);
CREATE TABLE IF NOT EXISTS report_values (
    report_id TEXT NOT NULL, section TEXT NOT NULL, field TEXT NOT NULL, label TEXT,
    year_index INTEGER NOT NULL, value REAL, page INTEGER, bbox TEXT, confidence REAL,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS values_report ON report_values(report_id, section);
CREATE TABLE IF NOT EXISTS report_facts (
    report_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT, page INTEGER
);
CREATE TABLE IF NOT EXISTS report_checks (
    report_id TEXT NOT NULL, name TEXT NOT NULL, year_index INTEGER NOT NULL,
    ok INTEGER NOT NULL, detail TEXT
);
"""


class UnknownReportError(KeyError):
    """No such report for this owner."""


def new_report_id() -> str:
    return "rpt_" + secrets.token_urlsafe(9)


class ReportStore:
    """A small SQLite store. Calls are quick and synchronous: run them via asyncio.to_thread."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._mem: sqlite3.Connection | None = None
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        if self.path == ":memory:":
            if self._mem is None:
                self._mem = sqlite3.connect(":memory:", check_same_thread=False)
            return self._mem
        return sqlite3.connect(self.path, timeout=10)

    def _run(self, fn: Any) -> Any:
        conn = self._conn()
        try:
            with conn:
                return fn(conn)
        finally:
            if conn is not self._mem:
                conn.close()

    def save(
        self,
        *,
        owner: str,
        task_id: str,
        source: str,
        company: str | None,
        unit: str,
        years: list[str],
        pages: int,
        seconds: float,
        summary: dict[str, Any],
        values: list[dict[str, Any]],
        facts: list[dict[str, Any]],
        checks: list[dict[str, Any]],
    ) -> str:
        rid = new_report_id()

        def write(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    owner,
                    task_id,
                    source,
                    company,
                    unit,
                    json.dumps(years),
                    pages,
                    seconds,
                    json.dumps(summary),
                    time.time(),
                ),
            )
            c.executemany(
                "INSERT INTO report_values VALUES (?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        rid,
                        v["section"],
                        v["field"],
                        v.get("label"),
                        v["year_index"],
                        v.get("value"),
                        v.get("page"),
                        json.dumps(v.get("bbox")),
                        v.get("confidence"),
                        v["status"],
                    )
                    for v in values
                ],
            )
            c.executemany(
                "INSERT INTO report_facts VALUES (?,?,?,?)",
                [
                    (
                        rid,
                        f["key"],
                        None if f.get("value") is None else str(f["value"]),
                        f.get("page"),
                    )
                    for f in facts
                ],
            )
            c.executemany(
                "INSERT INTO report_checks VALUES (?,?,?,?,?)",
                [(rid, k["name"], k["year_index"], int(k["ok"]), k.get("detail")) for k in checks],
            )

        self._run(write)
        return rid

    def list_reports(self, owner: str, limit: int = 20) -> list[dict[str, Any]]:
        def read(c: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = c.execute(
                "SELECT id, source, company, created_at, summary FROM reports "
                "WHERE owner=? ORDER BY created_at DESC LIMIT ?",
                (owner, max(1, min(limit, 100))),
            ).fetchall()
            return [
                {
                    "report_id": r[0],
                    "source": r[1],
                    "company": r[2],
                    "created_at": r[3],
                    **json.loads(r[4] or "{}"),
                }
                for r in rows
            ]

        return list(self._run(read))

    def get(
        self, owner: str, report_id: str, section: str = "summary", offset: int = 0, limit: int = 50
    ) -> dict[str, Any]:
        limit = max(1, min(limit, 200))
        offset = max(0, offset)

        def read(c: sqlite3.Connection) -> dict[str, Any]:
            head = c.execute(
                "SELECT source, company, unit, years, pages, seconds, summary, created_at "
                "FROM reports WHERE id=? AND owner=?",
                (report_id, owner),
            ).fetchone()
            if head is None:
                raise UnknownReportError(report_id)
            years = json.loads(head[3] or "[]")
            out: dict[str, Any] = {"report_id": report_id, "section": section}
            if section == "summary":
                sections = [
                    r[0]
                    for r in c.execute(
                        "SELECT DISTINCT section FROM report_values WHERE report_id=?", (report_id,)
                    )
                ]
                out.update(
                    source=head[0],
                    company=head[1],
                    unit=head[2],
                    years=years,
                    pages=head[4],
                    seconds=head[5],
                    created_at=head[7],
                    sections=[*sections, "facts", "checks", "review"],
                    **json.loads(head[6] or "{}"),
                )
                return out
            if section == "facts":
                rows = c.execute(
                    "SELECT key, value, page FROM report_facts WHERE report_id=? LIMIT ? OFFSET ?",
                    (report_id, limit, offset),
                ).fetchall()
                out["items"] = [{"key": r[0], "value": r[1], "page": r[2]} for r in rows]
            elif section == "checks":
                rows = c.execute(
                    "SELECT name, year_index, ok, detail FROM report_checks WHERE report_id=? "
                    "LIMIT ? OFFSET ?",
                    (report_id, limit, offset),
                ).fetchall()
                out["items"] = [
                    {
                        "check": r[0],
                        "year": _year(years, r[1]),
                        "ok": bool(r[2]),
                        "detail": r[3] or "",
                    }
                    for r in rows
                ]
            else:
                where = "status != 'ok'" if section == "review" else "section = ?"
                args: tuple[Any, ...] = (
                    (report_id,) if section == "review" else (report_id, section)
                )
                rows = c.execute(
                    "SELECT section, field, label, year_index, value, page, bbox, confidence, "
                    "status "
                    f"FROM report_values WHERE report_id=? AND {where} LIMIT ? OFFSET ?",
                    (*args, limit, offset),
                ).fetchall()
                out["items"] = [
                    {
                        "section": r[0],
                        "field": r[1],
                        "label": r[2],
                        "year": _year(years, r[3]),
                        "value": r[4],
                        "page": r[5],
                        "bbox": json.loads(r[6] or "null"),
                        "confidence": r[7],
                        "status": r[8],
                    }
                    for r in rows
                ]
            out["offset"] = offset
            out["next_offset"] = offset + limit if len(out["items"]) == limit else None
            return out

        return dict(self._run(read))


def _year(years: list[str], i: int) -> str:
    return years[i] if i < len(years) else str(i)
