"""Public market, yield-curve, macro and stock-fundamental fetchers for Pine models.

All network fetchers degrade gracefully and never raise out of ``collect_pine_inputs``
so the core ``vimo-VN`` report remains resilient if an external endpoint throttles.
"""

from __future__ import annotations

import csv
import html as html_mod
import json
import math
import re
import ssl
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SEED_HISTORY_FILE = ROOT / "data" / "pine_macro_history.json"
EQUITY_CACHE_FILE = ROOT / "data" / "pine_equity_cache.json"
ROLLING_HISTORY_FILE = ROOT / "output" / "pine_history.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

SSL_UNVERIFIED = ssl.create_default_context()
SSL_UNVERIFIED.check_hostname = False
SSL_UNVERIFIED.verify_mode = ssl.CERT_NONE

VIETCAP_CHART_URL = "https://trading.vietcap.com.vn/api/chart/OHLCChart/gap-chart"
HNX_YIELD_URL = "https://hnx.vn/ModuleReportBonds/Bond_YieldCurve/SearchAndNextPageYieldCurveData"

MARKET_INDICES = ["VNINDEX", "VN30", "VN100", "VNALLSHARE", "VNMIDCAP", "VNSMALLCAP"]
SECTOR_INDICES = [
    "VNFIN",
    "VNFINSELECT",
    "VNIND",
    "VNIT",
    "VNREAL",
    "VNCONS",
    "VNCOND",
    "VNENE",
    "VNMAT",
    "VNHEAL",
    "VNUTI",
]

YAHOO_MACRO_SYMBOLS = {
    "us10y": "^TNX",
    "dxy": "DX-Y.NYB",
    "vix": "^VIX",
    "ukoil": "BZ=F",
    "usdjpy": "JPY=X",
    "usdvnd": "VND=X",
}

TV_BOND_TICKERS = [
    "TVC:VN01Y",
    "TVC:VN02Y",
    "TVC:VN03Y",
    "TVC:VN05Y",
    "TVC:VN07Y",
    "TVC:VN10Y",
    "TVC:US10Y",
    "TVC:US02Y",
    "TVC:JP10Y",
    "TVC:JP02Y",
    "TVC:DE10Y",
    "TVC:DE02Y",
    "TVC:GB10Y",
    "TVC:GB02Y",
    "TVC:AU10Y",
    "TVC:CA10Y",
]

TV_GLOBAL_TICKERS = [
    "ECONOMICS:VNINBR",
    "ECONOMICS:VNINTR",
    "ECONOMICS:VNIRYY",
    "ECONOMICS:VNGDPYY",
    "ECONOMICS:VNPPI",
    "ECONOMICS:USINTR",
    "TVC:DXY",
    "FX_IDC:USDVND",
    "FX_IDC:USDJPY",
    "CBOE:VIX",
    "TVC:UKOIL",
]

TV_STOCK_COLUMNS = [
    "name",
    "description",
    "sector",
    "industry",
    "close",
    "change",
    "Perf.W",
    "Perf.1M",
    "Perf.3M",
    "Perf.Y",
    "market_cap_basic",
    "price_earnings_ttm",
    "price_book_fq",
    "price_sales_ratio",
    "earnings_per_share_diluted_ttm",
    "earnings_per_share_basic_ttm",
    "book_value_per_share_fq",
    "total_revenue_ttm",
    "total_shares_outstanding_current",
    "return_on_equity",
    "return_on_assets",
    "return_on_invested_capital",
    "gross_margin",
    "operating_margin",
    "net_margin",
    "free_cash_flow_ttm",
    "debt_to_equity",
    "debt_to_assets",
    "current_ratio",
    "quick_ratio",
    "total_revenue_yoy_growth_ttm",
    "earnings_per_share_diluted_yoy_growth_ttm",
]

HNX_TENOR_MAP = {
    "1 năm": "vn01y",
    "2 năm": "vn02y",
    "3 năm": "vn03y",
    "5 năm": "vn05y",
    "7 năm": "vn07y",
    "10 năm": "vn10y",
}


def _http_json(
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 12,
) -> Any:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json,text/plain,*/*"}
    if headers:
        hdrs.update(headers)
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_vn_float(raw: str) -> float | None:
    s = str(raw or "").strip().rstrip("%").strip()
    if not s or s in {"-", "N/A", "NA"}:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.match(r"^\d{1,3}(\.\d{3})+$", s):
        s = s.replace(".", "")
    try:
        val = float(s)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def fetch_vietcap_ohlc(symbol: str, count_back: int = 1250, now: datetime | None = None) -> list[dict[str, Any]]:
    """Fetch daily OHLC bars for one HOSE symbol or index from Vietcap."""
    ref = now or datetime.now(timezone.utc)
    payload = {
        "timeFrame": "ONE_DAY",
        "symbols": [symbol],
        "to": int(ref.timestamp()),
        "countBack": count_back,
    }
    try:
        rows = _http_json(
            VIETCAP_CHART_URL,
            payload=payload,
            headers={
                "Origin": "https://trading.vietcap.com.vn",
                "Referer": "https://trading.vietcap.com.vn/",
            },
            timeout=15,
        )
    except Exception:
        return []
    if not isinstance(rows, list) or not rows:
        return []
    row = rows[0]
    ts_list = row.get("t") or []
    o_list = row.get("o") or []
    h_list = row.get("h") or []
    l_list = row.get("l") or []
    c_list = row.get("c") or []
    by_date: dict[str, dict[str, Any]] = {}
    for i, ts in enumerate(ts_list):
        try:
            dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).date().isoformat()
            close_v = float(c_list[i]) if i < len(c_list) and c_list[i] is not None else None
        except (TypeError, ValueError):
            continue
        if close_v is None or not math.isfinite(close_v) or close_v <= 0:
            continue
        high_v = float(h_list[i]) if i < len(h_list) and isinstance(h_list[i], (int, float)) else close_v
        low_v = float(l_list[i]) if i < len(l_list) and isinstance(l_list[i], (int, float)) else close_v
        open_v = float(o_list[i]) if i < len(o_list) and isinstance(o_list[i], (int, float)) else close_v
        by_date[dt] = {
            "date": dt,
            "open": open_v,
            "high": high_v if high_v > 0 else close_v,
            "low": low_v if low_v > 0 else close_v,
            "close": close_v,
        }
    return [by_date[k] for k in sorted(by_date)]


def fetch_yahoo_series(symbol: str, range_str: str = "5y") -> dict[str, float]:
    """Fetch daily close series from Yahoo Finance chart API."""
    encoded = urllib.parse.quote(symbol, safe="")
    for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{encoded}?range={range_str}&interval=1d"
        try:
            data = _http_json(url, timeout=12)
            res = data.get("chart", {}).get("result", [])
            if not res:
                continue
            ts_list = res[0].get("timestamp", [])
            closes = res[0].get("indicators", {}).get("quote", [{}])[0].get("close", [])
            out: dict[str, float] = {}
            for ts, c in zip(ts_list, closes):
                if isinstance(c, (int, float)) and math.isfinite(c):
                    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).date().isoformat()
                    out[dt] = round(float(c), 4)
            if out:
                return dict(sorted(out.items()))
        except Exception:
            continue
    return {}


def fetch_tv_scanner(market: str, tickers: list[str], columns: list[str]) -> dict[str, dict[str, Any]]:
    """Query TradingView public scanner endpoint for current snapshots."""
    url = f"https://scanner.tradingview.com/{market}/scan"
    try:
        data = _http_json(
            url,
            payload={"symbols": {"tickers": tickers}, "columns": columns},
            timeout=12,
        )
    except Exception:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in data.get("data", []):
        sym = row.get("s")
        vals = row.get("d") or []
        if sym and len(vals) == len(columns):
            out[sym] = dict(zip(columns, vals))
    return out


def fetch_tv_hose_stocks(limit: int = 60) -> list[dict[str, Any]]:
    """Fetch top liquid/large-cap HOSE stocks with financial valuation fields."""
    url = "https://scanner.tradingview.com/vietnam/scan"
    payload = {
        "filter": [
            {"left": "exchange", "operation": "equal", "right": "HOSE"},
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "market_cap_basic", "operation": "greater", "right": 3_000_000_000_000},
        ],
        "options": {"lang": "en"},
        "columns": TV_STOCK_COLUMNS,
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, limit],
    }
    try:
        data = _http_json(url, payload=payload, timeout=15)
    except Exception:
        return []
    stocks: list[dict[str, Any]] = []
    for row in data.get("data", []):
        vals = row.get("d") or []
        if len(vals) != len(TV_STOCK_COLUMNS):
            continue
        item = dict(zip(TV_STOCK_COLUMNS, vals))
        item["ticker_id"] = row.get("s")
        stocks.append(item)
    return stocks


def fetch_hnx_yield_day(target_date: date) -> dict[str, float] | None:
    body = urllib.parse.urlencode({"pDate": target_date.strftime("%d/%m/%Y")}).encode("utf-8")
    req = urllib.request.Request(
        HNX_YIELD_URL,
        data=body,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10, context=SSL_UNVERIFIED) as resp:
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
        val = _parse_vn_float(cells[2]) or (len(cells) > 3 and _parse_vn_float(cells[3]))
        if isinstance(val, float):
            out[key] = round(val, 4)
    return out or None


def fetch_us_treasury_year(year: int) -> dict[str, dict[str, float]]:
    url = (
        f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
        f"daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve"
        f"&field_tdr_date_value={year}&page&_format=csv"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=12) as resp:
            txt = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return {}
    out: dict[str, dict[str, float]] = {}
    for row in csv.DictReader(StringIO(txt)):
        try:
            iso_dt = datetime.strptime((row.get("Date") or "").strip(), "%m/%d/%Y").date().isoformat()
        except ValueError:
            continue
        entry: dict[str, float] = {}
        for col, key in (("2 Yr", "us02y"), ("10 Yr", "us10y")):
            try:
                entry[key] = round(float(row.get(col) or ""), 4)
            except ValueError:
                pass
        if entry:
            out[iso_dt] = entry
    return out


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _step_value_for_date(steps: list[list[Any]], target_date: str) -> float | None:
    chosen: float | None = None
    for dt_str, val in steps:
        if str(dt_str) <= target_date:
            chosen = float(val)
        else:
            break
    return chosen


def _merge_vimo_history(
    target: dict[str, dict[str, float]],
    vimo_cards: list[dict[str, Any]],
    vimo_history: dict[str, Any],
) -> None:
    """Fold verified vimo-VN series (interbank, CPI, yields) into daily/monthly maps."""
    series = vimo_history.get("series", {})
    key_map = {
        "interbank_rate": "vninbr",
        "govt_bond_yield": "vn10y",
        "cpi": "cpi_yoy",
        "fx_market_usd_vnd": "usdvnd",
        "us_10y_yield": "us10y",
        "dxy": "dxy",
        "oil_prices": "wti",
    }
    for vkey, pkey in key_map.items():
        bucket = target.setdefault(pkey, {})
        for pt in series.get(vkey, []):
            dt = str(pt.get("date") or "")[:10]
            val = pt.get("value")
            if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", dt) and isinstance(val, (int, float)):
                bucket[dt] = float(val)

    for card in vimo_cards:
        pkey = key_map.get(str(card.get("key") or ""))
        dt = str(card.get("as_of") or "")[:10]
        val = card.get("value")
        if pkey and re.fullmatch(r"20\d{2}-\d{2}-\d{2}", dt) and isinstance(val, (int, float)):
            target.setdefault(pkey, {})[dt] = float(val)


def collect_pine_inputs(
    *,
    now: datetime,
    vimo_cards: list[dict[str, Any]],
    vimo_history: dict[str, Any],
    fetch_live: bool = True,
) -> dict[str, Any]:
    """Gather seeded history, rolling cache, and live public API updates."""
    seed = _load_json(SEED_HISTORY_FILE)
    eq_cache = _load_json(EQUITY_CACHE_FILE)
    rolling = _load_json(ROLLING_HISTORY_FILE)

    # 1. Start with seeded multi-year macro & yield history
    hnx_yields: dict[str, dict[str, float]] = dict(seed.get("hnx_yields") or {})
    vbma_on: dict[str, float] = dict(seed.get("vbma_interbank_on") or {})
    us_treasury: dict[str, dict[str, float]] = dict(seed.get("us_treasury") or {})
    sbv_steps = list(seed.get("sbv_policy_steps") or [["2023-06-19", 4.5]])
    fed_steps = list(seed.get("fed_target_steps") or [["2026-06-01", 4.25]])
    wb_cpi_annual: dict[str, float] = dict(seed.get("wb_cpi_annual") or {})
    wb_gdp_annual: dict[str, float] = dict(seed.get("wb_gdp_annual") or {})

    # Overlay rolling snapshots accumulated on previous runs
    rolling_series: dict[str, dict[str, float]] = {
        str(k): {str(dt): float(v) for dt, v in vals.items() if isinstance(v, (int, float))}
        for k, vals in (rolling.get("daily_snapshots") or {}).items()
        if isinstance(vals, dict)
    }

    index_bars: dict[str, list[dict[str, Any]]] = {
        str(sym): list(bars)
        for sym, bars in (eq_cache.get("index_bars") or {}).items()
        if isinstance(bars, list)
    }
    for sym, bars in (rolling.get("index_bars") or {}).items():
        if isinstance(bars, list) and bars:
            merged = {b["date"]: b for b in index_bars.get(str(sym), []) if isinstance(b, dict) and b.get("date")}
            for b in bars:
                if isinstance(b, dict) and b.get("date"):
                    merged[b["date"]] = b
            index_bars[str(sym)] = [merged[k] for k in sorted(merged)[-1250:]]

    stock_bands: dict[str, dict[str, Any]] = {
        str(k): dict(v)
        for k, v in (eq_cache.get("stock_bands") or {}).items()
        if isinstance(v, dict)
    }
    yahoo_series: dict[str, dict[str, float]] = {}
    tv_bonds: dict[str, dict[str, Any]] = {}
    tv_global: dict[str, dict[str, Any]] = {}
    hose_stocks: list[dict[str, Any]] = []
    stock_bars: dict[str, list[dict[str, Any]]] = {}

    if fetch_live:
        all_indices = MARKET_INDICES + SECTOR_INDICES
        pool = ThreadPoolExecutor(max_workers=10)
        idx_futs = {
            pool.submit(
                fetch_vietcap_ohlc,
                sym,
                15 if len(index_bars.get(sym, [])) >= 200 else 1250,
                now,
            ): sym
            for sym in all_indices
        }
        yah_futs = {pool.submit(fetch_yahoo_series, ysym, "5y"): k for k, ysym in YAHOO_MACRO_SYMBOLS.items()}
        tv_bond_fut = pool.submit(
            fetch_tv_scanner,
            "bonds",
            TV_BOND_TICKERS,
            ["name", "close", "change", "Perf.W", "Perf.1M", "Perf.3M", "Perf.Y"],
        )
        tv_glob_fut = pool.submit(
            fetch_tv_scanner,
            "global",
            TV_GLOBAL_TICKERS,
            ["name", "close", "change", "Perf.W", "Perf.1M", "Perf.3M", "Perf.Y"],
        )
        tv_stock_fut = pool.submit(fetch_tv_hose_stocks, 60)
        ust_fut = pool.submit(fetch_us_treasury_year, now.year)

        # Incremental HNX days after latest seed/rolling date (up to last 5 weekdays)
        latest_hnx = max(hnx_yields.keys(), default=(now.date() - timedelta(days=7)).isoformat())
        check_dates: list[date] = []
        d_cur = max(date.fromisoformat(latest_hnx) + timedelta(days=1), now.date() - timedelta(days=7))
        while d_cur <= now.date():
            if d_cur.weekday() < 5:
                check_dates.append(d_cur)
            d_cur += timedelta(days=1)
        hnx_futs = {pool.submit(fetch_hnx_yield_day, dt): dt.isoformat() for dt in check_dates[-5:]}

        all_futs = (
            list(idx_futs) + list(yah_futs) + [tv_bond_fut, tv_glob_fut, tv_stock_fut, ust_fut] + list(hnx_futs)
        )
        try:
            for _ in as_completed(all_futs, timeout=25):
                pass
        except TimeoutError:
            pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        for fut, sym in idx_futs.items():
            if fut.done() and not fut.cancelled():
                try:
                    bars = fut.result(timeout=0)
                    if bars:
                        merged = {b["date"]: b for b in index_bars.get(sym, [])}
                        for b in bars:
                            merged[b["date"]] = b
                        index_bars[sym] = [merged[k] for k in sorted(merged)[-1250:]]
                except Exception:
                    pass
        for fut, key in yah_futs.items():
            if fut.done() and not fut.cancelled():
                try:
                    ser = fut.result(timeout=0)
                    if ser:
                        yahoo_series[key] = ser
                except Exception:
                    pass
        for target_ref, fut in (("bonds", tv_bond_fut), ("global", tv_glob_fut), ("stocks", tv_stock_fut), ("ust", ust_fut)):
            if fut.done() and not fut.cancelled():
                try:
                    val = fut.result(timeout=0)
                    if target_ref == "bonds":
                        tv_bonds = val
                    elif target_ref == "global":
                        tv_global = val
                    elif target_ref == "stocks":
                        hose_stocks = val
                    elif target_ref == "ust" and val:
                        us_treasury.update(val)
                except Exception:
                    pass
        for fut, dt_iso in hnx_futs.items():
            if fut.done() and not fut.cancelled():
                try:
                    res = fut.result(timeout=0)
                    if res:
                        hnx_yields[dt_iso] = res
                except Exception:
                    pass

        # Only fetch 5Y bars for stocks not already cached in pine_equity_cache.json
        missing_tickers = [
            str(s.get("name") or "")
            for s in hose_stocks[:60]
            if s.get("name") and str(s.get("name")) not in stock_bands
        ]
        if missing_tickers:
            spool = ThreadPoolExecutor(max_workers=8)
            sfuts = {spool.submit(fetch_vietcap_ohlc, tk, 1250, now): tk for tk in missing_tickers[:15]}
            try:
                for _ in as_completed(sfuts, timeout=15):
                    pass
            except TimeoutError:
                pass
            finally:
                spool.shutdown(wait=False, cancel_futures=True)
            for fut, tk in sfuts.items():
                if fut.done() and not fut.cancelled():
                    try:
                        bars = fut.result(timeout=0)
                        if bars:
                            stock_bars[tk] = bars
                    except Exception:
                        pass

    # Record today's live TradingView snapshots into rolling_series
    today_iso = now.date().isoformat()
    bond_key_map = {
        "TVC:VN01Y": "vn01y",
        "TVC:VN02Y": "vn02y",
        "TVC:VN03Y": "vn03y",
        "TVC:VN05Y": "vn05y",
        "TVC:VN07Y": "vn07y",
        "TVC:VN10Y": "vn10y",
        "TVC:US10Y": "us10y",
        "TVC:US02Y": "us02y",
        "TVC:JP10Y": "jp10y",
        "TVC:JP02Y": "jp02y",
        "TVC:DE10Y": "de10y",
        "TVC:DE02Y": "de02y",
        "TVC:GB10Y": "gb10y",
        "TVC:GB02Y": "gb02y",
        "TVC:AU10Y": "au10y",
        "TVC:CA10Y": "ca10y",
    }
    for tv_sym, k in bond_key_map.items():
        val = (tv_bonds.get(tv_sym) or {}).get("close")
        if isinstance(val, (int, float)) and math.isfinite(val):
            rolling_series.setdefault(k, {})[today_iso] = round(float(val), 4)

    glob_key_map = {
        "ECONOMICS:VNINBR": "vninbr",
        "ECONOMICS:VNINTR": "vnintr",
        "ECONOMICS:VNIRYY": "cpi_yoy",
        "ECONOMICS:VNGDPYY": "gdp_yoy",
        "ECONOMICS:VNPPI": "ppi",
        "ECONOMICS:USINTR": "usintr",
        "TVC:DXY": "dxy",
        "FX_IDC:USDVND": "usdvnd",
        "FX_IDC:USDJPY": "usdjpy",
        "CBOE:VIX": "vix",
        "TVC:UKOIL": "ukoil",
    }
    for tv_sym, k in glob_key_map.items():
        val = (tv_global.get(tv_sym) or {}).get("close")
        if isinstance(val, (int, float)) and math.isfinite(val):
            rolling_series.setdefault(k, {})[today_iso] = round(float(val), 4)

    # Fold verified vimo-VN cards & history (takes priority on exact VBMA/NSO dates)
    _merge_vimo_history(rolling_series, vimo_cards, vimo_history)

    # Persist rolling snapshot cache (keep last 1500 points per series)
    trimmed_rolling: dict[str, dict[str, float]] = {}
    for k, dt_map in rolling_series.items():
        keys = sorted(dt_map)[-1500:]
        trimmed_rolling[k] = {dt: dt_map[dt] for dt in keys}
    if fetch_live and trimmed_rolling:
        ROLLING_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        ROLLING_HISTORY_FILE.write_text(
            json.dumps(
                {
                    "updated_at_utc": now.isoformat(),
                    "daily_snapshots": trimmed_rolling,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    # Build unified daily dated dictionaries for each macro series
    daily_series: dict[str, dict[str, float]] = {
        "vn01y": {},
        "vn02y": {},
        "vn03y": {},
        "vn05y": {},
        "vn07y": {},
        "vn10y": {},
        "vninbr": {},
        "vnintr": {},
        "us02y": {},
        "us10y": {},
        "usintr": {},
        "usdvnd": {},
        "dxy": {},
        "vix": {},
        "ukoil": {},
        "usdjpy": {},
        "jp10y": {},
        "jp02y": {},
        "de10y": {},
        "de02y": {},
        "gb10y": {},
        "gb02y": {},
        "au10y": {},
        "ca10y": {},
    }

    for dt, row in hnx_yields.items():
        for k in ("vn01y", "vn02y", "vn03y", "vn05y", "vn07y", "vn10y"):
            if isinstance(row.get(k), (int, float)):
                daily_series[k][dt] = float(row[k])

    for dt, val in vbma_on.items():
        if isinstance(val, (int, float)):
            daily_series["vninbr"][dt] = float(val)

    for dt, row in us_treasury.items():
        for k in ("us02y", "us10y"):
            if isinstance(row.get(k), (int, float)):
                daily_series[k][dt] = float(row[k])

    for k, ser in yahoo_series.items():
        if k in daily_series:
            for dt, val in ser.items():
                daily_series[k].setdefault(dt, float(val))

    for k, dt_map in trimmed_rolling.items():
        if k in daily_series:
            daily_series[k].update(dt_map)

    # Populate step schedules for SBV & Fed policy across available VNINDEX dates
    vni_dates = [b["date"] for b in index_bars.get("VNINDEX", [])]
    for dt in vni_dates:
        sbv_val = _step_value_for_date(sbv_steps, dt)
        if sbv_val is not None:
            daily_series["vnintr"].setdefault(dt, sbv_val)
        fed_val = _step_value_for_date(fed_steps, dt)
        if fed_val is not None:
            daily_series["usintr"].setdefault(dt, fed_val)

    # Update latest date from rolling TV economics if present
    for k in ("vnintr", "usintr"):
        for dt, val in trimmed_rolling.get(k, {}).items():
            daily_series[k][dt] = val

    return {
        "as_of_date": today_iso,
        "index_bars": index_bars,
        "daily_series": {k: dict(sorted(v.items())) for k, v in daily_series.items()},
        "rolling_series": trimmed_rolling,
        "wb_cpi_annual": wb_cpi_annual,
        "wb_gdp_annual": wb_gdp_annual,
        "tv_bonds": tv_bonds,
        "tv_global": tv_global,
        "hose_stocks": hose_stocks,
        "stock_bars": stock_bars,
        "stock_bands": stock_bands,
    }
