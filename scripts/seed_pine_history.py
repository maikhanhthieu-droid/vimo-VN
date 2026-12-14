"""Seed verified multi-year macro/bond history for vimo-VN Pine models.

Collects real historical observations from public official endpoints:
- HNX Government Bond Yield Curve (1Y, 2Y, 3Y, 5Y, 7Y, 10Y)
- VBMA Weekly Bond & Money Market Reports (VNINBR overnight rate & yields)
- US Treasury Daily Yield Curve CSV (US02Y, US10Y)
- World Bank Vietnam macro series (CPI YoY, GDP YoY) + NSO history

Writes ``data/pine_macro_history.json`` so daily GitHub Actions runs only need
incremental updates.
"""

from __future__ import annotations

import csv
import html as html_mod
import json
import re
import socket
import ssl
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any

from pypdf import PdfReader

socket.setdefaulttimeout(8)


ROOT = Path(__file__).resolve().parents[1]
OUT_FILE = ROOT / "data" / "pine_macro_history.json"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

SSL_UNVERIFIED = ssl.create_default_context()
SSL_UNVERIFIED.check_hostname = False
SSL_UNVERIFIED.verify_mode = ssl.CERT_NONE

HNX_YIELD_URL = "https://hnx.vn/ModuleReportBonds/Bond_YieldCurve/SearchAndNextPageYieldCurveData"
VBMA_WEEKLY_URL = "https://vbma.org.vn/vi/reports/weekly"

HNX_TENOR_MAP = {
    "1 năm": "vn01y",
    "2 năm": "vn02y",
    "3 năm": "vn03y",
    "5 năm": "vn05y",
    "7 năm": "vn07y",
    "10 năm": "vn10y",
}

# Official SBV refinancing rate step schedule (public announcements).
SBV_REFINANCING_STEPS = [
    ("2018-01-01", 6.25),
    ("2019-09-16", 6.00),
    ("2020-03-17", 5.00),
    ("2020-05-13", 4.50),
    ("2020-10-01", 4.00),
    ("2022-09-23", 5.00),
    ("2022-10-25", 6.00),
    ("2023-04-03", 5.50),
    ("2023-05-25", 5.00),
    ("2023-06-19", 4.50),
]

# Federal Reserve upper-bound target rate step schedule (public FOMC).
FED_TARGET_STEPS = [
    ("2022-01-01", 0.25),
    ("2022-03-17", 0.50),
    ("2022-05-05", 1.00),
    ("2022-06-16", 1.75),
    ("2022-07-28", 2.50),
    ("2022-09-22", 3.25),
    ("2022-11-03", 4.00),
    ("2022-12-15", 4.50),
    ("2023-02-02", 4.75),
    ("2023-03-23", 5.00),
    ("2023-05-04", 5.25),
    ("2023-07-27", 5.50),
    ("2024-09-19", 5.00),
    ("2024-11-08", 4.75),
    ("2024-12-19", 4.50),
    ("2025-09-18", 4.25),
    ("2025-11-07", 4.00),
    ("2025-12-18", 3.75),
    ("2026-06-01", 4.25),
]


def _parse_vn_float(raw: str) -> float | None:
    s = str(raw or "").strip().rstrip("%").strip()
    if not s or s in {"-", "N/A", "NA"}:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.match(r"^\d{1,3}(\.\d{3})+$", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def fetch_hnx_yield_day(target_date: date) -> tuple[str, dict[str, float]] | None:
    """Fetch HNX par-yield curve for a single date."""
    body = urllib.parse.urlencode({"pDate": target_date.strftime("%d/%m/%Y")}).encode("utf-8")
    req = urllib.request.Request(
        HNX_YIELD_URL,
        data=body,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12, context=SSL_UNVERIFIED) as resp:
            html_txt = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return None
    if "Không tìm thấy dữ liệu" in html_txt or len(html_txt) < 400:
        return None
    tbody = re.search(r"<tbody>(.*?)</tbody>", html_txt, re.S | re.I)
    if not tbody:
        return None
    out: dict[str, float] = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", tbody.group(1), re.S | re.I):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 3:
            continue
        cells = [html_mod.unescape(re.sub(r"<[^>]+>", "", td).strip()) for td in tds]
        key = HNX_TENOR_MAP.get(cells[0].strip())
        if not key:
            continue
        val = _parse_vn_float(cells[2])
        if val is None and len(cells) > 3:
            val = _parse_vn_float(cells[3])
        if val is not None:
            out[key] = round(val, 4)
    if not out:
        return None
    return target_date.isoformat(), out


def collect_hnx_history(start_date: date, end_date: date, max_workers: int = 16) -> dict[str, dict[str, float]]:
    dates: list[date] = []
    cur = start_date
    while cur <= end_date:
        if cur.weekday() < 5:
            dates.append(cur)
        cur += timedelta(days=1)

    by_date: dict[str, dict[str, float]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(fetch_hnx_yield_day, dt): dt for dt in dates}
        for fut in as_completed(futures):
            res = fut.result()
            if res is not None:
                dt_iso, row = res
                by_date[dt_iso] = row
    return dict(sorted(by_date.items()))


def _vbma_pdf_urls(max_pages: int = 14) -> list[str]:
    def _fetch_page(page: int) -> list[str]:
        url = f"{VBMA_WEEKLY_URL}?page={page}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=6, context=SSL_UNVERIFIED) as resp:
                txt = resp.read().decode("utf-8", errors="ignore")
            return [
                urllib.parse.quote(urllib.parse.urljoin(VBMA_WEEKLY_URL, html_mod.unescape(href)), safe=":/?=&%")
                for href in re.findall(r'href=["\']([^"\']+\.pdf)["\']', txt, re.I)
            ]
        except Exception:
            return []

    seen: list[str] = []
    seen_set: set[str] = set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for batch in pool.map(_fetch_page, range(1, max_pages + 1)):
            for full in batch:
                if full not in seen_set:
                    seen_set.add(full)
                    seen.append(full)
    return seen


def _parse_vbma_pdf_url(pdf_url: str) -> tuple[str, float | None, dict[str, float]] | None:
    try:
        req = urllib.request.Request(pdf_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=8, context=SSL_UNVERIFIED) as resp:
            raw = resp.read(3_500_000)
        reader = PdfReader(BytesIO(raw))
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:6])
    except Exception:
        return None
    date_match = re.search(r"tính đến ngày\s+(\d{1,2})/(\d{1,2})/(20\d{2})", text, flags=re.I)
    if date_match:
        day, month, year = int(date_match.group(1)), int(date_match.group(2)), int(date_match.group(3))
    else:
        url_match = re.search(r"-\s*(\d{2})(\d{2})(20\d{2})", urllib.parse.unquote(pdf_url))
        if not url_match:
            return None
        day, month, year = int(url_match.group(1)), int(url_match.group(2)), int(url_match.group(3))
    as_of = f"{year:04d}-{month:02d}-{day:02d}"

    on_rate: float | None = None
    patterns = [
        r"lãi suất qua đêm ON\s+(?:tăng|giảm)\s+[\d,.]+\s*đcb\s+(?:lên|xuống)\s+mức\s+(\d+(?:[,.]\d+)?)%",
        r"lãi suất qua đêm ON\s+(?:và\s+1W\s+.*?ở\s+mức|đạt|ở\s+mức|giữ\s+nguyên\s+ở\s+mức|đứng\s+ở\s+mức)\s+(\d+(?:[,.]\d+)?)%",
        r"\bON\s+\d+(?:[,.]\d+)?\s+(\d+(?:[,.]\d+)?)\s+\d+(?:[,.]\d+)?",
        r"qua đêm ON[^%\n]{0,80}?(\d+(?:[,.]\d+)?)%",
    ]
    for pat in patterns:
        m = re.search(pat, text, flags=re.I)
        if m:
            val = _parse_vn_float(m.group(1))
            if val is not None and 0.0 <= val <= 20.0:
                on_rate = round(val, 4)
                break

    yields: dict[str, float] = {}
    pos = text.find("BIẾN ĐỘNG LỢI SUẤT PHÒNG GIAO DỊCH VBMA")
    if pos != -1:
        sec = text[pos : pos + 2500]
        dp = rf"0?{day}/0?{month}/{year}"
        cur = re.search(dp + r"\s+(?=(?:\d+(?:[,.]\d+)?%\s*){6,})", sec)
        if cur:
            vals = re.findall(r"(\d+(?:[,.]\d+)?)%", sec[cur.end() : cur.end() + 220])
            if len(vals) >= 6:
                tenors = ["vn01y", "vn02y", "vn03y", "vn05y", "vn07y", "vn10y"]
                for k, raw_v in zip(tenors, vals[:6]):
                    v = _parse_vn_float(raw_v)
                    if v is not None:
                        yields[k] = round(v, 4)

    if on_rate is None and not yields:
        return None
    return as_of, on_rate, yields


def collect_vbma_history(max_pages: int = 14, max_workers: int = 12) -> tuple[dict[str, float], dict[str, dict[str, float]]]:
    urls = _vbma_pdf_urls(max_pages=max_pages)
    print(f"  VBMA PDFs discovered: {len(urls)}", flush=True)
    on_rates: dict[str, float] = {}
    vbma_yields: dict[str, dict[str, float]] = {}
    pool = ThreadPoolExecutor(max_workers=max_workers)
    futures = [pool.submit(_parse_vbma_pdf_url, u) for u in urls]
    try:
        for fut in as_completed(futures, timeout=55):
            try:
                res = fut.result(timeout=1)
            except Exception:
                continue
            if res is None:
                continue
            as_of, on_rate, yields = res
            if on_rate is not None:
                on_rates[as_of] = on_rate
            if yields:
                vbma_yields[as_of] = yields
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return dict(sorted(on_rates.items())), dict(sorted(vbma_yields.items()))


def collect_us_treasury(years: list[int]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for yr in years:
        url = (
            f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
            f"daily-treasury-rates.csv/{yr}/all?type=daily_treasury_yield_curve"
            f"&field_tdr_date_value={yr}&page&_format=csv"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=15) as resp:
                txt = resp.read().decode("utf-8", errors="ignore")
        except Exception:
            continue
        reader = csv.DictReader(StringIO(txt))
        for row in reader:
            raw_dt = (row.get("Date") or "").strip()
            try:
                iso_dt = datetime.strptime(raw_dt, "%m/%d/%Y").date().isoformat()
            except ValueError:
                continue
            entry: dict[str, float] = {}
            for col, key in (("2 Yr", "us02y"), ("10 Yr", "us10y")):
                try:
                    val = float(row.get(col) or "")
                    entry[key] = round(val, 4)
                except ValueError:
                    pass
            if entry:
                out[iso_dt] = entry
    return dict(sorted(out.items()))


def collect_world_bank_annual(indicator: str) -> dict[str, float]:
    url = f"https://api.worldbank.org/v2/country/VNM/indicator/{indicator}?format=json&per_page=30"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows = payload[1] if isinstance(payload, list) and len(payload) > 1 else []
    except Exception:
        return {}
    out: dict[str, float] = {}
    for item in rows:
        val = item.get("value")
        yr = item.get("date")
        if isinstance(val, (int, float)) and yr:
            out[f"{yr}-12-31"] = round(float(val), 4)
    return dict(sorted(out.items()))


def main() -> None:
    end_dt = date.today()
    start_dt = date(2023, 1, 1)

    existing = json.loads(OUT_FILE.read_text(encoding="utf-8")) if OUT_FILE.exists() else {}
    if len(existing.get("hnx_yields") or {}) >= 500:
        hnx_yields = dict(existing["hnx_yields"])
        print(f"Reusing {len(hnx_yields)} cached HNX days.", flush=True)
    else:
        print(f"Fetching HNX yield curve {start_dt}..{end_dt}...", flush=True)
        hnx_yields = collect_hnx_history(start_dt, end_dt, max_workers=24)
        print(f"  HNX days: {len(hnx_yields)}", flush=True)

    print("Fetching VBMA weekly archive...", flush=True)
    vbma_on, vbma_yields = collect_vbma_history(max_pages=16, max_workers=10)
    print(f"  VBMA ON weeks: {len(vbma_on)}, yield snapshots: {len(vbma_yields)}", flush=True)

    if len(existing.get("us_treasury") or {}) >= 500:
        us_treasury = dict(existing["us_treasury"])
        print(f"Reusing {len(us_treasury)} cached US Treasury days.", flush=True)
    else:
        print("Fetching US Treasury daily yields (2022-2026)...", flush=True)
        us_treasury = collect_us_treasury([2022, 2023, 2024, 2025, 2026])
        print(f"  US Treasury days: {len(us_treasury)}", flush=True)

    print("Fetching World Bank annual VN CPI & GDP...", flush=True)
    wb_cpi = collect_world_bank_annual("FP.CPI.TOTL.ZG")
    wb_gdp = collect_world_bank_annual("NY.GDP.MKTP.KD.ZG")
    print(f"  WB CPI years: {len(wb_cpi)}, GDP years: {len(wb_gdp)}", flush=True)

    payload: dict[str, Any] = {
        "schema_version": "vimo.pine_macro_history.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "sources": {
            "hnx_yield_curve": HNX_YIELD_URL,
            "vbma_weekly": VBMA_WEEKLY_URL,
            "us_treasury": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/",
            "world_bank": "https://api.worldbank.org/v2/country/VNM/",
        },
        "hnx_yields": hnx_yields,
        "vbma_interbank_on": vbma_on,
        "vbma_yields": vbma_yields,
        "us_treasury": us_treasury,
        "sbv_policy_steps": SBV_REFINANCING_STEPS,
        "fed_target_steps": FED_TARGET_STEPS,
        "wb_cpi_annual": wb_cpi,
        "wb_gdp_annual": wb_gdp,
    }
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_FILE} ({OUT_FILE.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
