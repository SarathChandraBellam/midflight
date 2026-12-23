from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp_tasks import call_tool_task

from midflight.app import build_server
from midflight.config import Settings
from midflight.docs import documents_available
from midflight.tasks.log import InMemoryTaskLog

pytestmark = pytest.mark.skipif(not documents_available(), reason="OCR not installed")


def _server(log: InMemoryTaskLog, tmp_path: Path) -> Any:
    return build_server(Settings(data_dir=str(tmp_path)), log=log)


async def _wait_for_ask(log: InMemoryTaskLog, task_id: str) -> dict[str, Any]:
    for _ in range(1200):
        await asyncio.sleep(0.1)
        if await log.latest("anonymous") != task_id:
            continue
        page = await log.read(task_id, "anonymous")
        asks = [r for r in page.records if r.kind == "ask"]
        if asks and page.state == "input_required":
            return {"ask_id": asks[-1].data["ask_id"], "text": asks[-1].text, "data": asks[-1].data}
    raise AssertionError("no question came")


async def test_clean_sample_reads_every_value_and_passes_checks(tmp_path: Path) -> None:
    log = InMemoryTaskLog()
    async with Client(_server(log, tmp_path)) as client:
        task = await call_tool_task(client, "extract_financials", {"source": "sample:apple-fy2025"})
        result = str((await task.result()).data)
        assert "Apple Inc. FY2025 (in millions)" in result
        assert "30 of 30 checks pass" in result
        rid = result.split("Report ")[1].split(".")[0]

        summary = (await client.call_tool("get_report", {"report_id": rid})).structured_content
        assert summary is not None
        assert summary["years"] == ["FY2025", "FY2024"]
        assert summary["to_review"] == 0

        bs = await client.call_tool(
            "get_report", {"report_id": rid, "section": "balance_sheet", "limit": 200}
        )
        items = {(i["field"], i["year"]): i for i in bs.structured_content["items"]}
        assert items[("total_assets", "FY2025")]["value"] == 359241
        assert items[("total_assets", "FY2025")]["page"] == 7
        assert len(items[("total_assets", "FY2025")]["bbox"]) == 4

        facts = await client.call_tool("get_report", {"report_id": rid, "section": "facts"})
        got = {f["key"]: f["value"] for f in facts.structured_content["items"]}
        assert got["ticker"] == "AAPL"
        assert got["auditor"] == "Ernst & Young LLP"
        assert got["employees_fte"] == "166000"

        page = await log.read(task.task_id, "anonymous")
        kinds = [r.kind for r in page.records]
        assert kinds.count("image") == 8
        assert "table" in kinds and "check" in kinds
        listed = (await client.call_tool("list_reports", {})).structured_content
        assert listed is not None


async def test_smudged_total_asks_and_uses_the_answer(tmp_path: Path) -> None:
    log = InMemoryTaskLog()
    async with Client(_server(log, tmp_path)) as client:
        task = await call_tool_task(
            client, "extract_financials", {"source": "sample:apple-fy2025-smudged"}
        )
        ask = await _wait_for_ask(log, task.task_id)
        assert "147,957" in ask["text"]
        assert "image_id" in ask["data"]
        answered: set[str] = set()
        result_task = asyncio.create_task(task.result())
        while not result_task.done():
            # Answer this question and any later ones (OCR on other machines may miss more).
            page = await log.read(task.task_id, "anonymous", limit=500)
            for r in page.records:
                if r.kind == "ask" and r.data["ask_id"] not in answered:
                    answered.add(r.data["ask_id"])
                    await client.call_tool(
                        "answer_task",
                        {
                            "task_id": task.task_id,
                            "ask_id": r.data["ask_id"],
                            "answer": "Use the computed total",
                        },
                    )
            await asyncio.sleep(0.2)
        result = str((await result_task).data)
        assert "set by you" in result
        found = re.search(r"(\d+) of (\d+) checks pass", result)
        assert found is not None
        if found.group(1) != found.group(2) or found.group(2) != "30":
            page = await log.read(task.task_id, "anonymous", limit=500)
            lines = [
                f"{r.kind}: {r.text}" for r in page.records if r.kind not in ("image", "table")
            ]
            raise AssertionError(result + "\n" + "\n".join(lines))


def test_a_missing_total_is_worked_out_from_its_parts() -> None:
    from midflight.docs.extract import run_checks
    from midflight.docs.pipeline import find_fix

    values: dict[str, list[float | None]] = {
        "total_current_liabilities": [10.0, 9.0],
        "total_non_current_liabilities": [5.0, 4.0],
        "total_liabilities": [None, 13.0],
        "total_shareholders_equity": [3.0, 2.0],
        "total_liabilities_and_equity": [18.0, 15.0],
    }
    failed = [c for c in run_checks(values, 0) if not c.ok]
    fix = find_fix(values, failed, 0)
    assert fix is not None
    assert fix.total_field == "total_liabilities"
    assert fix.computed == 15.0


def test_total_liabilities_skips_the_liabilities_and_equity_line() -> None:
    from midflight.docs.extract import extract_template
    from midflight.docs.ocr import Word

    def row(y: float, *texts: str) -> list[Word]:
        return [Word(t, 100.0 * i, y, 100.0 * i + 80, y + 20, 0.9) for i, t in enumerate(texts)]

    rows = [
        row(0, "Total", "non-current", "liabilities", "119,877", "131,638"),
        row(40, "Total", "liabilities", "and", "shareholders'", "equity", "359,241", "364,980"),
    ]
    got = {v.field: v.values for v in extract_template("balance_sheet", rows)}
    assert "total_liabilities" not in got
    assert got["total_liabilities_and_equity"] == [359241.0, 364980.0]


async def test_unknown_sample_and_private_url_are_refused(tmp_path: Path) -> None:
    async with Client(_server(InMemoryTaskLog(), tmp_path)) as client:
        for source in ("sample:nope", "http://127.0.0.1/a.pdf"):
            task = await call_tool_task(client, "extract_financials", {"source": source})
            with pytest.raises(Exception):  # noqa: B017 - the tool error type depends on the host
                await task.result()


async def test_reports_are_private_to_their_owner(tmp_path: Path) -> None:
    from midflight.docs.store import ReportStore, UnknownReportError

    store = ReportStore(tmp_path / "r.sqlite3")
    rid = store.save(
        owner="sub:a",
        task_id="t",
        source="s",
        company="C",
        unit="millions",
        years=["FY1", "FY0"],
        pages=1,
        seconds=1.0,
        summary={"values": 0},
        values=[],
        facts=[],
        checks=[],
    )
    assert store.get("sub:a", rid)["company"] == "C"
    with pytest.raises(UnknownReportError):
        store.get("sub:b", rid)
    assert store.list_reports("sub:b") == []
