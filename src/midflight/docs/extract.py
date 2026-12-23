"""From OCR words to rows, statement values, business facts and accounting checks.

The template covers a US annual report (Form 10-K): the cover, the balance
sheet, the income statement, net sales by segment and by product, employees,
holders and buybacks, and the auditor's report. Fields are matched in page
order, with spaces ignored, because OCR engines often drop them.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from midflight.docs.ocr import Word

NUM = re.compile(r"\(?-?\$?\d[\d,]*(?:\.\d+)?\)?")
YEAR = re.compile(r"\b(19|20)\d{2}\b")

PAGE_TYPES: dict[str, list[str]] = {
    "cover": ["commission file number", "exact name of registrant"],
    "income_statement": ["statements of operations", "statements of income"],
    "balance_sheet": ["balance sheets", "balance sheet"],
    "segments": ["by reportable segment", "segment operating performance"],
    "products": ["net sales by category", "products and services performance"],
    "employees": ["full-time equivalent employees", "human capital"],
    "holders": ["shareholders of record", "holders of record"],
    "auditor": ["auditor since"],
}

# section -> ordered (field, label keywords). Columns hold the two latest years.
TEMPLATES: dict[str, list[tuple[str, list[str]]]] = {
    "income_statement": [
        ("net_sales_products", ["products"]),
        ("net_sales_services", ["services"]),
        ("total_net_sales", ["total net sales", "total revenue"]),
        ("cost_products", ["products"]),
        ("cost_services", ["services"]),
        ("total_cost_of_sales", ["total cost of sales"]),
        ("gross_margin", ["gross margin", "gross profit"]),
        ("research_and_development", ["research and development"]),
        ("sga", ["selling, general"]),
        ("total_operating_expenses", ["total operating expenses"]),
        ("operating_income", ["operating income"]),
        ("other_income_net", ["other income"]),
        ("income_before_taxes", ["income before provision", "income before income taxes"]),
        ("income_taxes", ["provision for income taxes"]),
        ("net_income", ["net income"]),
        ("eps_basic", ["basic"]),
        ("eps_diluted", ["diluted"]),
        ("shares_basic_thousands", ["basic"]),
        ("shares_diluted_thousands", ["diluted"]),
    ],
    "balance_sheet": [
        ("cash", ["cash and cash equivalents"]),
        ("marketable_securities_current", ["marketable securities"]),
        ("accounts_receivable", ["accounts receivable"]),
        ("vendor_non_trade_receivables", ["vendor non-trade"]),
        ("inventories", ["inventories"]),
        ("other_current_assets", ["other current assets"]),
        ("total_current_assets", ["total current assets"]),
        ("marketable_securities_non_current", ["marketable securities"]),
        ("ppe_net", ["property, plant"]),
        ("other_non_current_assets", ["other non-current assets"]),
        ("total_non_current_assets", ["total non-current assets"]),
        ("total_assets", ["total assets"]),
        ("accounts_payable", ["accounts payable"]),
        ("other_current_liabilities", ["other current liabilities"]),
        ("deferred_revenue", ["deferred revenue"]),
        ("commercial_paper", ["commercial paper"]),
        ("term_debt_current", ["term debt"]),
        ("total_current_liabilities", ["total current liabilities"]),
        ("term_debt_non_current", ["term debt"]),
        ("other_non_current_liabilities", ["other non-current liabilities"]),
        ("total_non_current_liabilities", ["total non-current liabilities"]),
        ("total_liabilities", ["total liabilities"]),
        ("common_stock_apic", ["authorized", "paid-in capital"]),
        ("accumulated_deficit", ["accumulated deficit", "retained earnings"]),
        ("aoci", ["accumulated other comprehensive"]),
        ("total_shareholders_equity", ["total shareholders"]),
        ("total_liabilities_and_equity", ["total liabilities and shareholders"]),
    ],
}
# A row whose label has one of these words isn't the field, even if the key matches.
EXCLUDE: dict[str, list[str]] = {
    "total_liabilities": ["equity", "shareholders"],
    "total_assets": ["current"],
    "net_income": ["per share"],
}
NCOLS = {"income_statement": 3, "balance_sheet": 2, "segments": 3, "products": 3}

# (name, parts, total). A part starting with "-" is subtracted.
CHECKS: list[tuple[str, list[str], str]] = [
    ("Balance sheet balances", ["total_assets"], "total_liabilities_and_equity"),
    (
        "Current assets add up",
        [
            "cash",
            "marketable_securities_current",
            "accounts_receivable",
            "vendor_non_trade_receivables",
            "inventories",
            "other_current_assets",
        ],
        "total_current_assets",
    ),
    (
        "Non-current assets add up",
        ["marketable_securities_non_current", "ppe_net", "other_non_current_assets"],
        "total_non_current_assets",
    ),
    ("Total assets add up", ["total_current_assets", "total_non_current_assets"], "total_assets"),
    (
        "Current liabilities add up",
        [
            "accounts_payable",
            "other_current_liabilities",
            "deferred_revenue",
            "commercial_paper",
            "term_debt_current",
        ],
        "total_current_liabilities",
    ),
    (
        "Liabilities add up",
        ["total_current_liabilities", "total_non_current_liabilities"],
        "total_liabilities",
    ),
    (
        "Equity adds up",
        ["common_stock_apic", "accumulated_deficit", "aoci"],
        "total_shareholders_equity",
    ),
    (
        "Liabilities plus equity",
        ["total_liabilities", "total_shareholders_equity"],
        "total_liabilities_and_equity",
    ),
    ("Net sales add up", ["net_sales_products", "net_sales_services"], "total_net_sales"),
    ("Gross margin", ["total_net_sales", "-total_cost_of_sales"], "gross_margin"),
    ("Operating income", ["gross_margin", "-total_operating_expenses"], "operating_income"),
    ("Net income", ["income_before_taxes", "-income_taxes"], "net_income"),
    ("Segments add up", ["segments:*"], "segments:total"),
    ("Products add up", ["products:*"], "products:total"),
    ("Segments match income statement", ["segments:total"], "total_net_sales"),
]

AUDIT_FIRMS = [
    "Ernst & Young LLP",
    "Deloitte & Touche LLP",
    "KPMG LLP",
    "PricewaterhouseCoopers LLP",
    "Grant Thornton LLP",
    "BDO USA, P.C.",
    "RSM US LLP",
    "Crowe LLP",
    "Moss Adams LLP",
]


@dataclass
class Value:
    section: str
    field: str
    values: list[float | None]  # [latest year, year before]
    words: list[Word | None]
    label: str = ""
    low_confidence: bool = False


@dataclass
class PageResult:
    types: list[str]
    unit: str = ""
    years: list[str] = field(default_factory=list)
    values: list[Value] = field(default_factory=list)
    facts: dict[str, str | int | None] = field(default_factory=dict)


def norm(s: str) -> str:
    s = (
        s.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    return re.sub(r"\s+", " ", s).strip()


def rows_of(words: list[Word]) -> list[list[Word]]:
    """Group words into lines by their vertical centre."""
    if not words:
        return []
    hs = sorted(w.y1 - w.y0 for w in words)
    tol = 0.6 * hs[len(hs) // 2]
    rows: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (w.y0 + w.y1) / 2):
        yc = (w.y0 + w.y1) / 2
        if rows:
            r = rows[-1]
            if abs(yc - sum((t.y0 + t.y1) / 2 for t in r) / len(r)) <= tol:
                r.append(w)
                continue
        rows.append([w])
    return [sorted(r, key=lambda w: w.x0) for r in rows]


def to_number(tok: str) -> float | None:
    neg = tok.startswith("(") and tok.endswith(")")
    t = tok.strip("()$").replace("$", "").replace(",", "")
    if not t or t in "-.":
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def row_numbers(row: list[Word], values_only: bool = False) -> list[tuple[float, Word]]:
    """Numbers in a row, without percentages. values_only skips numbers inside the label."""
    nums: list[tuple[float, Word]] = []
    last_word_x = max((w.x1 for w in row if re.search(r"[A-Za-z]{2}", w.text)), default=-1.0)
    for i, w in enumerate(row):
        if values_only and w.x0 < last_word_x:
            continue
        text = norm(w.text)
        for m in NUM.finditer(text):
            after = text[m.end() : m.end() + 2]
            nxt = row[i + 1].text if i + 1 < len(row) else ""
            if "%" in after or (m.end() == len(text) and nxt.startswith("%")):
                continue
            tok = m.group()
            if values_only and re.fullmatch(r"\(?\d{1,3}\.\d{3}\)?", tok):
                tok = tok.replace(".", ",")  # a comma read as a dot in a table of millions
            v = to_number(tok)
            if v is not None:
                nums.append((v, w))
    return nums


def label_of(row: list[Word]) -> str:
    return norm(" ".join(w.text for w in row)).lower()


def clean_label(row: list[Word]) -> str:
    """The words of a row's label, without numbers, currency signs or OCR noise."""
    words = [w.text for w in row if re.fullmatch(r"[A-Za-z][A-Za-z'\u2019,\-&().:]*", w.text)]
    return norm(" ".join(words)).rstrip(":,").lower()


def classify(text: str) -> list[str]:
    t = text.lower().replace(" ", "")
    return [k for k, keys in PAGE_TYPES.items() if any(x.replace(" ", "") in t for x in keys)]


def column_centres(rows: list[list[Word]], ncols: int) -> list[float]:
    """Where the value columns sit, from rows that have a full set of numbers."""
    xs: list[list[float]] = [[] for _ in range(ncols)]
    for r in rows:
        nums = row_numbers(r, values_only=True)
        if len(nums) == ncols:
            for i, (_, w) in enumerate(nums):
                xs[i].append((w.x0 + w.x1) / 2)
    return [sorted(c)[len(c) // 2] for c in xs if c] if all(xs) else []


def pick_two(
    nums: list[tuple[float, Word]], ncols: int, centres: list[float]
) -> tuple[list[float | None], list[Word | None]]:
    """The latest two years from a row's value cells, placed by column when some are missing."""
    vals: list[float | None] = [None, None]
    words: list[Word | None] = [None, None]
    if len(nums) >= ncols or not centres:
        chosen = nums[-ncols:][:2] if len(nums) >= ncols else nums[:2]
        for i, (v, w) in enumerate(chosen):
            vals[i], words[i] = v, w
        return vals, words
    for v, w in nums:
        x = (w.x0 + w.x1) / 2
        col = min(range(len(centres)), key=lambda c: abs(centres[c] - x))
        if col < 2:
            vals[col], words[col] = v, w
    return vals, words


def extract_template(section: str, rows: list[list[Word]]) -> list[Value]:
    ncols = NCOLS[section]
    centres = column_centres(rows, ncols)
    found: list[Value] = []
    ptr = 0
    for fld, keys in TEMPLATES[section]:
        for j in range(ptr, len(rows)):
            lab = label_of(rows[j]).replace(" ", "")
            if any(x.replace(" ", "") in lab for x in EXCLUDE.get(fld, [])):
                continue
            if any(k.replace(" ", "") in lab for k in keys):
                nums = row_numbers(rows[j], values_only=True)
                if (
                    not nums
                    and j + 1 < len(rows)
                    and not re.search(r"[a-z]{3}", label_of(rows[j + 1]))
                ):
                    nums = row_numbers(rows[j + 1], values_only=True)
                if not nums:
                    continue
                vals, words = pick_two(nums, ncols, centres)
                low = any(w is not None and w.conf < 0.6 for w in words)
                found.append(Value(section, fld, vals, words, clean_label(rows[j]), low))
                ptr = j + 1
                break
    return found


def extract_list_table(section: str, rows: list[list[Word]]) -> list[Value]:
    """A table of named lines that ends in a total, such as net sales by region."""
    ncols = NCOLS[section]
    centres = column_centres(rows, ncols)
    out: list[Value] = []
    started = False
    for r in rows:
        lab = label_of(r)
        if not started:
            started = len(YEAR.findall(lab)) >= 2 and len(row_numbers(r, values_only=True)) == 0
            if (
                not started
                and len(row_numbers(r, values_only=True)) >= ncols
                and re.search(r"[a-z]{3}", lab)
            ):
                started = True
            else:
                continue
        nums = row_numbers(r, values_only=True)
        name = re.sub(r"[^a-z ]", "", lab).strip()
        if not nums or not name or set(name.split()) <= {"change", "and"}:
            continue
        if all(v == int(v) and 1990 <= v <= 2100 for v, _ in nums):
            continue  # a header of years
        vals, words = pick_two(nums, ncols, centres)
        is_total = name.startswith("total")
        key = "total" if is_total else re.sub(r"\s+", "_", name)[:40]
        low = any(w is not None and w.conf < 0.6 for w in words)
        out.append(Value(section, key, vals, words, clean_label(r) or lab, low))
        if is_total:
            break
    return out


def first(rx: str, text: str) -> str | None:
    m = re.search(rx.replace(" ?", " ").replace(" ", r"\s*"), text, re.I)
    return m.group(1).strip() if m else None


def to_int(s: str | None) -> int | None:
    d = re.sub(r"[^\d]", "", s or "")
    return int(d) if d else None


def extract_facts(types: list[str], rows: list[list[Word]]) -> dict[str, str | int | None]:
    lines = [norm(" ".join(w.text for w in r)) for r in rows]
    flat = " ".join(lines)
    f: dict[str, str | int | None] = {}
    if "cover" in types:
        for i, line in enumerate(lines):
            low = line.lower()
            if "exact name of registrant" in low and i > 0:
                f["company_name"] = lines[i - 1]
            if "state or other" in low and i > 0:
                f["state_of_incorporation"] = re.sub(r"[\d\-]+", "", lines[i - 1]).strip() or None
            if "address of principal" in low and i > 0:
                f["hq_city"] = lines[i - 1].split(",")[0].replace("One Apple Park Way", "").strip()
            if "par value" in low and "common stock" in low:
                tick = [
                    w
                    for w in re.findall(r"\b[A-Z]{1,5}\b", line)
                    if w not in {"LLC", "THE", "NYSE"}
                ]
                f["ticker"] = tick[0] if tick else None
        f["fiscal_year_end"] = first(r"fiscal year ended\s+([A-Z][a-z]+ \d{1,2}, ?\d{4})", flat)
        f["exchange"] = first(r"(The (?:Nasdaq|New York) Stock (?:Market|Exchange)(?: LLC)?)", flat)
        f["commission_file_number"] = first(r"Commission File Number[:.]?\s*(\d[\d\-]+\d)", flat)
    if "employees" in types:
        f["employees_fte"] = to_int(first(r"approximately\s+([\d,]+)\s+full-time", flat))
        f["employees_as_of"] = first(
            r"As of\s+([A-Z][a-z]+ \d{1,2}, ?\d{4}),\s*the\s+Company had", flat
        )
    if "holders" in types:
        f["shareholders_of_record"] = to_int(
            first(r"there were\s+([\d,]+)\s+(?:share|stock)holders", flat)
        )
        f["holders_as_of"] = first(r"As of\s+([A-Z][a-z]+ \d{1,2}, ?\d{4}),\s*there were", flat)
        tots = [r for r in rows if norm(r[0].text).lower() == "total" and row_numbers(r)]
        if tots:
            nums = [int(v) for v, _ in row_numbers(tots[-1])]
            f["q4_shares_repurchased_thousands"] = nums[0] if nums else None
            f["remaining_buyback_authorization_millions"] = nums[-1] if len(nums) > 1 else None
    if "auditor" in types:
        raw = first(r"/s/\s*([A-Z][\w&.,' ]+?LLP)", flat)
        hit = difflib.get_close_matches(raw or "", AUDIT_FIRMS, n=1, cutoff=0.8)
        f["auditor"] = hit[0] if hit else raw
        f["auditor_since"] = to_int(first(r"auditor since\s+(\d{4})", flat))
        f["audit_report_date"] = first(
            r"[A-Z][a-z]+, [A-Z][a-z]+\s+([A-Z][a-z]+ \d{1,2}, ?\d{4})\s*$", flat
        )
        f["audit_city"] = first(
            r"([A-Z][a-z]+(?: [A-Z][a-z]+)?, [A-Z][a-z]+)\s+[A-Z][a-z]+ \d{1,2}, ?\d{4}\s*$", flat
        )
    return f


def read_page(words: list[Word]) -> PageResult:
    rows = rows_of(words)
    text = "\n".join(label_of(r) for r in rows)
    res = PageResult(classify(text))
    m = re.search(r"in (millions|thousands|billions)", text)
    res.unit = m.group(1) if m else ""
    for section in ("income_statement", "balance_sheet"):
        if section in res.types:
            res.values += extract_template(section, rows)
    for section in ("segments", "products"):
        if section in res.types:
            res.values += extract_list_table(section, rows)
    res.facts = extract_facts(res.types, rows)
    return res


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    total_field: str = ""
    computed: float | None = None
    year: int = 0
    fields: list[str] = field(default_factory=list)


def run_checks(values: dict[str, list[float | None]], year: int = 0) -> list[CheckResult]:
    """Check that totals add up, for one year (0 = latest)."""
    out: list[CheckResult] = []
    for name, parts, total in CHECKS:
        if parts[0].endswith(":*"):
            prefix = parts[0][:-1]
            names = [k for k in values if k.startswith(prefix) and k != total]
        else:
            names = [p.lstrip("-") for p in parts]
        if not names or total not in values:
            continue  # this report has no such table
        missing = [n for n in names if n not in values or values[n][year] is None]
        if missing:
            out.append(
                CheckResult(name, False, f"couldn't read {', '.join(missing)}", total, None, year)
            )
            continue
        s = 0.0
        for p in parts if not parts[0].endswith(":*") else names:
            v = values[p.lstrip("-")][year]
            assert v is not None
            s += -v if p.startswith("-") else v
        tv = values[total][year]
        if tv is None:
            out.append(CheckResult(name, False, "couldn't read the total", total, s, year))
            continue
        ok = abs(s - tv) < 0.5
        out.append(
            CheckResult(
                name, ok, "" if ok else f"off by {s - tv:,.0f}", total, s, year, [*names, total]
            )
        )
    return out
