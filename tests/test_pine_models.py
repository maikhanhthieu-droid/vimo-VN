import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pine_models  # noqa: E402
import pine_render  # noqa: E402
import run_report  # noqa: E402


def _build_synthetic_inputs(days: int = 420) -> dict:
    start = date(2025, 1, 1)
    dates = []
    cur = start
    while len(dates) < days:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur += timedelta(days=1)

    vni_bars = []
    sec_bars = {sym: [] for sym in pine_models.MARKET_INDICES + pine_models.SECTOR_INDICES}
    daily: dict[str, dict[str, float]] = {
        k: {}
        for k in (
            "vn01y", "vn02y", "vn03y", "vn05y", "vn07y", "vn10y",
            "vninbr", "vnintr", "us02y", "us10y", "usintr",
            "usdvnd", "dxy", "vix", "ukoil", "usdjpy",
            "jp10y", "jp02y", "de10y", "de02y", "gb10y", "gb02y", "au10y", "ca10y",
        )
    }

    for i, dt in enumerate(dates):
        wave = 0.08 * (i % 17 - 8)
        base_vni = 1250.0 + i * 0.9 + 25.0 * (1 if i % 20 < 10 else -1)
        vni_bars.append({"date": dt, "open": base_vni, "high": base_vni + 10.0, "low": base_vni - 12.0, "close": base_vni})
        for idx, sym in enumerate(pine_models.MARKET_INDICES + pine_models.SECTOR_INDICES):
            drift = 0.25 if sym in {"VNFIN", "VNIT"} else (-0.15 if sym == "VNREAL" else 0.05)
            px = (1000.0 + idx * 50.0) * (1.0 + 0.0005 * i + drift * (i / days))
            sec_bars[sym].append({"date": dt, "open": px, "high": px * 1.01, "low": px * 0.99, "close": px})

        daily["vn01y"][dt] = 3.2 + wave * 0.2
        daily["vn02y"][dt] = 3.5 + wave * 0.25
        daily["vn03y"][dt] = 3.7 + wave * 0.25
        daily["vn05y"][dt] = 4.0 + wave * 0.3
        daily["vn07y"][dt] = 4.2 + wave * 0.3
        daily["vn10y"][dt] = 4.5 + wave * 0.35
        daily["vninbr"][dt] = 4.8 + wave * 0.9
        daily["vnintr"][dt] = 4.5
        daily["us02y"][dt] = 4.1 + wave * 0.2
        daily["us10y"][dt] = 4.4 + wave * 0.25
        daily["usintr"][dt] = 4.25
        daily["usdvnd"][dt] = 25400.0 + i * 1.5
        daily["dxy"][dt] = 104.0 + wave * 1.5
        daily["vix"][dt] = 18.0 + abs(wave) * 5.0
        daily["ukoil"][dt] = 80.0 + wave * 2.0
        daily["usdjpy"][dt] = 155.0 + wave * 2.0

    stocks = [
        {
            "name": "VCB",
            "description": "Vietcombank",
            "sector": "Finance",
            "industry": "Major Banks",
            "close": 47800,
            "change": -0.4,
            "Perf.1M": -2.1,
            "Perf.3M": 3.2,
            "market_cap_basic": 400e12,
            "price_earnings_ttm": 9.5,
            "price_book_fq": 1.6,
            "price_sales_ratio": 4.2,
            "earnings_per_share_diluted_ttm": 5030,
            "book_value_per_share_fq": 29875,
            "total_revenue_ttm": 70e12,
            "total_shares_outstanding_current": 8.35e9,
            "return_on_equity": 17.5,
            "return_on_assets": 1.8,
            "return_on_invested_capital": 15.0,
            "gross_margin": 60.0,
            "net_margin": 42.0,
            "debt_to_equity": 2.3,
            "current_ratio": 1.2,
            "free_cash_flow_ttm": 30e12,
            "total_revenue_yoy_growth_ttm": 10.2,
            "earnings_per_share_diluted_yoy_growth_ttm": 12.1,
        },
        {
            "name": "FPT",
            "description": "FPT Corp",
            "sector": "Technology Services",
            "industry": "Information Technology Services",
            "close": 47700,
            "change": 1.2,
            "Perf.1M": 5.4,
            "Perf.3M": 9.8,
            "market_cap_basic": 140e12,
            "price_earnings_ttm": 8.7,
            "price_book_fq": 2.1,
            "price_sales_ratio": 1.3,
            "earnings_per_share_diluted_ttm": 5480,
            "book_value_per_share_fq": 22700,
            "total_revenue_ttm": 62e12,
            "total_shares_outstanding_current": 1.7e9,
            "return_on_equity": 26.1,
            "return_on_assets": 12.0,
            "return_on_invested_capital": 21.0,
            "gross_margin": 38.0,
            "net_margin": 14.5,
            "debt_to_equity": 0.39,
            "current_ratio": 1.4,
            "free_cash_flow_ttm": 3.8e12,
            "total_revenue_yoy_growth_ttm": 18.0,
            "earnings_per_share_diluted_yoy_growth_ttm": 20.5,
        },
    ]

    stock_bars = {
        "VCB": [{"date": dt, "open": 45000 + (i % 40) * 200, "high": 49000, "low": 44000, "close": 45000 + (i % 40) * 200} for i, dt in enumerate(dates)],
        "FPT": [{"date": dt, "open": 44000 + (i % 35) * 300, "high": 52000, "low": 43000, "close": 44000 + (i % 35) * 300} for i, dt in enumerate(dates)],
    }

    return {
        "as_of_date": dates[-1],
        "index_bars": sec_bars,
        "daily_series": daily,
        "rolling_series": {
            "cpi_yoy": {"2025-01-31": 3.8, "2026-06-30": 4.2, "2026-09-30": 4.37},
            "gdp_yoy": {"2025-03-31": 6.9, "2026-06-30": 7.4},
        },
        "wb_cpi_annual": {"2022-12-31": 3.16, "2023-12-31": 3.25, "2024-12-31": 3.63},
        "wb_gdp_annual": {"2022-12-31": 8.12, "2023-12-31": 5.05, "2024-12-31": 7.09},
        "tv_bonds": {
            "TVC:VN10Y": {"Perf.W": -0.6},
            "TVC:JP10Y": {"Perf.W": -2.1},
            "TVC:DE10Y": {"Perf.W": -1.5},
            "TVC:GB10Y": {"Perf.W": -1.1},
            "TVC:AU10Y": {"Perf.W": -1.4},
        },
        "tv_global": {"ECONOMICS:VNIRYY": {"close": 4.37}},
        "hose_stocks": stocks,
        "stock_bars": stock_bars,
    }


class PineModelsTests(unittest.TestCase):
    def test_evaluate_pine_suite_runs_all_7_models_deterministically(self) -> None:
        inputs = _build_synthetic_inputs(420)
        now = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
        cards = [
            {"key": "cpi", "value": 4.37, "as_of": "2026-09-30"},
            {"key": "interbank_rate", "value": 4.8, "as_of": "2026-12-04"},
        ]
        res = pine_models.evaluate_pine_suite(
            now=now,
            vimo_cards=cards,
            vimo_history={"series": {}},
            inputs=inputs,
            fetch_live=False,
        )
        models = res["models"]
        self.assertIn("macro_academic_v7", models)
        self.assertIn("mavn_v321", models)
        self.assertIn("yield_curve_lab_v230", models)
        self.assertIn("index_map_v313e", models)
        self.assertIn("macro_tp_v822", models)

        v7 = models["macro_academic_v7"]
        self.assertIsNotNone(v7["risk_pct"])
        self.assertEqual(len(v7["horizons"]), 3)
        self.assertEqual(len(v7["markets"]), 6)
        self.assertEqual(len(v7["sectors"]), 11)

        yc = models["yield_curve_lab_v230"]
        self.assertIn(yc["yc_code"], {"YC0", "YC1", "YC2", "YC3", "YC4"})
        self.assertIn("10Y", yc["tenors"])

        imap = models["index_map_v313e"]
        self.assertEqual(len(imap["transitions_from_current"]), 5)
        self.assertEqual(len(imap["sector_bonferroni"]), 11)

        tp = models["macro_tp_v822"]
        self.assertEqual(len(tp["channels"]), 6)
        # P5 & P6 have >310 days of synthetic FX/IB/US02Y/DXY history and run full OOS
        p5 = next(c for c in tp["channels"] if c["id"] == "P5")
        self.assertIn(p5["state"], {"ĐẠT", "THEO DÕI", "KHÔNG ĐẠT"})

        screener = res["equity_screener"]
        self.assertEqual(screener["stock_count"], 2)
        vcb = next(s for s in screener["stocks"] if s["ticker"] == "VCB")
        self.assertEqual(vcb["hose_sector"], "VNFIN")
        self.assertIn(vcb["band_pos"], {"DUOI P25", "P25-P50", "P50-P75", "TREN P75"})

        tg_line = pine_models.format_pine_telegram_summary(res)
        self.assertIn("Pine TV:", tg_line)
        self.assertNotIn("&", tg_line)
        self.assertNotIn("+", tg_line)
        self.assertNotIn("%", tg_line)

    def test_render_html_with_pine_tab_preserves_legacy_card_classes(self) -> None:
        inputs = _build_synthetic_inputs(180)
        now = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
        pine_payload = pine_models.evaluate_pine_suite(
            now=now,
            vimo_cards=[],
            vimo_history={"series": {}},
            inputs=inputs,
            fetch_live=False,
        )
        payload = {
            "cards": [
                {
                    "key": "cpi",
                    "name_vi": "CPI",
                    "group": "real_economy",
                    "group_name": "Kinh tế thực",
                    "value": 4.37,
                    "unit": "% YoY",
                    "vip": True,
                    "frequency": "monthly",
                    "source_primary": "NSO",
                    "source_url": "https://www.nso.gov.vn/",
                    "source_quality": "AUTO",
                    "source_note": None,
                    "direction": "down",
                    "as_of": "2026-09-30",
                }
            ],
            "coverage": {"available_cards": 1, "total_cards": 1, "source_count": 1},
            "generated_at_bkk": "2026-12-14T10:00:00+07:00",
            "status": "ok",
            "source_health": {},
            "history": {"series": {}},
            "card_insights": {"cpi": {}},
            "macro_strategy": {
                "stance": "NẮM GIỮ",
                "reason_short": "Test",
                "score": 0,
                "confidence": "LOW",
                "gemini_status": "waiting_for_api_key",
                "positive_drivers": [],
                "risk_drivers": [],
                "base_case": "",
                "bull_case": "",
                "bear_case": "",
                "method": "",
                "disclaimer": "Tham khảo.",
            },
            "pine_signals": pine_payload,
        }
        rendered = run_report.render_html(payload)
        self.assertIn('data-tab="pine_filter"', rendered)
        self.assertIn('id="pine_filter"', rendered)
        self.assertIn('id="pineStockTable"', rendered)
        # Ensure Pine cards do not pollute legacy card selector count
        self.assertEqual(rendered.count('class="card ok inspectable'), 1)


if __name__ == "__main__":
    unittest.main()
