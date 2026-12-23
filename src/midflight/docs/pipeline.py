"""extract_financials: read a scanned annual report into checked numbers, live in the view.

What the person sees while it runs: each page cleaned up with every word boxed,
the values it read as a table, the accounting checks turning green or red, and
a question with the cut-out of the page when a total doesn't add up.

What the model gets back: one short line with a report ID. Details come from
get_report by section, a page at a time, so nothing large lands in the chat.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from dataclasses import field as dc_field
from pathlib import Path
from typing import Any

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from midflight.config import Settings
from midflight.docs import extract as ex
from midflight.docs.ocr import PageScan, Word, crop, load_image, overlay, pdf_pages, scan_page
from midflight.docs.store import ReportStore, UnknownReportError
from midflight.sdk.identity import current_owner
from midflight.sdk.reporter import TaskReporter, report
from midflight.tasks.log import TaskLog
from midflight.tasks.urls import BlockedURLError, check_public_url

SAMPLES = Path(__file__).parent / "samples"
MAX_DOWNLOAD_BYTES = 25_000_000
MAX_PAGES = 40
MAX_QUESTIONS = 3
USE_COMPUTED = "Use the computed total"
FLAG = "Flag for review"

NAMES = {
    "income_statement": "Income statement",
    "balance_sheet": "Balance sheet",
    "segments": "Net sales by region",
    "products": "Net sales by product",
}


@dataclass
class Cell:
    section: str
    field: str
    label: str
    page: int
    values: list[float | None]
    words: list[Word | None]
    low: bool
    status: list[str] = dc_field(default_factory=lambda: ["ok", "ok"])


def value_key(v: ex.Value) -> str:
    return v.field if v.section in ex.TEMPLATES else f"{v.section}:{v.field}"


def sample_names() -> list[str]:
    return sorted(p.name for p in SAMPLES.iterdir() if p.is_dir())


async def fetch(url: str) -> bytes:
    """Download a public file, checking every redirect, up to the size limit."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
        for _ in range(5):
            await check_public_url(url)
            async with client.stream("GET", url, headers={"User-Agent": "midflight"}) as resp:
                if resp.is_redirect and "location" in resp.headers:
                    url = str(resp.url.join(resp.headers["location"]))
                    continue
                resp.raise_for_status()
                chunks: list[bytes] = []
                size = 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        raise ToolError("That file is over 25 MB.")
                    chunks.append(chunk)
                return b"".join(chunks)
    raise ToolError("Too many redirects.")


async def load_pages(source: str, max_pages: int) -> tuple[list[Any], list[str]]:
    """The page images for a source, and a name for each page."""
    if source.startswith("sample:"):
        name = source.removeprefix("sample:")
        folder = SAMPLES / name
        if name not in sample_names():
            raise ToolError(f"No sample called {name}. Samples: {', '.join(sample_names())}.")
        files = sorted(folder.glob("*.jpg"))[:max_pages]
        images = [await asyncio.to_thread(load_image, f.read_bytes()) for f in files]
        return images, [f.stem for f in files]
    try:
        data = await fetch(source)
    except BlockedURLError as exc:
        raise ToolError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise ToolError(f"Couldn't download that file: {exc}") from exc
    if data[:4] == b"%PDF":
        images = await asyncio.to_thread(pdf_pages, data, max_pages)
    else:
        try:
            images = [await asyncio.to_thread(load_image, data)]
        except Exception as exc:
            raise ToolError("That file isn't a PDF or a picture I can read.") from exc
    return images, [f"page {i + 1}" for i in range(len(images))]


def find_fix(
    values: dict[str, list[float | None]], failed: list[ex.CheckResult], year: int
) -> ex.CheckResult | None:
    """The one total that, set to what its parts add up to, clears the most failed checks."""
    before = sum(not c.ok for c in ex.run_checks(values, year))
    best: tuple[int, ex.CheckResult] | None = None
    for c in failed:
        if c.computed is None or c.total_field not in values:
            continue
        trial = {k: list(v) for k, v in values.items()}
        trial[c.total_field][year] = c.computed
        after = sum(not k.ok for k in ex.run_checks(trial, year))
        if after < before and (best is None or after < best[0]):
            best = (after, c)
    return best[1] if best else None


def box(w: Word | None) -> list[int] | None:
    return None if w is None else [round(w.x0), round(w.y0), round(w.x1), round(w.y1)]


def fmt(v: float | None) -> str:
    if v is None:
        return "?"
    return f"{v:,.2f}" if v != int(v) else f"{v:,.0f}"


class Run:
    """One extraction: the pages, the cells read from them, and the checks."""

    def __init__(self, r: TaskReporter) -> None:
        self.r = r
        self.cells: dict[str, Cell] = {}
        self.facts: dict[str, tuple[Any, int]] = {}
        self.scans: dict[int, PageScan] = {}
        self.unit = ""
        self.fixed = 0
        self.flagged: set[tuple[str, int]] = set()

    def values(self) -> dict[str, list[float | None]]:
        return {k: list(c.values) for k, c in self.cells.items()}

    async def read(self, index: int, name: str, image: Any, total: int) -> None:
        r = self.r
        await r.checkpoint()
        await r.step(f"Reading page {index + 1} of {total} ({name})")
        scan = await asyncio.to_thread(scan_page, image)
        page = await asyncio.to_thread(ex.read_page, scan.words)
        kinds = ", ".join(NAMES.get(t, t.replace("_", " ")) for t in page.types) or "no table"
        await r.log(f"{name}: straightened by {scan.deskew_deg}°, {len(scan.words)} words, {kinds}")
        self.unit = self.unit or page.unit
        for k, fv in page.facts.items():
            if fv is not None and k not in self.facts:
                self.facts[k] = (fv, index + 1)
        marks: list[tuple[Word, str]] = []
        rows: list[list[Any]] = []
        for v in page.values:
            key = value_key(v)
            if key in self.cells and any(x is not None for x in self.cells[key].values):
                continue
            cell = Cell(v.section, v.field, v.label, index + 1, v.values, v.words, v.low_confidence)
            for i, w in enumerate(v.words):
                if v.values[i] is None or (w is not None and w.conf < 0.6):
                    cell.status[i] = "review"
                if w is not None:
                    marks.append((w, cell.status[i]))
            self.cells[key] = cell
            rows.append(
                [
                    v.label[:40],
                    fmt(v.values[0]),
                    fmt(v.values[1]),
                    "review" if "review" in cell.status else "ok",
                ]
            )
        # A line the template expects but didn't find still gets a cell, so a missing
        # total can be worked out from its parts and asked about.
        for section in page.types:
            for fld, keys in ex.TEMPLATES.get(section, []):
                if fld not in self.cells:
                    self.cells[fld] = Cell(
                        section,
                        fld,
                        keys[0],
                        index + 1,
                        [None, None],
                        [None, None],
                        True,
                        ["review", "review"],
                    )
        if page.values:
            self.scans[index + 1] = scan
        await r.image(await asyncio.to_thread(overlay, scan, marks), caption=f"{name}: what I read")
        if rows:
            title = " / ".join(NAMES.get(t, t) for t in page.types if t in NAMES)
            await r.table(
                title, ["Line", "Latest year", "Year before", "Status"], rows, page=index + 1
            )
        await r.metric("pages", index + 1, total=total)
        await r.metric("values", sum(x is not None for c in self.cells.values() for x in c.values))

    async def settle(self, years: list[str]) -> list[ex.CheckResult]:
        """Run the checks; ask about a total that doesn't add up; flag what's left."""
        r = self.r
        await r.step("Checking that the totals add up")
        asked = 0
        for year in (0, 1):
            while True:
                values = self.values()
                failed = [c for c in ex.run_checks(values, year) if not c.ok]
                fix = find_fix(values, failed, year) if asked < MAX_QUESTIONS else None
                if fix is None or fix.computed is None:
                    break
                await r.checkpoint()
                cell = self.cells[fix.total_field]
                read = cell.values[year]
                scan = self.scans.get(cell.page)
                words = [w for w in cell.words if w is not None]
                picture = crop(scan, words) if scan and words else None
                seen = "couldn't read it" if read is None else f"read {fmt(read)}"
                answer = await r.ask(
                    f"{cell.label.capitalize()} ({years[year]}, page {cell.page}): I {seen}, but "
                    f"the lines above it add up to {fmt(fix.computed)}. Use {fmt(fix.computed)}?",
                    [USE_COMPUTED, FLAG],
                    default=FLAG,
                    image=picture,
                )
                asked += 1
                if answer == USE_COMPUTED:
                    cell.values[year] = fix.computed
                    cell.status[year] = "fixed"
                    self.fixed += 1
                    await r.log(
                        f"Set {cell.label} ({years[year]}) to {fmt(fix.computed)}, as you said"
                    )
                else:
                    cell.status[year] = "review"
                    self.flagged.add((fix.total_field, year))
                    break
        results = [c for y in (0, 1) for c in ex.run_checks(self.values(), y)]
        for c in results:  # a faint value that adds up with its neighbours is confirmed
            if c.ok:
                for f in c.fields:
                    part = self.cells.get(f)
                    if part and part.status[c.year] == "review" and (f, c.year) not in self.flagged:
                        part.status[c.year] = "ok"
        for c in results:
            await r.check(f"{c.name} ({years[c.year]})", c.ok, c.detail)
            if not c.ok and c.total_field in self.cells:
                self.cells[c.total_field].status[c.year] = (
                    "fixed" if self.cells[c.total_field].status[c.year] == "fixed" else "review"
                )
        return results


def register_pipeline(mcp: FastMCP, log: TaskLog, settings: Settings) -> None:
    store = ReportStore(Path(settings.data_dir) / "reports.sqlite3")

    @mcp.tool(task=True)
    async def extract_financials(source: str = "sample:apple-fy2025", max_pages: int = 20) -> str:
        """Read a scanned annual report (Form 10-K style) into checked financial data.

        `source` is a public https link to a PDF or picture, or a bundled sample:
        "sample:apple-fy2025" (Apple's FY2025 10-K pages, printed and scanned) or
        "sample:apple-fy2025-smudged" (the same with an ink blot, which triggers a question).
        Runs as a background task; call watch_task to see each page, the values and
        the checks live. Returns one line with a report ID; read details with get_report.
        """
        max_pages = max(1, min(max_pages, MAX_PAGES))
        started = time.time()
        owner = current_owner()
        async with report(log, title=f"Read financials from {source[:60]}") as r:
            await r.step("Getting the pages")
            images, names = await load_pages(source, max_pages)
            if not images:
                raise ToolError("That source has no pages.")
            run = Run(r)
            for i, (image, name) in enumerate(zip(images, names, strict=True)):
                await run.read(i, name, image, len(images))
            fye = run.facts.get("fiscal_year_end", (None, 0))[0]
            year = int(str(fye)[-4:]) if fye and str(fye)[-4:].isdigit() else None
            years = [f"FY{year}", f"FY{year - 1}"] if year else ["latest year", "year before"]
            checks = await run.settle(years)
            await r.step("Saving the report")
            n_values = sum(x is not None for c in run.cells.values() for x in c.values)
            review = sum(s == "review" for c in run.cells.values() for s in c.status)
            passed = sum(c.ok for c in checks)
            summary = {
                "values": n_values,
                "facts": len(run.facts),
                "checks_passed": passed,
                "checks": len(checks),
                "fixed_by_you": run.fixed,
                "to_review": review,
            }
            company = run.facts.get("company_name", (None, 0))[0]
            rid = await asyncio.to_thread(
                store.save,
                owner=owner,
                task_id=r.task_id,
                source=source,
                company=None if company is None else str(company),
                unit=run.unit,
                years=years,
                pages=len(images),
                seconds=round(time.time() - started, 1),
                summary=summary,
                values=[
                    {
                        "section": c.section,
                        "field": c.field,
                        "label": c.label,
                        "year_index": i,
                        "value": c.values[i],
                        "page": c.page,
                        "bbox": box(c.words[i]),
                        "confidence": None if c.words[i] is None else c.words[i].conf,  # type: ignore[union-attr]
                        "status": c.status[i],
                    }
                    for c in run.cells.values()
                    for i in (0, 1)
                ],
                facts=[{"key": k, "value": v, "page": p} for k, (v, p) in run.facts.items()],
                checks=[
                    {"name": c.name, "year_index": c.year, "ok": c.ok, "detail": c.detail}
                    for c in checks
                ],
            )
            await r.metric("checks passed", passed, total=len(checks))
            await r.log(f"Saved as {rid}")
        if r.cancelled:
            return f"Reading {source}: {r.stopped_summary}"
        name = company or "The document"
        unit = f" (in {run.unit})" if run.unit else ""
        extra = []
        if run.fixed:
            extra.append(f"{run.fixed} total set by you")
        if review:
            extra.append(f"{review} to review")
        tail = f", {', '.join(extra)}" if extra else ""
        return (
            f"{name} {years[0]}{unit}: {n_values} values and {len(run.facts)} facts read, "
            f"{passed} of {len(checks)} checks pass{tail}. Report {rid}. "
            "Call get_report for a section (summary, income_statement, balance_sheet, segments, "
            "products, facts, checks, review)."
        )

    @mcp.tool
    async def get_report(
        report_id: str, section: str = "summary", offset: int = 0, limit: int = 50
    ) -> dict[str, Any]:
        """Read one section of a report from extract_financials, a page at a time.

        Sections: summary, income_statement, balance_sheet, segments, products, facts,
        checks, and review (values that are flagged or were set by hand).
        Each value comes with its page and box on the page, so it can be traced back.
        """
        try:
            return await asyncio.to_thread(
                store.get, current_owner(), report_id, section, offset, limit
            )
        except UnknownReportError as exc:
            raise ToolError(f"No report {report_id} for you.") from exc

    @mcp.tool
    async def list_reports(limit: int = 10) -> list[dict[str, Any]]:
        """List your reports from extract_financials, newest first."""
        return await asyncio.to_thread(store.list_reports, current_owner(), limit)
