from __future__ import annotations

import csv
import hashlib
import html
import ipaddress
import json
import math
import os
import re
import ssl
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import RemoteDisconnected
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from pypdf import PdfReader

try:
    from forecast_consensus import (
        build_forecast_consensus,
        collect_external_forecast_data,
    )
    from pine_models import evaluate_pine_suite, format_pine_telegram_summary
    from pine_render import PINE_CSS, render_pine_tab_html
except ModuleNotFoundError:
    from scripts.forecast_consensus import (
        build_forecast_consensus,
        collect_external_forecast_data,
    )
    from scripts.pine_models import evaluate_pine_suite, format_pine_telegram_summary
    from scripts.pine_render import PINE_CSS, render_pine_tab_html


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "output"
DOCS_DIR = ROOT / "docs"
DOCS_API_DIR = DOCS_DIR / "api"
HISTORY_FILE = OUTPUT_DIR / "history.json"
MEMORY_FILE = OUTPUT_DIR / "indicator_memory.json"
GEMINI_ANALYSIS_FILE = OUTPUT_DIR / "gemini_analysis.json"
FORECAST_SOURCE_CACHE_FILE = OUTPUT_DIR / "forecast_source_cache.json"
VERIFIED_BASELINE_FILE = ROOT / "data" / "verified_baseline.json"
VERIFIED_HISTORY_FILE = ROOT / "data" / "verified_history.json"


@dataclass(frozen=True)
class IndicatorSpec:
    key: str
    name_vi: str
    group: str
    unit: str
    source_primary: str
    definition: str
    why_it_matters: str
    priority: int
    source_url: str


GROUPS = {
    "real_economy": "Kinh tế thực",
    "financial": "Tiền tệ - tài chính",
    "sector": "Ngành - cấu phần",
    "global": "Bối cảnh toàn cầu",
}

VIP_FREQUENCIES = {
    "cpi": "monthly",
    "pmi_manufacturing": "monthly",
    "iip": "monthly",
    "trade_balance": "monthly",
    "exports": "monthly",
    "imports": "monthly",
    "fdi_disbursed": "monthly",
    "fdi_registered": "monthly",
    "retail": "monthly",
    "business_new": "monthly",
    "business_exited": "monthly",
    "international_visitors": "monthly",
    "state_investment": "monthly",
    "state_budget": "monthly",
    "interbank_rate": "weekly_snapshot",
    "fx_central_rate": "daily",
    "fx_market_usd_vnd": "daily",
    "stock_market": "daily",
    "govt_bond_yield": "weekly_snapshot",
    "gold_world": "daily",
    "credit": "monthly",
    "deposit_rate": "monthly",
    "lending_rate": "monthly",
    "dxy": "daily",
    "corporate_bond_issuance": "monthly",
    "govt_bond_issuance": "weekly_snapshot",
    "pmi_sub_indices": "monthly",
    "trade_by_sector": "monthly",
    "trade_by_market": "monthly",
    "trade_by_commodity": "monthly",
    "fdi_by_sector": "monthly",
    "agriculture_snapshot": "monthly",
    "fed_policy": "meeting",
    "us_economy": "monthly",
    "oil_prices": "daily",
    "geopolitical_risk": "daily_monitor",
    "us_10y_yield": "daily",
    "ecb_eurozone": "meeting",
    "boj_japan": "meeting",
    "china_economy": "monthly",
    "policy_actions_vn": "event",
}

SOURCE_REGISTRY = {
    "pmi": {"name": "S&P Global PMI via VGP", "url": "https://en.baochinhphu.vn/search.htm?keywords=PMI", "role": "PMI sản xuất do S&P Global công bố", "release_lag": "M+1 ngày 1-3"},
    "nso": {"name": "NSO/GSO Việt Nam", "url": "https://www.nso.gov.vn/", "role": "CPI, IIP, FDI, bán lẻ, doanh nghiệp, du lịch", "release_lag": "M+1 ngày 3-7"},
    "customs": {"name": "Tổng cục Hải quan", "url": "https://www.customs.gov.vn/", "role": "Xuất nhập khẩu chính thức", "release_lag": "M+1 ngày 10-15"},
    "vbma": {"name": "VBMA", "url": "https://vbma.org.vn/vi/reports/weekly", "role": "Liên ngân hàng, TPCP, TPDN tuần", "release_lag": "hàng tuần"},
    "vnba": {"name": "VNBA", "url": "https://vnba.org.vn/", "role": "Bản tin tiền tệ tài chính tháng", "release_lag": "M+1 ngày 11-13"},
    "market": {"name": "Public market APIs / Vietcap", "url": "https://trading.vietcap.com.vn/", "role": "VN-Index, tỷ giá, vàng, dầu, DXY, US10Y", "release_lag": "daily"},
}

HISTORY_LIMIT = 100
MEMORY_EVENT_LIMIT = 500
GEMINI_EVENT_BATCH_LIMIT = 8
GEMINI_FORECAST_BATCH_LIMIT = 24
GEMINI_FORECAST_WEIGHT = 0.20
GEMINI_SCENARIO_POLICY_VERSION = "bounded_numeric_blend_v1"

# Forecast routing is explicit because identical-looking numbers can have very
# different meanings.  In particular, a YTD cumulative total must be extended
# by an estimated monthly flow instead of applying a trend to the total level.
FORECASTABLE_POINT_IN_TIME_KEYS = {
    "cpi",
    "pmi_manufacturing",
    "iip",
    "retail",
    "state_investment",
    "interbank_rate",
    "fx_central_rate",
    "fx_market_usd_vnd",
    "stock_market",
    "govt_bond_yield",
    "gold_world",
    "dxy",
    "oil_prices",
    "us_10y_yield",
}
FORECASTABLE_CUMULATIVE_KEYS = {
    "trade_balance",
    "exports",
    "imports",
    "fdi_disbursed",
    "fdi_registered",
    "business_new",
    "business_exited",
    "international_visitors",
    "state_budget",
}
FORECASTABLE_CUMULATIVE_RATE_KEYS = {"credit"}
NONNEGATIVE_CUMULATIVE_KEYS = FORECASTABLE_CUMULATIVE_KEYS - {"trade_balance"}
FORECASTABLE_KEYS = (
    FORECASTABLE_POINT_IN_TIME_KEYS
    | FORECASTABLE_CUMULATIVE_KEYS
    | FORECASTABLE_CUMULATIVE_RATE_KEYS
)
FORECAST_DEFINITION_IDS = {
    "cpi": "cpi_headline_yoy",
    "pmi_manufacturing": "pmi_manufacturing_headline",
    "iip": "iip_ytd_yoy",
    "credit": "credit_growth_ytd",
    "retail": "retail_sales_ytd_yoy",
    "state_investment": "state_investment_yoy",
    "interbank_rate": "interbank_overnight_rate",
    "fx_central_rate": "sbv_central_vnd_usd",
    "fx_market_usd_vnd": "market_vnd_usd",
    "stock_market": "vnindex_close",
    "govt_bond_yield": "vn_government_bond_10y_yield",
    "gold_world": "world_gold_usd_oz",
    "dxy": "dxy_index",
    "oil_prices": "wti_usd_barrel",
    "us_10y_yield": "us_treasury_10y_yield",
    "trade_balance": "goods_trade_balance_ytd",
    "exports": "goods_exports_ytd",
    "imports": "goods_imports_ytd",
    "fdi_disbursed": "fdi_disbursed_ytd",
    "fdi_registered": "fdi_registered_ytd",
    "business_new": "new_businesses_ytd",
    "business_exited": "exited_businesses_ytd",
    "international_visitors": "international_visitors_ytd",
    "state_budget": "state_budget_revenue_ytd",
}
NON_CACHEABLE_FREQUENCIES = {"daily", "daily_monitor"}
TLS_FALLBACK_HOSTS = {"nso.gov.vn", "www.nso.gov.vn", "vbma.org.vn", "www.vbma.org.vn"}
HOST_REFERERS = {
    "nso.gov.vn": "https://www.nso.gov.vn/",
    "www.nso.gov.vn": "https://www.nso.gov.vn/",
    "vbma.org.vn": "https://vbma.org.vn/",
    "www.vbma.org.vn": "https://vbma.org.vn/",
}
NSO_API_URL = (
    "https://www.nso.gov.vn/wp-json/wp/v2/posts?"
    "search=bao%20cao%20tinh%20hinh%20kinh%20te%20xa%20hoi%20thang&per_page=20"
)
NSO_FEED_URL = "https://www.nso.gov.vn/feed/"
PMI_SEARCH_URL = "https://en.baochinhphu.vn/search.htm?keywords=PMI"
VBMA_WEEKLY_URL = "https://vbma.org.vn/vi/reports/weekly"
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Connection": "close",
}


SPECS: list[IndicatorSpec] = [
    IndicatorSpec("cpi", "CPI", "real_economy", "% YoY", "NSO", "Chỉ số giá tiêu dùng so với cùng kỳ.", "Lạm phát là biến số nền cho lãi suất, tỷ giá và sức mua.", 1, "https://www.nso.gov.vn/"),
    IndicatorSpec("pmi_manufacturing", "PMI sản xuất", "real_economy", "điểm", "S&P Global", "PMI sản xuất Việt Nam.", "PMI là tín hiệu sớm của chu kỳ đơn hàng và sản xuất.", 2, "https://www.pmi.spglobal.com/"),
    IndicatorSpec("iip", "IIP", "real_economy", "% YoY", "NSO", "Chỉ số sản xuất công nghiệp.", "IIP cho thấy nhịp sản xuất chính thức.", 3, "https://www.nso.gov.vn/"),
    IndicatorSpec("trade_balance", "Cán cân thương mại", "real_economy", "tỷ USD", "Customs", "Xuất khẩu trừ nhập khẩu.", "Cán cân thương mại tác động tới tỷ giá và thanh khoản ngoại tệ.", 4, "https://www.customs.gov.vn/"),
    IndicatorSpec("exports", "Xuất khẩu", "real_economy", "tỷ USD", "Customs", "Kim ngạch xuất khẩu.", "Xuất khẩu là động lực tăng trưởng và dòng USD.", 5, "https://www.customs.gov.vn/"),
    IndicatorSpec("imports", "Nhập khẩu", "real_economy", "tỷ USD", "Customs", "Kim ngạch nhập khẩu.", "Nhập khẩu phản ánh nhu cầu nguyên liệu và đầu tư.", 6, "https://www.customs.gov.vn/"),
    IndicatorSpec("fdi_disbursed", "FDI giải ngân", "real_economy", "tỷ USD", "NSO", "Vốn FDI thực hiện.", "FDI giải ngân cho thấy vốn thật vào nền kinh tế.", 7, "https://www.nso.gov.vn/"),
    IndicatorSpec("fdi_registered", "FDI đăng ký", "real_economy", "tỷ USD", "NSO", "Vốn FDI đăng ký mới và điều chỉnh.", "FDI đăng ký phản ánh kỳ vọng đầu tư tương lai.", 8, "https://www.nso.gov.vn/"),
    IndicatorSpec("retail", "Bán lẻ hàng hóa và dịch vụ", "real_economy", "% YoY", "NSO", "Tổng mức bán lẻ hàng hóa và doanh thu dịch vụ tiêu dùng.", "Bán lẻ là nhiệt kế tiêu dùng nội địa.", 9, "https://www.nso.gov.vn/"),
    IndicatorSpec("business_new", "Doanh nghiệp thành lập mới", "real_economy", "doanh nghiệp", "NSO", "Số doanh nghiệp đăng ký thành lập mới.", "Số doanh nghiệp mới phản ánh khẩu vị mở rộng kinh doanh.", 10, "https://www.nso.gov.vn/"),
    IndicatorSpec("business_exited", "Doanh nghiệp rút lui", "real_economy", "doanh nghiệp", "NSO", "Số doanh nghiệp tạm ngừng hoặc giải thể.", "Doanh nghiệp rút lui đo áp lực vận hành.", 11, "https://www.nso.gov.vn/"),
    IndicatorSpec("international_visitors", "Khách quốc tế", "real_economy", "triệu lượt", "NSO", "Lượt khách quốc tế đến Việt Nam.", "Du lịch là cấu phần quan trọng của dịch vụ và ngoại tệ.", 12, "https://www.nso.gov.vn/"),
    IndicatorSpec("state_investment", "Đầu tư công", "real_economy", "% kế hoạch", "NSO", "Vốn đầu tư thực hiện từ ngân sách.", "Đầu tư công là lực kéo tài khóa.", 13, "https://www.nso.gov.vn/"),
    IndicatorSpec("state_budget", "Ngân sách nhà nước", "real_economy", "nghìn tỷ VND", "MOF/NSO", "Thu chi ngân sách nhà nước.", "Ngân sách cho thấy sức khỏe tài khóa.", 14, "https://www.mof.gov.vn/"),
    IndicatorSpec("interbank_rate", "Lãi suất liên ngân hàng qua đêm", "financial", "%", "VBMA/VNBA", "Lãi suất VND liên ngân hàng kỳ hạn qua đêm.", "Lãi suất liên ngân hàng đo thanh khoản hệ thống.", 1, "https://vbma.org.vn/"),
    IndicatorSpec("fx_central_rate", "Tỷ giá trung tâm", "financial", "VND/USD", "SBV", "Tỷ giá trung tâm USD/VND.", "Tỷ giá trung tâm là neo chính sách ngoại hối.", 2, "https://www.sbv.gov.vn/"),
    IndicatorSpec("fx_market_usd_vnd", "USD/VND thị trường", "financial", "VND/USD", "Open ER API", "Tỷ giá USD sang VND từ API thị trường.", "USD/VND cho thấy áp lực ngoại hối cập nhật hằng ngày.", 3, "https://open.er-api.com/"),
    IndicatorSpec("stock_market", "VN-Index", "financial", "điểm", "Stooq/Yahoo", "Chỉ số VN-Index.", "VN-Index là thước đo sentiment tài sản rủi ro nội địa.", 4, "https://stooq.com/"),
    IndicatorSpec("govt_bond_yield", "Lợi suất TPCP Việt Nam 10Y", "financial", "%", "VBMA", "Lợi suất trái phiếu chính phủ kỳ hạn 10 năm.", "TPCP 10Y là benchmark chi phí vốn dài hạn.", 5, "https://vbma.org.vn/"),
    IndicatorSpec("gold_world", "Vàng thế giới", "financial", "USD/oz", "Metals.live", "Giá vàng giao ngay quốc tế.", "Vàng phản ánh phòng thủ rủi ro và kỳ vọng lãi suất.", 6, "https://api.metals.live/"),
    IndicatorSpec("credit", "Tăng trưởng tín dụng", "financial", "% YTD", "SBV/VNBA", "Tăng trưởng tín dụng toàn hệ thống.", "Tín dụng là dòng vốn chính của nền kinh tế.", 7, "https://www.sbv.gov.vn/"),
    IndicatorSpec("deposit_rate", "Lãi suất huy động", "financial", "%", "VNBA", "Mặt bằng lãi suất huy động.", "Huy động đo chi phí vốn của ngân hàng.", 8, "https://vnba.org.vn/"),
    IndicatorSpec("lending_rate", "Lãi suất cho vay", "financial", "%", "VNBA", "Mặt bằng lãi suất cho vay.", "Lãi vay là chi phí vốn của doanh nghiệp và hộ gia đình.", 9, "https://vnba.org.vn/"),
    IndicatorSpec("dxy", "DXY", "financial", "điểm", "Stooq", "US Dollar Index.", "DXY đo áp lực USD toàn cầu lên tỷ giá.", 10, "https://stooq.com/"),
    IndicatorSpec("corporate_bond_issuance", "Phát hành TPDN", "financial", "nghìn tỷ VND", "VBMA", "Giá trị phát hành trái phiếu doanh nghiệp.", "TPDN phản ánh kênh vốn ngoài ngân hàng.", 11, "https://vbma.org.vn/"),
    IndicatorSpec("govt_bond_issuance", "Phát hành TPCP", "financial", "nghìn tỷ VND", "VBMA", "Giá trị phát hành trái phiếu chính phủ.", "TPCP đo huy động ngân sách và cung trái phiếu.", 12, "https://vbma.org.vn/"),
    IndicatorSpec("pmi_sub_indices", "PMI cấu phần", "sector", "điểm", "S&P Global", "Output, new orders, employment, input costs.", "Cấu phần PMI kể rõ sức khỏe sản xuất bên trong.", 1, "https://www.pmi.spglobal.com/"),
    IndicatorSpec("trade_by_sector", "XNK theo khu vực", "sector", "tỷ USD", "Customs", "XNK khu vực FDI và trong nước.", "Phân rã XNK giúp nhìn động lực FDI/nội địa.", 2, "https://www.customs.gov.vn/"),
    IndicatorSpec("trade_by_market", "XNK theo thị trường", "sector", "tỷ USD", "Customs", "Top thị trường xuất nhập khẩu.", "Thị trường lớn cho thấy rủi ro tập trung thương mại.", 3, "https://www.customs.gov.vn/"),
    IndicatorSpec("trade_by_commodity", "XNK theo mặt hàng", "sector", "tỷ USD", "Customs", "Nhóm hàng xuất nhập khẩu chủ lực.", "Mặt hàng chủ lực cho thấy chu kỳ ngành.", 4, "https://www.customs.gov.vn/"),
    IndicatorSpec("fdi_by_sector", "FDI theo ngành", "sector", "tỷ USD", "NSO", "FDI đăng ký theo ngành.", "FDI theo ngành cho thấy vốn đang chọn khu vực nào.", 5, "https://www.nso.gov.vn/"),
    IndicatorSpec("fed_policy", "Fed policy rate", "global", "%", "FRED", "Biên trên lãi suất mục tiêu Fed Funds.", "Fed là neo lãi suất USD và dòng vốn toàn cầu.", 1, "https://fred.stlouisfed.org/"),
    IndicatorSpec("us_economy", "Kinh tế Mỹ", "global", "ghi nhận", "FRED/BEA", "Tăng trưởng, lạm phát, lao động Mỹ.", "Mỹ là thị trường xuất khẩu lớn và neo USD.", 2, "https://fred.stlouisfed.org/"),
    IndicatorSpec("oil_prices", "Giá dầu WTI", "global", "USD/thùng", "Stooq", "Giá dầu WTI.", "Dầu ảnh hưởng chi phí năng lượng và lạm phát.", 3, "https://stooq.com/"),
    IndicatorSpec("geopolitical_risk", "Rủi ro địa chính trị", "global", "ghi nhận", "News", "Các điểm nóng địa chính trị.", "Cú sốc địa chính trị ảnh hưởng dầu, logistics và USD.", 4, "https://www.reuters.com/"),
    IndicatorSpec("us_10y_yield", "US 10Y yield", "global", "%", "Stooq", "Lợi suất trái phiếu chính phủ Mỹ 10 năm.", "US10Y là benchmark định giá tài sản toàn cầu.", 5, "https://stooq.com/"),
    IndicatorSpec("ecb_eurozone", "ECB/Eurozone", "global", "ghi nhận", "ECB", "Chính sách ECB và kinh tế Eurozone.", "EU là đối tác thương mại và nguồn FDI quan trọng.", 6, "https://www.ecb.europa.eu/"),
    IndicatorSpec("boj_japan", "BOJ/Japan", "global", "ghi nhận", "BOJ", "Chính sách BOJ và kinh tế Nhật.", "Nhật là nguồn FDI và đối tác tài chính lớn.", 7, "https://www.boj.or.jp/"),
    IndicatorSpec("china_economy", "Kinh tế Trung Quốc", "global", "ghi nhận", "NBS China", "PMI, tăng trưởng và thương mại Trung Quốc.", "Trung Quốc là đối tác thương mại lớn nhất của Việt Nam.", 8, "https://www.stats.gov.cn/"),
    IndicatorSpec("policy_actions_vn", "Chính sách Việt Nam", "global", "ghi nhận", "Government/SBV", "Chỉ đạo điều hành, thông tư, quyết định mới.", "Chính sách nội địa là biến số trực tiếp cho thị trường.", 9, "https://chinhphu.vn/"),
    IndicatorSpec("agriculture_snapshot", "Nông nghiệp", "global", "% YoY", "NSO", "Tổng quan khu vực nông lâm thủy sản.", "Nông nghiệp ảnh hưởng lương thực, xuất khẩu và CPI.", 10, "https://www.nso.gov.vn/"),
]


def request_headers(url: str) -> dict[str, str]:
    headers = dict(DEFAULT_HEADERS)
    referer = HOST_REFERERS.get(urlparse(url).hostname or "")
    if referer:
        headers["Referer"] = referer
    return headers


def should_retry_without_tls_verification(url: str, exc: BaseException) -> bool:
    host = urlparse(url).hostname
    if host not in TLS_FALLBACK_HOSTS:
        return False
    reason = getattr(exc, "reason", None)
    return (
        isinstance(exc, ssl.SSLCertVerificationError)
        or isinstance(reason, ssl.SSLCertVerificationError)
        or "CERTIFICATE_VERIFY_FAILED" in str(exc)
    )


def is_retryable_network_error(exc: BaseException) -> bool:
    if isinstance(exc, HTTPError):
        return 500 <= exc.code < 600
    reason = getattr(exc, "reason", None)
    if isinstance(reason, (TimeoutError, ConnectionResetError, RemoteDisconnected)):
        return True
    message = str(exc).lower()
    return any(
        marker in message
        for marker in (
            "connection reset",
            "remote end closed connection",
            "temporarily unavailable",
            "timed out",
        )
    )


def read_response_bytes(request: Request, timeout: int, context: ssl.SSLContext | None = None) -> bytes:
    kwargs: dict[str, Any] = {"timeout": timeout}
    if context is not None:
        kwargs["context"] = context
    with urlopen(request, **kwargs) as response:
        return response.read()


def fetch_request_bytes(request: Request, timeout: int = 20, retries: int = 3) -> bytes:
    url = request.full_url
    context: ssl.SSLContext | None = None
    last_error: BaseException | None = None
    for attempt in range(retries + 1):
        try:
            return read_response_bytes(request, timeout, context)
        except (HTTPError, URLError, ssl.SSLError, TimeoutError, OSError, RemoteDisconnected) as exc:
            last_error = exc
            if context is None and should_retry_without_tls_verification(url, exc):
                context = ssl._create_unverified_context()
                continue
            if attempt >= retries or not is_retryable_network_error(exc):
                raise
            time.sleep(min(2**attempt, 4))
    assert last_error is not None
    raise last_error


def fetch_request_text(request: Request, timeout: int = 20, retries: int = 3) -> str:
    return fetch_request_bytes(request, timeout, retries).decode("utf-8", errors="replace")


def fetch_text(url: str, timeout: int = 20, retries: int = 3) -> str:
    request = Request(url, headers=request_headers(url))
    return fetch_request_text(request, timeout, retries)


def fetch_bytes(url: str, timeout: int = 30, retries: int = 3) -> bytes:
    request = Request(url, headers=request_headers(url))
    return fetch_request_bytes(request, timeout, retries)


def fetch_json(url: str) -> Any:
    return json.loads(fetch_text(url))

def strip_tags(text: str) -> str:
    text = re.sub(r"<script.*?</script>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_vietnamese_number(raw: str) -> float:
    cleaned = re.sub(r"[^0-9,.\-]", "", raw.strip().replace("\xa0", " "))
    if "." in cleaned and "," in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        decimal_digits = len(cleaned) - cleaned.rfind(",") - 1
        cleaned = cleaned.replace(",", ".") if decimal_digits <= 2 else cleaned.replace(",", "")
    elif "." in cleaned:
        decimal_digits = len(cleaned) - cleaned.rfind(".") - 1
        if decimal_digits == 3:
            cleaned = cleaned.replace(".", "")
    return float(cleaned)


def first_percent_after(text: str, markers: list[str]) -> float | None:
    lower = text.lower()
    for marker in markers:
        pos = lower.find(marker.lower())
        if pos == -1:
            continue
        window = text[pos : pos + 650]
        match = re.search(r"(\d{1,3}(?:[,.]\d{1,3})?)\s*%", window)
        if match:
            try:
                return parse_vietnamese_number(match.group(1))
            except ValueError:
                return None
    return None


def first_percent_with_context(text: str, markers: list[str], contexts: list[str]) -> float | None:
    lower = text.lower()
    for marker in markers:
        start = lower.find(marker.lower())
        if start == -1:
            continue
        area = text[start : start + 1800]
        area_l = area.lower()
        for context in contexts:
            pos = area_l.find(context.lower())
            if pos == -1:
                continue
            window = area[max(0, pos - 220) : pos + 280]
            matches = re.findall(r"(\d{1,3}(?:[,.]\d{1,3})?)\s*%", window)
            if matches:
                try:
                    return parse_vietnamese_number(matches[-1])
                except ValueError:
                    return None
    return None


def parse_signed_percent(value_raw: str, direction: str | None = None) -> float:
    value = parse_vietnamese_number(value_raw)
    if direction and direction.lower() == "giảm":
        return -value
    return value


def first_cpi_yoy(text: str) -> float | None:
    lower = text.lower()
    for marker in ["chỉ số giá tiêu dùng", "cpi"]:
        start = lower.find(marker)
        if start == -1:
            continue
        area = text[start : start + 2200]
        sentences = re.split(r"(?<=[.!?])\s+", area)
        for sentence in sentences[:5]:
            sentence_l = sentence.lower()
            if "cùng kỳ" not in sentence_l:
                continue
            if re.search(r"\b(bình quân|tính chung)\b", sentence_l[:120]):
                continue
            patterns = [
                r"(?P<direction>tăng|giảm)\s*(?P<value>\d{1,3}(?:[,.]\d{1,3})?)\s*%\s*so với cùng kỳ(?: năm trước)?",
                r"so với cùng kỳ(?: năm trước)?\s*(?P<direction>tăng|giảm)?\s*(?P<value>\d{1,3}(?:[,.]\d{1,3})?)\s*%",
            ]
            for pattern in patterns:
                match = re.search(pattern, sentence, flags=re.I)
                if match:
                    try:
                        return parse_signed_percent(match.group("value"), match.groupdict().get("direction"))
                    except ValueError:
                        return None
    return None


def first_number_after(text: str, markers: list[str]) -> float | None:
    lower = text.lower()
    for marker in markers:
        pos = lower.find(marker.lower())
        if pos == -1:
            continue
        window = text[pos : pos + 700]
        match = re.search(r"(\d{1,3}(?:[,.]\d{1,3})?)", window)
        if match:
            try:
                return parse_vietnamese_number(match.group(1))
            except ValueError:
                return None
    return None


def nso_report_period_end(title: str, published: Any) -> str | None:
    title_l = title.lower()
    year_match = re.search(r"20\d{2}", title_l)
    year = int(year_match.group(0)) if year_match else None
    month = None
    month_words = {
        "một": 1,
        "hai": 2,
        "ba": 3,
        "tư": 4,
        "bốn": 4,
        "năm": 5,
        "sáu": 6,
        "bảy": 7,
        "tám": 8,
        "chín": 9,
        "mười": 10,
        "mười một": 11,
        "mười hai": 12,
    }
    numeric_period = re.search(r"(?:^|\s)(1[0-2]|[1-9])\s*tháng", title_l)
    if numeric_period:
        month = int(numeric_period.group(1))
    else:
        for word, number in sorted(month_words.items(), key=lambda item: len(item[0]), reverse=True):
            if f"{word} tháng" in title_l or f"tháng {word}" in title_l:
                month = number
                break
    if year and month:
        return f"{year:04d}-{month:02d}-{monthrange(year, month)[1]:02d}"
    if published:
        published_match = re.search(r"20\d{2}-\d{2}-\d{2}", str(published))
        if published_match:
            return published_match.group(0)
    return None


def first_regex_number(text: str, pattern: str, flags: int = re.I | re.S) -> float | None:
    match = re.search(pattern, text, flags=flags)
    if not match:
        return None
    try:
        return parse_vietnamese_number(match.group(1))
    except (IndexError, ValueError):
        return None


def parse_nso_economic_report(text: str, as_of: str | None, source_url: str | None) -> dict[str, dict[str, Any]]:
    metadata = {
        "as_of": as_of,
        "source_quality": "AUTO_NSO_PARSE",
        "source_live": "NSO",
        "source_url": source_url,
    }
    values: dict[str, dict[str, Any]] = {}

    def add(key: str, value: Any, unit: str | None = None, source_note: str | None = None) -> None:
        if value is None:
            return
        normalized = round(value, 4) if isinstance(value, float) else value
        values[key] = {"value": normalized, **metadata}
        if unit:
            values[key]["unit"] = unit
        if source_note:
            values[key]["source_note"] = source_note

    add("cpi", first_cpi_yoy(text))
    add("iip", first_percent_with_context(text, ["Chỉ số sản xuất công nghiệp", "IIP"], ["so với cùng kỳ", "tăng"]))
    add(
        "retail",
        first_regex_number(
            text,
            r"Tính chung[^.]{0,100}tổng mức bán lẻ hàng hóa và doanh thu dịch vụ tiêu dùng.{0,180}?tăng\s+([\d,.]+)%\s+so với cùng kỳ",
        ),
        "% YoY lũy kế kỳ báo cáo",
    )
    add(
        "international_visitors",
        first_regex_number(
            text,
            r"Khách quốc tế đến Việt Nam[^.]{0,80}?sáu tháng[^.]{0,80}?đạt\s+([\d,.]+)\s+triệu lượt",
        ),
        "triệu lượt (lũy kế kỳ báo cáo)",
    )
    add(
        "exports",
        first_regex_number(text, r"Tính chung[^.]{0,120}kim ngạch xuất khẩu hàng hóa (?:ước )?đạt\s+([\d,.]+)\s+tỷ USD"),
        "tỷ USD (lũy kế kỳ báo cáo)",
    )
    add(
        "imports",
        first_regex_number(text, r"Tính chung[^.]{0,120}kim ngạch nhập khẩu hàng hóa (?:ước )?đạt\s+([\d,.]+)\s+tỷ USD"),
        "tỷ USD (lũy kế kỳ báo cáo)",
    )
    trade_match = re.search(
        r"Tính chung[^.]{0,120}cán cân thương mại hàng hóa (?:ước )?(nhập siêu|xuất siêu)\s+([\d,.]+)\s+tỷ USD",
        text,
        flags=re.I | re.S,
    )
    if trade_match:
        trade_value = parse_vietnamese_number(trade_match.group(2))
        if trade_match.group(1).lower() == "nhập siêu":
            trade_value = -trade_value
        add("trade_balance", trade_value, "tỷ USD (lũy kế kỳ báo cáo)", "Nhập siêu mang dấu âm; xuất siêu mang dấu dương.")

    add(
        "fdi_registered",
        first_regex_number(text, r"Tổng vốn đầu tư nước ngoài đăng ký vào Việt Nam.{0,500}?đạt\s+([\d,.]+)\s+tỷ USD"),
        "tỷ USD (lũy kế kỳ báo cáo)",
    )
    add(
        "fdi_disbursed",
        first_regex_number(text, r"Vốn đầu tư trực tiếp nước ngoài thực hiện tại Việt Nam.{0,220}?(?:ước )?đạt\s+([\d,.]+)\s+tỷ USD"),
        "tỷ USD (lũy kế kỳ báo cáo)",
    )
    business_new = first_regex_number(
        text,
        r"Tính chung[^.]{0,120}cả nước có (?:gần|hơn)?\s*([\d,.]+)\s*nghìn doanh nghiệp đăng ký thành lập mới",
    )
    add("business_new", business_new * 1000 if business_new is not None else None, "doanh nghiệp (lũy kế kỳ báo cáo)")
    business_exited = first_regex_number(
        text,
        r"[Ss]ố doanh nghiệp rút lui khỏi thị trường (?:là|đạt)\s*([\d,.]+)\s*nghìn doanh nghiệp",
    )
    add("business_exited", business_exited * 1000 if business_exited is not None else None, "doanh nghiệp (lũy kế kỳ báo cáo)")
    add(
        "state_investment",
        first_regex_number(text, r"Vốn khu vực Nhà nước đạt.{0,180}?tăng\s+([\d,.]+)%\s+so với cùng kỳ"),
        "% YoY vốn khu vực Nhà nước",
        "Tốc độ tăng vốn đầu tư khu vực Nhà nước, không phải tỷ lệ giải ngân kế hoạch.",
    )
    add(
        "state_budget",
        first_regex_number(text, r"Lũy kế tổng thu ngân sách Nhà nước.{0,100}?(?:ước )?đạt\s+([\d,.]+)\s*nghìn tỷ đồng"),
        "nghìn tỷ VND thu NSNN",
    )
    credit_match = re.search(
        r"Tính đến (?:thời điểm )?(\d{1,2})/(\d{1,2})/(20\d{2}).{0,260}?tăng trưởng tín dụng của nền kinh tế đạt\s+([\d,.]+)%",
        text,
        flags=re.I | re.S,
    )
    if credit_match:
        credit_as_of = f"{int(credit_match.group(3)):04d}-{int(credit_match.group(2)):02d}-{int(credit_match.group(1)):02d}"
        add("credit", parse_vietnamese_number(credit_match.group(4)), "% YTD")
        values["credit"]["as_of"] = credit_as_of
    add(
        "agriculture_snapshot",
        first_regex_number(text, r"GDP sáu tháng.{0,700}?khu vực nông, lâm nghiệp và thủy sản tăng\s+([\d,.]+)%"),
        "% YoY khu vực I",
    )
    fdi_export_match = re.search(
        r"khu vực có vốn đầu tư nước ngoài \(kể cả dầu thô\) đạt\s+[\d,.]+\s+tỷ USD.{0,100}?chiếm\s+([\d,.]+)%",
        text,
        flags=re.I | re.S,
    )
    if fdi_export_match:
        add("trade_by_sector", parse_vietnamese_number(fdi_export_match.group(1)), "% xuất khẩu thuộc khu vực FDI")
    market_match = re.search(
        r"Hoa Kỳ là thị trường xuất khẩu lớn nhất.{0,100}?đạt\s+([\d,.]+)\s+tỷ USD.{0,180}?Trung Quốc là thị trường nhập khẩu lớn nhất.{0,100}?đạt\s+([\d,.]+)\s+tỷ USD",
        text,
        flags=re.I | re.S,
    )
    if market_match:
        us_exports = parse_vietnamese_number(market_match.group(1))
        china_imports = parse_vietnamese_number(market_match.group(2))
        add(
            "trade_by_market",
            f"Mỹ XK {us_exports:g}; Trung Quốc NK {china_imports:g}",
            "tỷ USD (lũy kế kỳ báo cáo)",
        )
    return values


def fetch_nso_posts() -> list[dict[str, Any]]:
    try:
        posts = fetch_json(NSO_API_URL)
        if isinstance(posts, list):
            return posts
    except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError):
        pass

    try:
        root = ET.fromstring(fetch_text(NSO_FEED_URL))
    except (HTTPError, URLError, TimeoutError, OSError, ET.ParseError):
        return []

    content_tag = "{http://purl.org/rss/1.0/modules/content/}encoded"
    posts = []
    for item in root.findall(".//item"):
        title = item.findtext("title", default="")
        link = item.findtext("link", default="")
        content = item.findtext(content_tag) or item.findtext("description", default="")
        posts.append(
            {
                "title": {"rendered": title},
                "content": {"rendered": content},
                "date": item.findtext("pubDate"),
                "link": link,
            }
        )
    return posts


def fetch_nso_snapshot() -> dict[str, dict[str, Any]]:
    posts = fetch_nso_posts()
    candidates = []
    for post in posts:
        title = strip_tags(post.get("title", {}).get("rendered", ""))
        title_l = title.lower()
        content = post.get("content", {}).get("rendered", "")
        if "tình hình kinh tế" in title_l and "tháng" in title_l and content:
            candidates.append((len(content), title, post))
    if not candidates:
        return {}

    _, title, selected = max(candidates, key=lambda item: item[0])
    text = strip_tags(selected.get("content", {}).get("rendered", ""))
    published = selected.get("date_gmt") or selected.get("date")
    as_of = nso_report_period_end(title, published)
    return parse_nso_economic_report(text, as_of, selected.get("link"))


def fetch_pmi_snapshot() -> dict[str, dict[str, Any]]:
    try:
        page = fetch_text(PMI_SEARCH_URL)
    except (HTTPError, URLError, TimeoutError, OSError):
        return {}

    article_pattern = re.compile(
        r'<a[^>]+class="box-stream-link-with-avatar"[^>]+href="(?P<link>[^"]+)"[^>]+title="(?P<title>[^"]*PMI[^"]*)"[^>]*>.*?'
        r'<p[^>]+class="box-stream-sapo"[^>]*>(?P<summary>.*?)</p>',
        flags=re.I | re.S,
    )
    for article in article_pattern.finditer(page):
        text = strip_tags(f'{article.group("title")} {article.group("summary")}')
        value_match = re.search(
            r"PMI.{0,180}?(?:posted|posts|stood at|reached|rose.{0,30}?to|fell.{0,30}?to)\s*(\d{2}(?:[,.]\d+)?)",
            text,
            flags=re.I,
        )
        if not value_match:
            continue
        try:
            value = parse_vietnamese_number(value_match.group(1))
        except ValueError:
            continue
        if not 20 <= value <= 80:
            continue
        link = article.group("link")
        if link.startswith("/"):
            link = f"https://en.baochinhphu.vn{link}"
        date_match = re.search(r"-111(?P<yy>\d{2})(?P<mm>\d{2})(?P<dd>\d{2})\d+\.htm$", link)
        as_of = None
        if date_match:
            publication_year = int(f'20{date_match.group("yy")}')
            publication_month = int(date_match.group("mm"))
            publication_day = int(date_match.group("dd"))
            as_of = f"{publication_year:04d}-{publication_month:02d}-{publication_day:02d}"
            month_names = {
                name.lower(): month
                for month, name in enumerate(
                    (
                        "January", "February", "March", "April", "May", "June",
                        "July", "August", "September", "October", "November", "December",
                    ),
                    start=1,
                )
            }
            period_match = re.search(
                r"\b(?:in|for)\s+(January|February|March|April|May|June|July|August|September|October|November|December)\b",
                text,
                flags=re.I,
            )
            if period_match:
                observation_month = month_names[period_match.group(1).lower()]
                observation_year = publication_year - int(observation_month > publication_month)
                as_of = (
                    f"{observation_year:04d}-{observation_month:02d}-"
                    f"{monthrange(observation_year, observation_month)[1]:02d}"
                )
        return {
            "pmi_manufacturing": {
                "value": round(value, 2),
                "as_of": as_of,
                "source_quality": "AUTO_VGP_SPGLOBAL",
                "source_live": "VGP / S&P Global",
                "source_url": link,
            }
        }
    return {}


def parse_vbma_report(text: str, source_url: str) -> dict[str, dict[str, Any]]:
    date_match = re.search(r"tính đến ngày\s+(\d{1,2})/(\d{1,2})/(20\d{2})", text, flags=re.I)
    if not date_match:
        return {}
    day, month, year = (int(date_match.group(1)), int(date_match.group(2)), int(date_match.group(3)))
    as_of = f"{year:04d}-{month:02d}-{day:02d}"
    metadata = {
        "as_of": as_of,
        "source_quality": "AUTO_VBMA_PDF",
        "source_live": "VBMA",
        "source_url": source_url,
    }
    values: dict[str, dict[str, Any]] = {}

    overnight_match = re.search(
        r"lãi suất qua đêm ON\s+(?:tăng|giảm)\s+\d+\s*đcb\s+(?:lên|xuống) mức\s+(\d+(?:[,.]\d+)?)%",
        text,
        flags=re.I,
    )
    if overnight_match:
        values["interbank_rate"] = {
            "value": round(parse_vietnamese_number(overnight_match.group(1)), 4),
            **metadata,
        }

    yield_section_pos = text.find("BIẾN ĐỘNG LỢI SUẤT PHÒNG GIAO DỊCH VBMA")
    if yield_section_pos != -1:
        yield_section = text[yield_section_pos : yield_section_pos + 2500]
        date_pattern = rf"0?{day}/0?{month}/{year}"
        current_row = re.search(
            date_pattern + r"\s+(?=(?:\d+(?:[,.]\d+)?%\s*){6,})",
            yield_section,
        )
        if current_row:
            yield_values = re.findall(
                r"(\d+(?:[,.]\d+)?)%",
                yield_section[current_row.end() : current_row.end() + 220],
            )
            if len(yield_values) >= 6:
                values["govt_bond_yield"] = {
                    "value": round(parse_vietnamese_number(yield_values[5]), 4),
                    **metadata,
                }

    govt_issuance_match = re.search(r"đã huy động gần\s+([\d,.]+)\s+tỷ đồng", text, flags=re.I)
    if govt_issuance_match:
        values["govt_bond_issuance"] = {
            "value": round(parse_vietnamese_number(govt_issuance_match.group(1)) / 1000, 4),
            **metadata,
        }

    corporate_issuance_match = re.search(r"tổng khối lượng là\s+([\d,.]+)\s+tỷ đồng", text, flags=re.I)
    if corporate_issuance_match:
        values["corporate_bond_issuance"] = {
            "value": round(parse_vietnamese_number(corporate_issuance_match.group(1)) / 1000, 4),
            **metadata,
        }
    return values


def fetch_vbma_snapshot() -> dict[str, dict[str, Any]]:
    try:
        page = fetch_text(VBMA_WEEKLY_URL)
        pdf_match = re.search(r'href=["\'](?P<href>[^"\']+\.pdf)["\']', page, flags=re.I)
        if not pdf_match:
            return {}
        pdf_url = quote(urljoin(VBMA_WEEKLY_URL, html.unescape(pdf_match.group("href"))), safe=":/?=&%")
        reader = PdfReader(BytesIO(fetch_bytes(pdf_url)))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        return parse_vbma_report(text, pdf_url)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return {}


def cached_values_from_payload(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    values: dict[str, dict[str, Any]] = {}
    for card in payload.get("cards", []):
        key = card.get("key")
        frequency = card.get("frequency", VIP_FREQUENCIES.get(str(key), "monitor"))
        quality = str(card.get("source_quality") or "")
        if (
            not key
            or card.get("value") is None
            or frequency in NON_CACHEABLE_FREQUENCIES
            or quality == "SOURCE_MONITOR"
        ):
            continue
        if quality.startswith("STALE_CACHE_"):
            quality = quality.removeprefix("STALE_CACHE_")
        values[key] = {
            "value": card["value"],
            "unit": card.get("unit"),
            "as_of": card.get("as_of"),
            "source_quality": f"STALE_CACHE_{quality}",
            "source_live": card.get("source_primary"),
            "source_url": card.get("source_url"),
            "source_note": card.get("source_note"),
        }
    return values


def cached_values_from_memory(memory: dict[str, Any]) -> dict[str, dict[str, Any]]:
    values: dict[str, dict[str, Any]] = {}
    for key, state in memory.get("states", {}).items():
        quality = str(state.get("source_quality") or "")
        frequency = VIP_FREQUENCIES.get(str(key), "monitor")
        if (
            state.get("value") is None
            or frequency in NON_CACHEABLE_FREQUENCIES
            or not quality
            or quality == "SOURCE_MONITOR"
        ):
            continue
        if quality.startswith("STALE_CACHE_"):
            quality = quality.removeprefix("STALE_CACHE_")
        values[str(key)] = {
            "value": state["value"],
            "unit": state.get("unit"),
            "as_of": state.get("as_of"),
            "source_quality": f"STALE_CACHE_{quality}",
            "source_live": state.get("source_primary"),
            "source_url": state.get("source_url"),
            "source_note": state.get("source_note"),
        }
    return values


def load_verified_baselines() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(VERIFIED_BASELINE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    active_keys = {spec.key for spec in SPECS}
    return {
        str(key): value
        for key, value in data.items()
        if key in active_keys and isinstance(value, dict) and value.get("value") is not None
    }


def load_cached_official_values() -> dict[str, dict[str, Any]]:
    path = OUTPUT_DIR / "latest.json"
    values: dict[str, dict[str, Any]] = {}
    if path.exists():
        try:
            values.update(cached_values_from_payload(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, json.JSONDecodeError):
            pass
    memory = load_indicator_memory()
    for key, cached in cached_values_from_memory(memory).items():
        values.setdefault(key, cached)
    return values


def load_forecast_source_cache() -> dict[str, Any]:
    try:
        payload = json.loads(FORECAST_SOURCE_CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def source_health() -> dict[str, Any]:
    health = {}
    for key, source in SOURCE_REGISTRY.items():
        try:
            text = fetch_text(source["url"], timeout=12)
            health[key] = {
                **source,
                "available": True,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "bytes": len(text.encode("utf-8", errors="ignore")),
            }
        except Exception as exc:
            health[key] = {
                **source,
                "available": False,
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "error": str(exc)[:180],
            }
    return health


def latest_stooq(symbol: str) -> tuple[float | None, str | None]:
    url = f"https://stooq.com/q/l/?s={symbol}&f=sd2t2ohlcv&h&e=csv"
    try:
        rows = list(csv.DictReader(fetch_text(url).splitlines()))
        if not rows:
            return None, None
        row = rows[0]
        close = row.get("Close")
        if not close or close == "N/D":
            return None, None
        return float(close), f"{row.get('Date', '')} {row.get('Time', '')}".strip()
    except (ValueError, URLError, TimeoutError, OSError):
        return None, None


def latest_vietcap_index() -> tuple[float | None, str | None]:
    url = "https://trading.vietcap.com.vn/api/chart/OHLCChart/gap-chart"
    payload = {
        "timeFrame": "ONE_DAY",
        "symbols": ["VNINDEX"],
        "to": int(datetime.now(timezone.utc).timestamp()),
        "countBack": 5,
    }
    headers = request_headers(url)
    headers.update(
        {
            "Content-Type": "application/json",
            "Origin": "https://trading.vietcap.com.vn",
            "Referer": "https://trading.vietcap.com.vn/",
        }
    )
    request = Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        data = json.loads(fetch_request_text(request))
        if not isinstance(data, list) or not data:
            return None, None
        closes = data[0].get("c", [])
        timestamps = data[0].get("t", [])
        for idx in range(len(closes) - 1, -1, -1):
            close = closes[idx]
            if isinstance(close, (int, float)):
                stamp = None
                if idx < len(timestamps):
                    stamp = datetime.fromtimestamp(int(timestamps[idx]), tz=timezone.utc).date().isoformat()
                return float(close), stamp
    except (ValueError, TypeError, HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None, None
    return None, None


def latest_yahoo(symbol: str) -> tuple[float | None, str | None]:
    encoded = symbol.replace("^", "%5E")
    for host in ["query2.finance.yahoo.com", "query1.finance.yahoo.com"]:
        url = f"https://{host}/v8/finance/chart/{encoded}?range=5d&interval=1d"
        try:
            data = fetch_json(url)
            result = data.get("chart", {}).get("result", [])
            if not result:
                continue
            quote = result[0].get("indicators", {}).get("quote", [{}])[0]
            closes = quote.get("close", [])
            timestamps = result[0].get("timestamp", [])
            for idx in range(len(closes) - 1, -1, -1):
                close = closes[idx]
                if isinstance(close, (int, float)):
                    stamp = datetime.fromtimestamp(timestamps[idx], tz=timezone.utc).date().isoformat() if idx < len(timestamps) else None
                    return float(close), stamp
        except (ValueError, HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError):
            continue
    return None, None


def live_values() -> dict[str, dict[str, Any]]:
    cached_values = load_cached_official_values()
    values: dict[str, dict[str, Any]] = {}
    values.update(fetch_nso_snapshot())
    values.update(fetch_pmi_snapshot())
    values.update(fetch_vbma_snapshot())

    try:
        rates = fetch_json("https://open.er-api.com/v6/latest/USD")
        vnd = rates.get("rates", {}).get("VND")
        if isinstance(vnd, (int, float)):
            values["fx_market_usd_vnd"] = {
                "value": round(float(vnd), 2),
                "as_of": rates.get("time_last_update_utc"),
                "source_quality": "AUTO",
                "source_live": "Open ER API",
            }
    except (URLError, TimeoutError, OSError, json.JSONDecodeError):
        pass

    for key, symbol in {
        "dxy": "dx.f",
        "oil_prices": "cl.f",
        "us_10y_yield": "10usy.b",
    }.items():
        value, as_of = latest_stooq(symbol)
        if value is not None:
            if key == "us_10y_yield" and value < 1:
                value = value * 10
            values[key] = {
                "value": round(value, 4),
                "as_of": as_of,
                "source_quality": "AUTO",
                "source_live": "Stooq",
                "source_url": f"https://stooq.com/q/?s={quote(symbol)}",
            }

    for key, symbol in {"gold_world": "xauusd"}.items():
        value, as_of = latest_stooq(symbol)
        if value is not None:
            values[key] = {
                "value": round(value, 4),
                "as_of": as_of,
                "source_quality": "AUTO",
                "source_live": "Stooq",
                "source_url": f"https://stooq.com/q/?s={quote(symbol)}",
            }

    value, as_of = latest_vietcap_index()
    if value is not None:
        values["stock_market"] = {
            "value": round(value, 4),
            "as_of": as_of,
            "source_quality": "AUTO",
            "source_live": "Vietcap",
            "source_url": "https://trading.vietcap.com.vn/",
        }

    for key, symbol in {
        "gold_world": "GC=F",
        "oil_prices": "CL=F",
        "dxy": "DX-Y.NYB",
        "us_10y_yield": "^TNX",
        "stock_market": "^VNINDEX",
    }.items():
        if key in values:
            continue
        value, as_of = latest_yahoo(symbol)
        if value is not None:
            if key == "us_10y_yield" and value > 20:
                value = value / 10
            values[key] = {
                "value": round(value, 4),
                "as_of": as_of,
                "source_quality": "AUTO",
                "source_live": "Yahoo Finance",
                "source_url": f"https://finance.yahoo.com/quote/{quote(symbol)}",
            }

    for key, cached in cached_values.items():
        values.setdefault(key, cached)
    for key, baseline in load_verified_baselines().items():
        values.setdefault(key, baseline)
    return values


def signal_for(key: str, value: Any) -> str:
    if value is None:
        return "PENDING"
    if key == "pmi_manufacturing":
        return "GREEN" if float(value) >= 50 else "YELLOW"
    if key == "cpi":
        return "GREEN" if float(value) <= 4.5 else "YELLOW"
    if key in {"dxy", "us_10y_yield", "oil_prices"}:
        return "YELLOW"
    return "GREEN"

def direction_for(key: str, value: Any) -> str:
    if value is None:
        return "flat"
    if key in {"dxy", "oil_prices", "us_10y_yield", "interbank_rate"}:
        return "up"
    if key in {"cpi"}:
        return "down"
    return "flat"


def card_change_label(card: dict[str, Any]) -> str:
    health = "OK" if card["value"] is not None else "CHECK"
    if card.get("vip"):
        return f'VIP · {card["frequency"]} · {card["source_quality"]} · {health}'
    return f'{card["frequency"]} · {card["source_quality"]} · {health}'


def build_cards(now: datetime) -> list[dict[str, Any]]:
    values = live_values()
    cards = []
    for spec in SPECS:
        live = values.get(spec.key, {})
        value = live.get("value")
        unit = live.get("unit", spec.unit)
        available = value is not None
        card = {
            "key": spec.key,
            "name_vi": spec.name_vi,
            "group": spec.group,
            "group_name": GROUPS[spec.group],
            "priority": spec.priority,
            "definition": spec.definition,
            "why_it_matters": spec.why_it_matters,
            "value": value,
            "unit": unit,
            "status": "available" if available else "awaiting_official_source",
            "signal": signal_for(spec.key, value),
            "source_primary": live.get("source_live", spec.source_primary),
            "source_url": live.get("source_url", spec.source_url),
            "source_quality": live.get("source_quality", "SOURCE_MONITOR"),
            "source_note": live.get("source_note"),
            "as_of": live.get("as_of", now.date().isoformat()),
            "frequency": VIP_FREQUENCIES.get(spec.key, "monitor"),
            "vip": VIP_FREQUENCIES.get(spec.key) in {"monthly", "yearly"},
            "forecast_definition_id": FORECAST_DEFINITION_IDS.get(spec.key),
            "direction": direction_for(spec.key, value),
            "narrative": (
                f"{spec.name_vi} hiện có dữ liệu tự động từ {spec.source_primary}. "
                f"Giá trị mới nhất là {value} {unit}, dùng để theo dõi {spec.why_it_matters.lower()}"
                if available
                else f"{spec.name_vi} đang chờ bản công bố chính thức từ {spec.source_primary}. "
                "Dashboard vẫn giữ card theo dõi nguồn, nhưng không dựng số thay thế khi chưa có dữ liệu chắc chắn."
            ),
        }
        cards.append(card)
    return sorted(cards, key=lambda c: (c["group"], c["priority"]))


def load_verified_history() -> dict[str, list[dict[str, Any]]]:
    try:
        data = json.loads(VERIFIED_HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    active_keys = {spec.key for spec in SPECS}
    raw_series = data.get("series", {}) if isinstance(data, dict) else {}
    return {
        str(key): [dict(point) for point in points if isinstance(point, dict) and point.get("value") is not None]
        for key, points in raw_series.items()
        if key in active_keys and isinstance(points, list)
    }


def normalized_data_date(raw: Any, fallback: datetime | None = None) -> str:
    value = str(raw or "")
    exact = re.search(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", value)
    if exact:
        year, month, day = (int(part) for part in exact.groups())
        try:
            return datetime(year, month, day).date().isoformat()
        except ValueError:
            pass
    monthly = re.search(r"(20\d{2})[-/](\d{1,2})", value)
    if monthly:
        year, month = (int(part) for part in monthly.groups())
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}-{monthrange(year, month)[1]:02d}"
    return (fallback or datetime.now(timezone.utc)).date().isoformat()


def update_history(cards: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    if HISTORY_FILE.exists():
        try:
            history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            history = {"series": {}}
    else:
        history = {"series": {}}

    active_keys = {str(card["key"]) for card in cards}
    existing_series = history.get("series", {}) if isinstance(history.get("series"), dict) else {}
    verified_series = load_verified_history()
    series: dict[str, list[dict[str, Any]]] = {}

    for card in cards:
        key = str(card["key"])
        points = [*verified_series.get(key, []), *existing_series.get(key, [])]
        current_date = normalized_data_date(card.get("as_of"), now)
        current_bucket = history_bucket(card, current_date)
        points = compact_bucket_points(points, card)
        points = [point for point in points if str(point.get("bucket", "")) <= current_bucket]

        if card.get("value") is not None:
            points.append(
                {
                    "date": current_date,
                    "bucket": current_bucket,
                    "value": card["value"],
                    "unit": card.get("unit"),
                    "source": card.get("source_primary"),
                    "source_url": card.get("source_url"),
                    "source_quality": card.get("source_quality"),
                    "source_note": card.get("source_note"),
                    "forecast_definition_id": card.get("forecast_definition_id"),
                }
            )
        series[key] = compact_bucket_points(points, card)[-HISTORY_LIMIT:]

    for key in list(series):
        if key not in active_keys:
            series.pop(key, None)
    history["series"] = series
    history["policy"] = {
        "retention_max_points": HISTORY_LIMIT,
        "retention_min_target_points": 30,
        "stored_keys": sorted(active_keys),
        "frequency_rule": {
            "daily": "one point per day",
            "monthly_or_yearly_vip": "one point per month/period, not one duplicate point every day",
            "weekly_snapshot": "one point per ISO week",
            "event_or_meeting": "one point per dated observation",
        },
        "note": "All 41 indicators retain dated observations. Verified older values are merged from data/verified_history.json; no historical value is invented.",
    }
    return history


def history_bucket(card: dict[str, Any], data_date: str | datetime) -> str:
    frequency = card.get("frequency", "daily")
    date = normalized_data_date(data_date, data_date if isinstance(data_date, datetime) else None)
    if frequency in {"monthly", "yearly"} or card.get("vip"):
        return date[:7]
    if frequency == "weekly_snapshot":
        year, week, _ = datetime.fromisoformat(date).isocalendar()
        return f"{year}-W{week:02d}"
    return date


def compact_bucket_points(points: list[dict[str, Any]], card: dict[str, Any]) -> list[dict[str, Any]]:
    by_bucket: dict[str, dict[str, Any]] = {}
    for point in points:
        bucket = bucket_from_existing_point(point, card)
        if not bucket:
            continue
        normalized = dict(point)
        normalized["bucket"] = bucket
        normalized["date"] = normalized_point_date(normalized, card)
        by_bucket[bucket] = normalized
    return sorted(by_bucket.values(), key=lambda point: str(point.get("date", "")))


def normalized_point_date(point: dict[str, Any], card: dict[str, Any]) -> str:
    bucket = str(point.get("bucket") or "")
    if (card.get("frequency") in {"monthly", "yearly"} or card.get("vip")) and re.fullmatch(r"20\d{2}-\d{2}", bucket):
        year, month = (int(part) for part in bucket.split("-"))
        return f"{year:04d}-{month:02d}-{monthrange(year, month)[1]:02d}"
    return normalized_data_date(point.get("date"))


def bucket_from_existing_point(point: dict[str, Any], card: dict[str, Any]) -> str:
    stored_bucket = str(point.get("bucket") or "")
    if stored_bucket:
        return stored_bucket
    date = str(point.get("date", ""))
    frequency = card.get("frequency", "daily")
    if (frequency in {"monthly", "yearly"} or card.get("vip")) and len(date) >= 7:
        return date[:7]
    if frequency == "weekly_snapshot" and len(date) >= 10:
        try:
            parsed = datetime.fromisoformat(normalized_data_date(date))
            year, week, _ = parsed.isocalendar()
            return f"{year}-W{week:02d}"
        except ValueError:
            return date[:10]
    return date[:10]


def load_indicator_memory() -> dict[str, Any]:
    if not MEMORY_FILE.exists():
        return {"version": 1, "states": {}, "events": []}
    try:
        data = json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("invalid memory payload")
        data.setdefault("version", 1)
        data.setdefault("states", {})
        data.setdefault("events", [])
        return data
    except (OSError, ValueError, json.JSONDecodeError):
        return {"version": 1, "states": {}, "events": []}


def values_equal(previous: Any, current: Any) -> bool:
    if (
        isinstance(previous, (int, float))
        and not isinstance(previous, bool)
        and isinstance(current, (int, float))
        and not isinstance(current, bool)
    ):
        return math.isclose(float(previous), float(current), rel_tol=1e-9, abs_tol=1e-9)
    return previous == current


def memory_state_from_card(card: dict[str, Any], now_iso: str, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    changed_at = now_iso if previous is None else previous.get("last_changed_at", now_iso)
    return {
        "value": card["value"],
        "as_of": card.get("as_of"),
        "unit": card.get("unit"),
        "source_primary": card.get("source_primary"),
        "source_url": card.get("source_url"),
        "source_quality": card.get("source_quality"),
        "source_note": card.get("source_note"),
        "first_seen_at": previous.get("first_seen_at", now_iso) if previous else now_iso,
        "last_seen_at": now_iso,
        "last_changed_at": changed_at,
    }


def is_newer_data_period(previous_as_of: Any, current_as_of: Any) -> bool:
    if not previous_as_of or not current_as_of:
        return False
    return normalized_data_date(current_as_of) > normalized_data_date(previous_as_of)


def memory_change_event(
    card: dict[str, Any],
    previous: dict[str, Any] | None,
    now_iso: str,
    event_type: str,
) -> dict[str, Any]:
    old_value = previous.get("value") if previous else None
    new_value = card.get("value")
    same_basis = previous is None or str(previous.get("unit") or "") == str(card.get("unit") or "")
    absolute_change = None
    percent_change = None
    if same_basis and numeric_value(old_value) is not None and numeric_value(new_value) is not None:
        absolute_change = round(float(new_value) - float(old_value), 8)
        if float(old_value) != 0:
            percent_change = round(absolute_change / abs(float(old_value)) * 100, 6)
    return {
        "id": f'{card["key"]}:{now_iso}',
        "key": str(card["key"]),
        "name_vi": card.get("name_vi"),
        "event_type": event_type,
        "detected_at": now_iso,
        "previous_value": old_value,
        "current_value": new_value,
        "absolute_change": absolute_change,
        "percent_change": percent_change,
        "previous_unit": previous.get("unit") if previous else None,
        "unit": card.get("unit"),
        "previous_as_of": previous.get("as_of") if previous else None,
        "as_of": card.get("as_of"),
        "source_primary": card.get("source_primary"),
        "source_url": card.get("source_url"),
        "source_quality": card.get("source_quality"),
        "source_note": card.get("source_note"),
        "ai_status": "pending",
    }


def update_indicator_memory(
    cards: list[dict[str, Any]],
    now: datetime,
    previous_memory: dict[str, Any] | None = None,
) -> dict[str, Any]:
    memory = previous_memory if previous_memory is not None else load_indicator_memory()
    states = memory.setdefault("states", {})
    events = memory.setdefault("events", [])
    active_keys = {str(card["key"]) for card in cards}
    for key in list(states):
        if key not in active_keys:
            states.pop(key, None)
    events = [event for event in events if str(event.get("key")) in active_keys]
    memory["events"] = events
    now_iso = now.isoformat()
    bootstrap = not states

    for card in cards:
        if card.get("value") is None:
            continue
        key = str(card["key"])
        previous = states.get(key)
        current = memory_state_from_card(card, now_iso, previous)

        value_changed = previous is not None and not values_equal(previous.get("value"), card["value"])
        period_advanced = previous is not None and is_newer_data_period(previous.get("as_of"), card.get("as_of"))

        if value_changed and period_advanced:
            current["last_changed_at"] = now_iso
            same_basis = str(previous.get("unit") or "") == str(card.get("unit") or "")
            events.append(memory_change_event(card, previous, now_iso, "change" if same_basis else "measurement_basis_change"))
        elif value_changed:
            if previous.get("as_of") and card.get("as_of") and normalized_data_date(card.get("as_of")) < normalized_data_date(previous.get("as_of")):
                current = {**previous, "last_seen_at": now_iso}
            else:
                current["last_changed_at"] = now_iso
                current["last_same_period_correction_at"] = now_iso
        elif period_advanced:
            events.append(memory_change_event(card, previous, now_iso, "new_period_same_value"))
        elif previous is None and not bootstrap:
            events.append(memory_change_event(card, None, now_iso, "new_data"))
        states[key] = current

    memory["events"] = events[-MEMORY_EVENT_LIMIT:]
    memory["updated_at"] = now_iso
    memory["version"] = 1
    return memory


def load_previous_gemini_analysis() -> dict[str, Any] | None:
    if not GEMINI_ANALYSIS_FILE.exists():
        return None
    try:
        data = json.loads(GEMINI_ANALYSIS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def valid_source_urls(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    urls: list[str] = []
    for raw in value:
        url = str(raw or "").strip()
        parsed = urlparse(url)
        hostname = str(parsed.hostname or "").casefold()
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or not hostname
            or parsed.username
            or parsed.password
            or len(url) > 2048
            or hostname == "localhost"
            or hostname.endswith(".localhost")
        ):
            continue
        try:
            address = ipaddress.ip_address(hostname.strip("[]"))
        except ValueError:
            address = None
        if address is not None and (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_unspecified
        ):
            continue
        if url not in urls:
            urls.append(url)
        if len(urls) >= 5:
            break
    return urls


def gemini_forecast_input_id(
    key: str,
    current: dict[str, Any],
    forecast_1m: dict[str, Any],
    forecast_3m: dict[str, Any],
    *,
    model: str | None = None,
) -> str:
    locked_input = {
        "key": key,
        "forecast_definition_id": FORECAST_DEFINITION_IDS.get(key),
        "gemini_model": model or "gemini-3.6-flash",
        "scenario_policy_version": GEMINI_SCENARIO_POLICY_VERSION,
        "current": {
            "value": current.get("value"),
            "unit": current.get("unit"),
            "date": current.get("date"),
        },
        "forecast_1m": {
            field: forecast_1m.get(field)
            for field in ("value", "low", "high", "as_of")
        },
        "forecast_3m": {
            field: forecast_3m.get(field)
            for field in ("value", "low", "high", "as_of")
        },
    }
    digest = hashlib.sha256(
        json.dumps(
            locked_input,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:20]
    return f"{key}:{digest}"


def build_gemini_forecast_contexts(
    cards: list[dict[str, Any]],
    forecast_insights: dict[str, dict[str, Any]] | None,
    *,
    model: str | None = None,
) -> list[dict[str, Any]]:
    if not forecast_insights:
        return []
    card_lookup = {str(card.get("key")): card for card in cards}
    contexts: list[dict[str, Any]] = []
    for key, insight in forecast_insights.items():
        # The trade balance is reconciled from export minus import, so it must
        # not receive an independent AI adjustment that could break identity.
        if key == "trade_balance" or insight.get("forecast_status") != "MODEL_ESTIMATE":
            continue
        forecast_1m = insight.get("forecast_1m")
        forecast_3m = insight.get("forecast_3m")
        current = insight.get("current")
        if not all(isinstance(item, dict) for item in (current, forecast_1m, forecast_3m)):
            continue
        if any(
            numeric_value(forecast.get(field)) is None
            for forecast in (forecast_1m, forecast_3m)
            for field in ("value", "low", "high")
        ):
            continue
        input_id = gemini_forecast_input_id(
            key,
            current,
            forecast_1m,
            forecast_3m,
            model=model,
        )
        card = card_lookup.get(key, {})
        contexts.append(
            {
                "key": key,
                "name_vi": card.get("name_vi") or insight.get("name_vi") or key,
                "input_id": input_id,
                "forecast_definition_id": FORECAST_DEFINITION_IDS.get(key),
                "scenario_policy_version": GEMINI_SCENARIO_POLICY_VERSION,
                "current": {
                    "value": current.get("value"),
                    "unit": current.get("unit"),
                    "as_of": current.get("date"),
                    "source": current.get("source") or card.get("source_primary"),
                    "source_url": current.get("source_url") or card.get("source_url"),
                },
                "forecast_1m": {
                    field: forecast_1m.get(field)
                    for field in ("value", "low", "high", "as_of")
                },
                "forecast_3m": {
                    field: forecast_3m.get(field)
                    for field in ("value", "low", "high", "as_of")
                },
                "model_method": insight.get("method"),
            }
        )
    return contexts


def sanitize_gemini_analysis(
    raw: dict[str, Any] | None,
    allowed_keys: set[str],
    forecast_contexts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Keep sourced context and only bounded candidates tied to locked inputs."""
    if not isinstance(raw, dict):
        return {"summary_vi": "", "indicators": [], "forecast_scenarios": []}
    indicators = []
    seen: set[str] = set()
    for item in raw.get("indicators", []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        if key not in allowed_keys or key in seen:
            continue
        seen.add(key)
        sources = valid_source_urls(item.get("sources"))
        reason = str(item.get("reason_short") or "").strip()
        # Numbers are rendered from deterministic change events instead.  A
        # digit in AI prose could be a new, unverified claim, so discard it.
        if not sources or re.search(r"\d", reason):
            reason = ""
        confidence = str(item.get("confidence") or "LOW").upper()
        if confidence not in {"LOW", "MEDIUM", "HIGH"}:
            confidence = "LOW"
        indicators.append(
            {
                "key": key,
                "reason_short": reason,
                "confidence": confidence if reason else "LOW",
                "sources": sources,
                "evidence_status": "url_provided" if reason else "unverified",
                "grounding_status": (
                    "model_provided_url_not_independently_verified" if reason else "unverified"
                ),
                "event_id": item.get("event_id"),
                "forecast_1m": None,
                "forecast_3m": None,
            }
        )
    allowed_forecasts = {
        (str(context.get("key") or ""), str(context.get("input_id") or "")): context
        for context in forecast_contexts or []
    }
    forecast_scenarios: list[dict[str, Any]] = []
    seen_scenarios: set[str] = set()
    for item in raw.get("forecast_scenarios", []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        input_id = str(item.get("input_id") or "")
        context = allowed_forecasts.get((key, input_id))
        if context is None or key in seen_scenarios:
            continue
        decision = str(item.get("decision") or "").upper()
        if decision == "KEEP_BASELINE":
            seen_scenarios.add(key)
            forecast_scenarios.append(
                {
                    "key": key,
                    "input_id": input_id,
                    "decision": "KEEP_BASELINE",
                    "forecast_1m": float(context["forecast_1m"]["value"]),
                    "forecast_3m": float(context["forecast_3m"]["value"]),
                    "reason_short": "Chưa đủ bằng chứng để điều chỉnh kịch bản nền.",
                    "confidence": "LOW",
                    "sources": valid_source_urls(item.get("sources")),
                    "evidence_status": "baseline_retained",
                    "grounding_status": "no_valid_grounded_adjustment",
                    "model": item.get("model"),
                    "generated_at": item.get("generated_at"),
                }
            )
            continue
        if decision != "ADJUST_WITHIN_BOUNDS":
            continue
        sources = valid_source_urls(item.get("sources"))
        candidate_1m = numeric_value(item.get("forecast_1m"))
        candidate_3m = numeric_value(item.get("forecast_3m"))
        if not sources or candidate_1m is None or candidate_3m is None:
            continue
        baseline_1m = context["forecast_1m"]
        baseline_3m = context["forecast_3m"]
        if not (
            float(baseline_1m["low"]) <= candidate_1m <= float(baseline_1m["high"])
            and float(baseline_3m["low"]) <= candidate_3m <= float(baseline_3m["high"])
        ):
            continue
        current_value = numeric_value(context.get("current", {}).get("value"))
        if key in NONNEGATIVE_CUMULATIVE_KEYS:
            if current_value is None:
                continue
            current_date = context.get("current", {}).get("as_of") or context.get("current", {}).get("date")
            current_year = normalized_data_date(current_date).split("-", 1)[0]
            one_year = normalized_data_date(baseline_1m.get("as_of")).split("-", 1)[0]
            three_year = normalized_data_date(baseline_3m.get("as_of")).split("-", 1)[0]
            if current_year == one_year and candidate_1m < current_value:
                continue
            if one_year == three_year and candidate_3m < candidate_1m:
                continue
        reason = str(item.get("reason_short") or "").strip()
        if re.search(r"\d", reason):
            reason = ""
        if not reason:
            continue
        model_reported_confidence = str(item.get("confidence") or "LOW").upper()
        if model_reported_confidence not in {"LOW", "MEDIUM", "HIGH"}:
            model_reported_confidence = "LOW"
        seen_scenarios.add(key)
        forecast_scenarios.append(
            {
                "key": key,
                "input_id": input_id,
                "forecast_1m": candidate_1m,
                "forecast_3m": candidate_3m,
                "reason_short": reason,
                "confidence": "LOW",
                "model_reported_confidence": model_reported_confidence,
                "decision": "ADJUST_WITHIN_BOUNDS",
                "sources": sources,
                "evidence_status": "url_provided",
                "grounding_status": "model_provided_url_not_independently_verified",
                "model": item.get("model"),
                "generated_at": item.get("generated_at"),
            }
        )

    summary = str(raw.get("summary_vi") or "").strip()
    if re.search(r"\d", summary):
        summary = ""
    return {
        "summary_vi": summary,
        "indicators": indicators,
        "forecast_scenarios": forecast_scenarios,
        "policy": "bounded_ai_scenario_candidates_never_override_observed_facts",
    }


def latest_pending_events(memory: dict[str, Any]) -> list[dict[str, Any]]:
    latest_by_key: dict[str, dict[str, Any]] = {}
    for event in memory.get("events", []):
        if event.get("ai_status") != "pending":
            continue
        key = str(event.get("key") or "")
        if not key:
            continue
        previous_pending = latest_by_key.get(key)
        if previous_pending is not None:
            previous_pending["ai_status"] = "superseded"
            previous_pending["superseded_by"] = event.get("id")
        latest_by_key[key] = event
    return sorted(latest_by_key.values(), key=lambda event: str(event.get("detected_at") or ""))


def analyze_indicator_changes(
    memory: dict[str, Any],
    cards: list[dict[str, Any]],
    now: datetime,
    forecast_insights: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    pending = latest_pending_events(memory)
    model = os.environ.get("GEMINI_MODEL") or "gemini-3.6-flash"
    forecast_contexts = build_gemini_forecast_contexts(
        cards,
        forecast_insights,
        model=model,
    )
    previous = load_previous_gemini_analysis()
    allowed_card_keys = {str(card.get("key") or "") for card in cards}
    previous_analysis_data = sanitize_gemini_analysis(
        previous.get("analysis_data") if isinstance(previous, dict) else None,
        allowed_card_keys,
        forecast_contexts,
    )
    pending_keys = {str(event.get("key") or "") for event in pending}
    previous_analysis_data["indicators"] = [
        item
        for item in previous_analysis_data.get("indicators", [])
        if str(item.get("key") or "") not in pending_keys
    ]
    cached_input_ids = {
        str(item.get("input_id") or "")
        for item in previous_analysis_data.get("forecast_scenarios", [])
        if isinstance(item, dict)
    }
    missing_forecast_contexts = [
        context
        for context in forecast_contexts
        if str(context.get("input_id") or "") not in cached_input_ids
    ]
    if not pending and not missing_forecast_contexts:
        if previous and previous.get("status") == "success":
            return {**previous, "analysis_data": previous_analysis_data}
        return {
            "status": "no_change",
            "model": model,
            "generated_at": now.isoformat(),
            "event_count": 0,
            "forecast_scenario_count": len(
                previous_analysis_data.get("forecast_scenarios", [])
            ),
            "analysis_vi": "Chua phat hien bien dong moi de phan tich.",
            "analysis_data": previous_analysis_data,
        }

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return {
            "status": "waiting_for_api_key",
            "model": model,
            "generated_at": now.isoformat(),
            "event_count": len(pending),
            "forecast_scenario_count": len(
                previous_analysis_data.get("forecast_scenarios", [])
            ),
            "analysis_vi": "Da luu bien dong; dang cho GEMINI_API_KEY de phan tich.",
            "analysis_data": previous_analysis_data,
        }

    selected = pending[:GEMINI_EVENT_BATCH_LIMIT]
    selected_forecast_contexts = missing_forecast_contexts[:GEMINI_FORECAST_BATCH_LIMIT]
    selected_keys = {str(event.get("key")) for event in selected}
    context = [
        {
            "key": card["key"],
            "name_vi": card["name_vi"],
            "value": card["value"],
            "unit": card["unit"],
            "as_of": card.get("as_of"),
            "source": card.get("source_primary"),
            "source_url": card.get("source_url"),
            "source_quality": card.get("source_quality"),
            "source_note": card.get("source_note"),
        }
        for card in cards
        if card.get("value") is not None and str(card.get("key")) in selected_keys
    ]
    response_schema = {
        "type": "object",
        "properties": {
            "summary_vi": {"type": "string"},
            "indicators": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "reason_short": {"type": "string"},
                        "confidence": {
                            "type": "string",
                            "enum": ["LOW", "MEDIUM", "HIGH"],
                        },
                        "sources": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["key", "reason_short", "confidence", "sources"],
                },
            },
            "forecast_scenarios": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "input_id": {"type": "string"},
                        "decision": {
                            "type": "string",
                            "enum": ["KEEP_BASELINE", "ADJUST_WITHIN_BOUNDS"],
                        },
                        "forecast_1m": {"type": "number"},
                        "forecast_3m": {"type": "number"},
                        "reason_short": {"type": "string"},
                        "confidence": {
                            "type": "string",
                            "enum": ["LOW"],
                        },
                        "sources": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": [
                        "key",
                        "input_id",
                        "decision",
                        "forecast_1m",
                        "forecast_3m",
                        "reason_short",
                        "confidence",
                        "sources",
                    ],
                },
            },
        },
        "required": ["summary_vi", "indicators", "forecast_scenarios"],
    }
    prompt = f"""
Bạn là chuyên gia phân tích kinh tế Việt Nam. Dữ liệu trong CHANGE_EVENTS và CURRENT_CONTEXT là
dữ liệu đầu vào đã được hệ thống thu thập; không được sửa số, tự điền số, hay biến kịch bản thành sự thật.
FORECAST_BASELINES là khoảng kịch bản do mô hình ViMO khóa sẵn, tách biệt hoàn toàn với số liệu quan sát.
Hãy dùng Google Search để tìm nguyên nhân và bối cảnh từ nguồn chính thống hoặc báo chí uy tín.

Yêu cầu giọng điệu đầu tư trung lập và thận trọng:
- Không dùng ngôn ngữ hô hào, giật gân hoặc mặc định chỉ số tăng là tốt cho cổ phiếu.
- Nêu cả tác động thuận lợi và bất lợi; ưu tiên rủi ro, độ trễ và điều kiện cần xác nhận.
- Không suy rộng từ một chỉ số sang toàn thị trường. Không đưa nhận định mua/bán tổng thể.
- Phần indicators chỉ phân tích các key có trong CHANGE_EVENTS. Phần forecast_scenarios xử lý riêng mọi key có trong FORECAST_BASELINES.
- Với mỗi phần tử FORECAST_BASELINES, phải chọn đúng một decision:
  KEEP_BASELINE khi không có bằng chứng liên quan đủ mạnh; ADJUST_WITHIN_BOUNDS chỉ khi có bằng chứng liên quan.
- Với KEEP_BASELINE, chép đúng value nền cho 1 tháng và 3 tháng; sources có thể là mảng rỗng.
- Với ADJUST_WITHIN_BOUNDS, trả một ứng viên 1 tháng và 3 tháng nằm trong đúng low/high đã khóa
  và kèm URL HTTPS trực tiếp thực sự hỗ trợ điều chỉnh.
- Phải chép nguyên key và input_id. Không được đổi current, unit, as_of, low hoặc high.
- Không được bịa URL hoặc dùng URL không liên quan để hợp thức hóa điều chỉnh.

Chỉ trả về JSON hợp lệ theo response schema đã cung cấp, không dùng Markdown. summary_vi tối đa 80 từ.
Trong indicators, confidence có thể LOW, MEDIUM hoặc HIGH. Trong forecast_scenarios, confidence luôn LOW;
forecast_1m và forecast_3m bắt buộc là số, không phải chuỗi.

reason_short không được chép lại hoặc bổ sung bất kỳ con số nào; hệ thống sẽ tự hiển thị số cũ/mới từ
CHANGE_EVENTS. Chỉ giải thích bối cảnh định tính và phải có URL nguồn trực tiếp. Không có bằng chứng thì
nói rõ "chưa đủ bằng chứng". Các con số trong forecast_scenarios chỉ là kịch bản tham khảo bị giới hạn
bởi mô hình ViMO, không phải số liệu chính thức hay lời khuyên đầu tư cá nhân.

CHANGE_EVENTS:
{json.dumps(selected, ensure_ascii=False, indent=2)}

CURRENT_CONTEXT:
{json.dumps(context, ensure_ascii=False, indent=2)}

FORECAST_BASELINES:
{json.dumps(selected_forecast_contexts, ensure_ascii=False, indent=2)}
""".strip()

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        interaction = client.interactions.create(
            model=model,
            input=prompt,
            store=False,
            tools=[{"type": "google_search"}],
            generation_config={
                "max_output_tokens": 8192,
                "thinking_level": "high",
            },
            response_format=[
                {
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": response_schema,
                }
            ],
            timeout=60.0,
        )
        output_text = getattr(interaction, "output_text", None)
        if not output_text:
            steps = getattr(interaction, "steps", [])
            output_text = str(steps[-1]) if steps else ""
        if not output_text.strip():
            raise ValueError("Gemini returned an empty analysis")
        selected_keys = {str(event.get("key")) for event in selected}
        analysis_data = sanitize_gemini_analysis(
            extract_json_object(output_text),
            selected_keys,
            selected_forecast_contexts,
        )
        event_id_by_key = {
            str(event.get("key") or ""): event.get("id") for event in selected
        }
        for indicator in analysis_data.get("indicators", []):
            indicator["event_id"] = event_id_by_key.get(str(indicator.get("key") or ""))
        generated_at = now.isoformat()
        for scenario in analysis_data.get("forecast_scenarios", []):
            # Provenance is stamped by the application, never trusted from the
            # model response.
            scenario["model"] = model
            scenario["generated_at"] = generated_at
        # An explicit KEEP_BASELINE decision is cached, but an omitted or
        # rejected item remains missing so a later run can retry it.  This
        # avoids freezing a partial/transient model response for the whole
        # observation period.
        selected_forecast_keys = {
            str(context.get("key") or "") for context in selected_forecast_contexts
        }
        prior_indicators = {
            str(item.get("key") or ""): item
            for item in previous_analysis_data.get("indicators", [])
            if isinstance(item, dict) and str(item.get("key") or "") not in selected_keys
        }
        prior_indicators.update(
            {
                str(item.get("key") or ""): item
                for item in analysis_data.get("indicators", [])
                if isinstance(item, dict)
            }
        )
        prior_scenarios = {
            str(item.get("key") or ""): item
            for item in previous_analysis_data.get("forecast_scenarios", [])
            if isinstance(item, dict)
            and str(item.get("key") or "") not in selected_forecast_keys
        }
        prior_scenarios.update(
            {
                str(item.get("key") or ""): item
                for item in analysis_data.get("forecast_scenarios", [])
                if isinstance(item, dict)
            }
        )
        analysis_data = {
            **analysis_data,
            "indicators": list(prior_indicators.values()),
            "forecast_scenarios": list(prior_scenarios.values()),
        }
        indicator_status_by_key = {
            str(item.get("key") or ""): str(item.get("evidence_status") or "unverified")
            for item in analysis_data.get("indicators", [])
            if isinstance(item, dict) and item.get("key")
        }
        handled_keys = set(indicator_status_by_key)
        selected_ids = {
            event["id"]
            for event in selected
            if str(event.get("key") or "") in handled_keys
        }
        for event in memory.get("events", []):
            if event.get("id") in selected_ids:
                event["ai_status"] = (
                    "analyzed"
                    if indicator_status_by_key.get(str(event.get("key") or "")) == "sourced"
                    else "analyzed_unverified"
                )
                event["ai_analyzed_at"] = now.isoformat()
        return {
            "status": "success",
            "model": model,
            "generated_at": now.isoformat(),
            "event_count": len(selected),
            "analyzed_event_count": len(selected_ids),
            "event_ids": sorted(selected_ids),
            "forecast_scenario_count": len(analysis_data["forecast_scenarios"]),
            "analysis_vi": analysis_data.get("summary_vi") or "Phân tích Gemini đã được kiểm tra và giới hạn.",
            "analysis_data": analysis_data or {},
        }
    except Exception as exc:
        error_type = type(exc).__name__.upper()
        print(f"Gemini analysis failed: {error_type}", file=sys.stderr)
        return {
            "status": "error",
            "model": model,
            "generated_at": now.isoformat(),
            "event_count": len(selected),
            "forecast_scenario_count": len(
                previous_analysis_data.get("forecast_scenarios", [])
            ),
            "error": "GEMINI_REQUEST_FAILED",
            "error_type": error_type,
            "analysis_vi": "Gemini chua phan tich duoc; bien dong van duoc giu trong hang doi.",
            "analysis_data": previous_analysis_data,
        }


def change_memory_summary(memory: dict[str, Any]) -> dict[str, int]:
    events = memory.get("events", [])
    return {
        "state_count": len(memory.get("states", {})),
        "event_count": len(events),
        "pending_ai_events": sum(1 for event in events if event.get("ai_status") == "pending"),
    }


def numeric_value(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def numeric_history_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}
    for point in points:
        value = numeric_value(point.get("value"))
        if value is None:
            continue
        raw_date = str(point.get("date") or "")
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", raw_date):
            continue
        try:
            date = datetime.fromisoformat(raw_date).date().isoformat()
        except ValueError:
            continue
        by_date[date] = {**point, "date": date, "value": value}
    return [by_date[date] for date in sorted(by_date)]


def add_calendar_months(date: str, months: int, *, month_end: bool = False) -> str:
    parsed = datetime.fromisoformat(normalized_data_date(date)).date()
    zero_based = parsed.year * 12 + parsed.month - 1 + months
    year, month_index = divmod(zero_based, 12)
    month = month_index + 1
    day = monthrange(year, month)[1] if month_end else min(parsed.day, monthrange(year, month)[1])
    return parsed.replace(year=year, month=month, day=day).isoformat()


def forecast_precision(value: float) -> int:
    magnitude = abs(value)
    if magnitude >= 1000:
        return 0
    if magnitude >= 100:
        return 1
    return 2


def rounded_forecast(value: float, reference: float) -> float:
    return round(value, forecast_precision(reference))


def forecast_decimal_places(value: float) -> int:
    shown = f"{float(value):.8f}".rstrip("0").rstrip(".")
    return len(shown.split(".", 1)[1]) if "." in shown else 0


def _triangular_cdf(value: float, low: float, mode: float, high: float) -> float:
    if value <= low:
        return 0.0
    if value >= high:
        return 1.0
    span = high - low
    if mode <= low:
        return 1.0 - ((high - value) / span) ** 2
    if mode >= high:
        return ((value - low) / span) ** 2
    if value <= mode:
        return ((value - low) ** 2) / (span * (mode - low))
    return 1.0 - ((high - value) ** 2) / (span * (high - mode))


def forecast_probability_bands(
    forecast: dict[str, Any] | None,
    reference: Any,
    *,
    confidence: str = "LOW",
    observations: Any = None,
) -> list[dict[str, Any]]:
    if not forecast:
        return []
    low = numeric_value(forecast.get("low"))
    mode = numeric_value(forecast.get("value"))
    high = numeric_value(forecast.get("high"))
    reference_value = numeric_value(reference)
    if (
        low is None
        or mode is None
        or high is None
        or reference_value is None
        or low >= high
        or mode < low
        or mode > high
    ):
        return []

    precision = max(
        forecast_precision(reference_value),
        forecast_decimal_places(low),
        forecast_decimal_places(mode),
        forecast_decimal_places(high),
    )
    display_step = 10.0 ** (-precision)
    band_count = 3 if (high - low) >= display_step * 6 else 2
    raw_boundaries = [
        low + (high - low) * index / band_count
        for index in range(band_count + 1)
    ]
    boundaries: list[float] = []
    for index, boundary in enumerate(raw_boundaries):
        rounded = (
            low
            if index == 0
            else high
            if index == band_count
            else round(boundary, precision)
        )
        if not boundaries or rounded > boundaries[-1]:
            boundaries.append(rounded)
    if len(boundaries) < 3:
        return []

    confidence_weight = {
        "LOW": 0.15,
        "MEDIUM": 0.35,
        "HIGH": 0.55,
    }.get(str(confidence).upper(), 0.15)
    observation_count = numeric_value(observations)
    if observation_count is not None and observation_count >= 2:
        observation_score = min(
            1.0,
            max(0.0, math.log(observation_count / 2.0) / math.log(30.0)),
        )
        confidence_weight = min(0.85, confidence_weight + 0.10 * observation_score)

    bands: list[dict[str, float]] = []
    for band_low, band_high in zip(boundaries, boundaries[1:]):
        triangular_mass = _triangular_cdf(
            band_high, low, mode, high
        ) - _triangular_cdf(
            band_low, low, mode, high
        )
        uniform_mass = (band_high - band_low) / (high - low)
        probability = (
            (1.0 - confidence_weight) * uniform_mass
            + confidence_weight * triangular_mass
        )
        if band_high > band_low and probability > 0:
            bands.append(
                {
                    "low": band_low,
                    "high": band_high,
                    "raw_probability": probability,
                }
            )

    percentages = [
        round(float(band["raw_probability"]) * 100, 1)
        for band in bands
    ]
    correction = round(100.0 - sum(percentages), 1)
    if percentages:
        largest_index = max(range(len(percentages)), key=percentages.__getitem__)
        percentages[largest_index] = round(percentages[largest_index] + correction, 1)
    probability_order = sorted(
        range(len(bands)),
        key=lambda index: (-percentages[index], bands[index]["low"]),
    )
    ranks = {band_index: rank + 1 for rank, band_index in enumerate(probability_order)}
    return [
        {
            "low": round(float(band["low"]), precision),
            "high": round(float(band["high"]), precision),
            "probability": percentages[index],
            "rank": ranks[index],
        }
        for index, band in enumerate(bands)
    ]


def with_probability_bands(
    forecast: dict[str, Any] | None,
    reference: Any,
    *,
    confidence: str = "LOW",
    observations: Any = None,
    horizon_months: int = 1,
) -> dict[str, Any] | None:
    if not forecast:
        return None
    center = numeric_value(forecast.get("value"))
    reference_value = numeric_value(reference)
    low = numeric_value(forecast.get("low"))
    high = numeric_value(forecast.get("high"))
    if center is not None and reference_value is not None:
        precision = forecast_precision(reference_value)
        display_step = 10.0 ** (-precision)
        if (
            low is None
            or high is None
            or low > center
            or high < center
            or high - low < display_step * 2
        ):
            relative_width = {
                "HIGH": 0.015,
                "MEDIUM": 0.025,
                "LOW": 0.04,
            }.get(str(confidence).upper(), 0.04)
            scale = max(abs(reference_value), abs(center), 1.0)
            half_width = max(
                scale * relative_width * math.sqrt(max(1, horizon_months)),
                display_step * 3,
            )
            forecast = {
                **forecast,
                "low": rounded_forecast(center - half_width, reference_value),
                "high": rounded_forecast(center + half_width, reference_value),
                "interval_inferred": True,
                "interval_method": "confidence_scaled_reference_width_v1",
            }
    bands = forecast_probability_bands(
        forecast,
        reference,
        confidence=confidence,
        observations=observations,
    )
    if not bands:
        return forecast
    return {
        **forecast,
        "probability_bands": bands,
        "probability_kind": "heuristic_scenario_weight",
        "probability_method": "confidence_weighted_triangular_scenario_v1",
        "probability_total": 100.0,
        "probability_calibrated": False,
    }


def trend_forecast(
    points: list[dict[str, Any]],
    *,
    current_value: Any = None,
    current_date: str | None = None,
    month_end: bool = False,
) -> dict[str, Any] | None:
    numeric_points = numeric_history_points(points)[-6:]
    if len(numeric_points) < 2:
        return None
    first = numeric_points[0]
    last = numeric_points[-1]
    if current_date and last["date"] != normalized_data_date(current_date):
        return None
    first_date = datetime.fromisoformat(first["date"])
    last_date = datetime.fromisoformat(last["date"])
    elapsed_days = max(1, (last_date - first_date).days)
    current = float(last["value"])
    expected_current = numeric_value(current_value)
    if current_value is not None and (
        expected_current is None
        or not math.isclose(current, expected_current, rel_tol=1e-9, abs_tol=1e-9)
    ):
        return None
    slope_per_day = (current - float(first["value"])) / elapsed_days
    recent_change = current - float(numeric_points[-2]["value"])
    scale = max(abs(current), abs(recent_change), 1.0)

    one_month_delta = max(-scale * 0.15, min(scale * 0.15, slope_per_day * 30 * 0.50))
    three_month_delta = max(-scale * 0.30, min(scale * 0.30, slope_per_day * 90 * 0.35))
    uncertainty = max(scale * 0.02, abs(recent_change) * 0.35)
    uncertainty = min(uncertainty, scale * 0.12)
    one_center = current + one_month_delta
    three_center = current + three_month_delta
    forecast_1m = {
        "value": rounded_forecast(one_center, current),
        "low": rounded_forecast(one_center - uncertainty, current),
        "high": rounded_forecast(one_center + uncertainty, current),
        "as_of": add_calendar_months(last["date"], 1, month_end=month_end),
    }
    forecast_3m = {
        "value": rounded_forecast(three_center, current),
        "low": rounded_forecast(three_center - uncertainty * 1.6, current),
        "high": rounded_forecast(three_center + uncertainty * 1.6, current),
        "as_of": add_calendar_months(last["date"], 3, month_end=month_end),
    }
    input_provider = str(last.get("source") or "Chuỗi lịch sử đã xác minh")
    source_url = str(last.get("source_url") or "")
    model_source = {
        "provider": "Mô hình ViMO",
        "input_provider": input_provider,
        "source_kind": "local_observed_history",
        "source_url": source_url,
        "as_of": last["date"],
        "forecast_1m": forecast_1m,
        "forecast_3m": forecast_3m,
        "observations": len(numeric_points),
        "span_days": elapsed_days,
        "method": "Damped deterministic trend scenario from dated observed history.",
        "official": False,
    }
    return {
        "forecast_status": "MODEL_ESTIMATE",
        "forecast_1m": forecast_1m,
        "forecast_3m": forecast_3m,
        "confidence": "LOW",
        "forecast_sources": [model_source],
        "source_count": 1,
        "method": (
            f"Kịch bản xu hướng giảm chấn từ {len(numeric_points)} kỳ quan sát "
            "cùng đơn vị; không phải dự báo nguồn hay số liệu chính thức."
        ),
        "warning": (
            f"ƯỚC TÍNH MÔ HÌNH: ngoại suy từ {len(numeric_points)} kỳ có nguồn "
            f"{input_provider}; độ bất định cao, không phải dự báo chính thức "
            "hay đồng thuận nguồn."
        ),
        "observations": len(numeric_points),
    }


def legacy_forecast_unit_signature(key: str, unit: Any) -> str:
    signature = re.sub(r"\s+", " ", str(unit or "").strip().casefold())
    if key in FORECASTABLE_CUMULATIVE_KEYS or key == "state_investment":
        signature = re.sub(r"\s*\([^)]*\)\s*$", "", signature)
    if key in {"iip", "retail"}:
        signature = re.sub(r"\s+lũy kế.*$", "", signature)
    if key == "interbank_rate":
        signature = re.sub(r"\s+qua đêm$", "", signature)
    return signature.strip()


def compatible_forecast_points(
    card: dict[str, Any],
    points: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Select points with the same semantic definition, tolerating legacy unit labels."""
    key = str(card.get("key") or "")
    expected_definition = str(
        card.get("forecast_definition_id") or FORECAST_DEFINITION_IDS.get(key) or ""
    )
    current_unit = str(card.get("unit") or "")
    compatible: list[dict[str, Any]] = []
    for point in points:
        point_definition = str(point.get("forecast_definition_id") or "")
        if point_definition and expected_definition and point_definition != expected_definition:
            continue
        if point_definition and expected_definition:
            compatible.append(point)
            continue
        point_unit = str(point.get("unit") or "")
        if (
            point_unit
            and current_unit
            and legacy_forecast_unit_signature(key, point_unit)
            == legacy_forecast_unit_signature(key, current_unit)
        ):
            compatible.append(point)
    return compatible


def cumulative_forecast_precision(value: float) -> int:
    magnitude = abs(value)
    if magnitude >= 10000:
        return 0
    if magnitude >= 1000:
        return 1
    return 2


def cumulative_flow_forecast(
    key: str,
    points: list[dict[str, Any]],
    *,
    current_value: Any = None,
    current_date: str | None = None,
) -> dict[str, Any] | None:
    """Extend a YTD cumulative level with a shrunk monthly run-rate."""
    numeric_points = numeric_history_points(points)[-12:]
    if not numeric_points:
        return None
    last = numeric_points[-1]
    normalized_current_date = normalized_data_date(current_date)
    if current_date and last["date"] != normalized_current_date:
        return None
    current = float(last["value"])
    expected_current = numeric_value(current_value)
    if current_value is not None and (
        expected_current is None
        or not math.isclose(current, expected_current, rel_tol=1e-9, abs_tol=1e-9)
    ):
        return None

    last_date = datetime.fromisoformat(last["date"]).date()
    elapsed_months = max(1, last_date.month)
    average_monthly_flow = current / elapsed_months
    monthly_flows: list[float] = []
    for previous, observed in zip(numeric_points, numeric_points[1:]):
        previous_date = datetime.fromisoformat(previous["date"]).date()
        observed_date = datetime.fromisoformat(observed["date"]).date()
        if (
            observed_date.year != previous_date.year
            or observed_date.year != last_date.year
        ):
            continue
        month_gap = (
            (observed_date.year - previous_date.year) * 12
            + observed_date.month
            - previous_date.month
        )
        if month_gap <= 0:
            continue
        monthly_flow = (float(observed["value"]) - float(previous["value"])) / month_gap
        if key in NONNEGATIVE_CUMULATIVE_KEYS and monthly_flow < 0:
            continue
        monthly_flows.append(monthly_flow)

    recent_flow = (
        statistics.median(monthly_flows[-3:])
        if monthly_flows
        else average_monthly_flow
    )
    increment_count = len(monthly_flows)
    recent_weight = increment_count / (increment_count + 3.0)
    pace = (
        (1.0 - recent_weight) * average_monthly_flow
        + recent_weight * recent_flow
    )
    if key in NONNEGATIVE_CUMULATIVE_KEYS:
        pace = max(0.0, pace)

    precision = cumulative_forecast_precision(current)
    display_step = 10.0 ** (-precision)
    robust_sigma = 0.0
    if len(monthly_flows) >= 3:
        median_flow = statistics.median(monthly_flows)
        mad = statistics.median(abs(flow - median_flow) for flow in monthly_flows)
        robust_sigma = 1.4826 * mad
    if monthly_flows:
        sigma = max(
            robust_sigma,
            abs(pace) * 0.25,
            abs(recent_flow - average_monthly_flow),
            display_step,
        )
    else:
        sigma = max(abs(pace) * 0.35, display_step)
    if key == "fdi_registered":
        sigma *= 1.5

    def horizon(months: int) -> dict[str, Any]:
        target = datetime.fromisoformat(
            add_calendar_months(last["date"], months, month_end=True)
        ).date()
        same_year = target.year == last_date.year
        center = current + months * pace if same_year else target.month * pace
        half_width = sigma * math.sqrt(months)
        low = center - half_width
        high = center + half_width
        if key in NONNEGATIVE_CUMULATIVE_KEYS:
            floor = current if same_year else 0.0
            center = max(floor, center)
            low = max(floor, low)
            high = max(center, high)
        return {
            "value": round(center, precision),
            "low": round(low, precision),
            "high": round(high, precision),
            "as_of": target.isoformat(),
        }

    forecast_1m = horizon(1)
    forecast_3m = horizon(3)
    input_provider = str(last.get("source") or "Chuỗi lịch sử đã xác minh")
    source_url = str(last.get("source_url") or "")
    model_source = {
        "provider": "Mô hình ViMO",
        "input_provider": input_provider,
        "source_kind": "local_cumulative_history",
        "source_url": source_url,
        "as_of": last["date"],
        "forecast_1m": forecast_1m,
        "forecast_3m": forecast_3m,
        "observations": len(numeric_points),
        "effective_increments": increment_count,
        "average_monthly_flow": round(average_monthly_flow, precision + 2),
        "recent_monthly_flow": round(recent_flow, precision + 2),
        "shrunk_monthly_pace": round(pace, precision + 2),
        "method": "Shrunk YTD monthly-flow scenario with calendar-year reset.",
        "official": False,
    }
    evidence_note = (
        f"{increment_count} mức phát sinh quan sát được"
        if increment_count
        else "một mức lũy kế và nhịp bình quân từ đầu năm"
    )
    return {
        "forecast_status": "MODEL_ESTIMATE",
        "forecast_1m": forecast_1m,
        "forecast_3m": forecast_3m,
        "confidence": "LOW",
        "forecast_sources": [model_source],
        "source_count": 1,
        "method": (
            f"Kịch bản lũy kế dùng {evidence_note}, giảm chấn về nhịp bình quân; "
            "tự đặt lại mức lũy kế khi sang năm mới."
        ),
        "warning": (
            "ƯỚC TÍNH MÔ HÌNH: số lũy kế được kéo dài bằng nhịp phát sinh theo tháng; "
            "chưa phản ánh mùa vụ, điều chỉnh số liệu hoặc cú sốc chính sách."
        ),
        "observations": len(numeric_points),
        "model_kind": "cumulative_flow_run_rate_v1",
    }


def local_model_forecast(
    card: dict[str, Any],
    points: list[dict[str, Any]],
) -> dict[str, Any] | None:
    key = str(card.get("key") or "")
    compatible_points = compatible_forecast_points(card, points)
    forecast_date = normalized_data_date(card.get("as_of"))
    if card.get("frequency") == "monthly":
        parsed_date = datetime.fromisoformat(forecast_date).date()
        forecast_date = parsed_date.replace(
            day=monthrange(parsed_date.year, parsed_date.month)[1]
        ).isoformat()
    if key in FORECASTABLE_CUMULATIVE_KEYS | FORECASTABLE_CUMULATIVE_RATE_KEYS:
        return cumulative_flow_forecast(
            key,
            compatible_points,
            current_value=card.get("value"),
            current_date=forecast_date,
        )
    if key in FORECASTABLE_POINT_IN_TIME_KEYS:
        return trend_forecast(
            compatible_points,
            current_value=card.get("value"),
            current_date=forecast_date,
            month_end=card.get("frequency") == "monthly",
        )
    return None


def gemini_indicator_lookup(gemini_analysis: dict[str, Any]) -> dict[str, dict[str, Any]]:
    analysis_data = gemini_analysis.get("analysis_data", {})
    indicators = analysis_data.get("indicators", []) if isinstance(analysis_data, dict) else []
    return {
        str(item["key"]): item
        for item in indicators
        if isinstance(item, dict) and item.get("key")
    }


def gemini_forecast_lookup(gemini_analysis: dict[str, Any]) -> dict[str, dict[str, Any]]:
    analysis_data = gemini_analysis.get("analysis_data", {})
    scenarios = (
        analysis_data.get("forecast_scenarios", [])
        if isinstance(analysis_data, dict)
        else []
    )
    return {
        str(item["key"]): {
            **item,
            "model": item.get("model") or gemini_analysis.get("model"),
            "generated_at": item.get("generated_at") or gemini_analysis.get("generated_at"),
        }
        for item in scenarios
        if isinstance(item, dict) and item.get("key")
    }


def apply_bounded_gemini_scenario(
    key: str,
    current: dict[str, Any],
    forecast: dict[str, Any] | None,
    scenario: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if (
        not forecast
        or forecast.get("forecast_status") != "MODEL_ESTIMATE"
        or not isinstance(scenario, dict)
    ):
        return forecast
    forecast_1m = forecast.get("forecast_1m")
    forecast_3m = forecast.get("forecast_3m")
    if not isinstance(forecast_1m, dict) or not isinstance(forecast_3m, dict):
        return forecast
    expected_input_id = gemini_forecast_input_id(
        key,
        current,
        forecast_1m,
        forecast_3m,
        model=str(scenario.get("model") or "gemini-3.6-flash"),
    )
    if str(scenario.get("input_id") or "") != expected_input_id:
        return forecast
    if scenario.get("decision") == "KEEP_BASELINE":
        return forecast

    candidates = {
        "forecast_1m": numeric_value(scenario.get("forecast_1m")),
        "forecast_3m": numeric_value(scenario.get("forecast_3m")),
    }
    for horizon_key, base in (
        ("forecast_1m", forecast_1m),
        ("forecast_3m", forecast_3m),
    ):
        candidate = candidates[horizon_key]
        low = numeric_value(base.get("low"))
        high = numeric_value(base.get("high"))
        if candidate is None or low is None or high is None or not low <= candidate <= high:
            return forecast
    current_value = numeric_value(current.get("value"))
    if key in NONNEGATIVE_CUMULATIVE_KEYS:
        if current_value is None:
            return forecast
        current_year = normalized_data_date(current.get("date")).split("-", 1)[0]
        one_year = normalized_data_date(forecast_1m.get("as_of")).split("-", 1)[0]
        three_year = normalized_data_date(forecast_3m.get("as_of")).split("-", 1)[0]
        if current_year == one_year and candidates["forecast_1m"] < current_value:
            return forecast
        if one_year == three_year and candidates["forecast_3m"] < candidates["forecast_1m"]:
            return forecast

    reference_value = numeric_value(current.get("value"))
    if reference_value is None:
        return forecast
    precision = (
        cumulative_forecast_precision(reference_value)
        if key in FORECASTABLE_CUMULATIVE_KEYS
        else forecast_precision(reference_value)
    )

    def blend(base: dict[str, Any], candidate: float) -> dict[str, Any]:
        baseline_value = float(base["value"])
        blended_value = (
            (1.0 - GEMINI_FORECAST_WEIGHT) * baseline_value
            + GEMINI_FORECAST_WEIGHT * candidate
        )
        blended_value = min(float(base["high"]), max(float(base["low"]), blended_value))
        return {
            **base,
            "value": round(blended_value, precision),
            "baseline_value": baseline_value,
            "gemini_candidate_value": candidate,
            "gemini_weight": GEMINI_FORECAST_WEIGHT,
            "gemini_assisted": True,
        }

    blended_1m = blend(forecast_1m, float(candidates["forecast_1m"]))
    blended_3m = blend(forecast_3m, float(candidates["forecast_3m"]))
    gemini_source = {
        "provider": "Google Gemini",
        "model": scenario.get("model"),
        "source_kind": "bounded_ai_scenario",
        "source_url": (scenario.get("sources") or [""])[0],
        "source_urls": list(scenario.get("sources") or []),
        "as_of": scenario.get("generated_at"),
        "input_id": expected_input_id,
        "gemini_weight": GEMINI_FORECAST_WEIGHT,
        "method": "20% bounded blend inside the locked ViMO forecast interval.",
        "official": False,
    }
    return {
        **forecast,
        "forecast_status": "MODEL_ESTIMATE_GEMINI",
        "forecast_1m": blended_1m,
        "forecast_3m": blended_3m,
        "forecast_sources": [*forecast.get("forecast_sources", []), gemini_source],
        "source_count": int(forecast.get("source_count") or 0) + 1,
        "method": (
            f"{forecast.get('method', '')} Gemini bổ sung ứng viên có nguồn với trọng số "
            f"{int(GEMINI_FORECAST_WEIGHT * 100)}%, luôn nằm trong biên mô hình ViMO."
        ).strip(),
        "warning": (
            f"{forecast.get('warning', '')} Gemini chỉ hỗ trợ kịch bản trong biên đã khóa; "
            "không sửa dữ liệu quan sát và không nâng độ tin cậy."
        ).strip(),
        "gemini_assisted": True,
        "gemini_input_id": expected_input_id,
        "gemini_reason": scenario.get("reason_short") or None,
    }


def observed_change_reason(card: dict[str, Any], previous: dict[str, Any] | None) -> str:
    if previous is None:
        note = str(card.get("source_note") or "").strip()
        return note or "Chưa có kỳ trước cùng định nghĩa để xác định biến động."
    old_value = numeric_value(previous.get("value"))
    current_value = numeric_value(card.get("value"))
    if old_value is not None and current_value is not None:
        delta = current_value - old_value
        if math.isclose(delta, 0.0, abs_tol=1e-12):
            movement = "không đổi"
        else:
            movement = f"{'tăng' if delta > 0 else 'giảm'} {abs(delta):g} {card.get('unit') or ''}".strip()
        return (
            f"Giá trị {movement} so với kỳ {previous.get('date', 'trước')}. "
            "Đây là biến động quan sát được; nguyên nhân cụ thể chờ Gemini xác minh nguồn."
        )
    if values_equal(previous.get("value"), card.get("value")):
        return "Nội dung công bố không đổi so với kỳ dữ liệu trước."
    return "Nội dung công bố đã thay đổi; dữ liệu dạng chữ nên không nội suy số."


def build_card_insights(
    cards: list[dict[str, Any]],
    history: dict[str, Any],
    gemini_analysis: dict[str, Any],
    external_forecast_data: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    series = history.get("series", {})
    ai_lookup = gemini_indicator_lookup(gemini_analysis)
    ai_forecast_lookup = gemini_forecast_lookup(gemini_analysis)
    insights: dict[str, dict[str, Any]] = {}

    for card in cards:
        key = str(card["key"])
        points = list(series.get(key, []))
        current_date = normalized_data_date(card.get("as_of"))
        previous_candidates = [point for point in points if normalized_data_date(point.get("date")) < current_date]
        previous = previous_candidates[-1] if previous_candidates else None
        if key not in FORECASTABLE_KEYS:
            forecast = None
        elif (
            external_forecast_data is None
            or key in FORECASTABLE_CUMULATIVE_KEYS | FORECASTABLE_CUMULATIVE_RATE_KEYS
        ):
            # Compatibility for callers that explicitly omit the API
            # consensus layer. Cumulative semantics always stay on the local
            # run-rate model unless a future provider explicitly declares the
            # same definition and horizon basis.
            forecast = local_model_forecast(card, points)
        else:
            forecast = build_forecast_consensus(
                key,
                card.get("value"),
                external_forecast_data,
            )
            if forecast and forecast.get("forecast_status") == "INSUFFICIENT_SOURCES":
                local_scenario = local_model_forecast(card, points)
                if local_scenario:
                    forecast = local_scenario
        current_context = {
            "value": card.get("value"),
            "unit": card.get("unit"),
            "date": current_date,
        }
        ai_forecast_item = ai_forecast_lookup.get(key, {})
        forecast = apply_bounded_gemini_scenario(
            key,
            current_context,
            forecast,
            ai_forecast_item,
        )
        ai_item = ai_lookup.get(key, {})
        gemini_assisted = bool(forecast and forecast.get("gemini_assisted"))
        forecast_ai_reason = (
            str(ai_forecast_item.get("reason_short") or "").strip()
            if ai_forecast_item.get("evidence_status") == "url_provided"
            else ""
        )
        qualitative_ai_reason = (
            str(ai_item.get("reason_short") or "").strip()
            if ai_item.get("evidence_status") in {"sourced", "url_provided"}
            else ""
        )
        ai_reason = (
            forecast_ai_reason or qualitative_ai_reason
            if gemini_assisted
            else qualitative_ai_reason or forecast_ai_reason
        )
        ai_sources = (
            ai_forecast_item.get("sources", [])
            if gemini_assisted and forecast_ai_reason
            else ai_item.get("sources", [])
            if qualitative_ai_reason
            else ai_forecast_item.get("sources", [])
            if forecast_ai_reason
            else []
        )
        # The displayed reason remains deterministic. AI context is carried in
        # a separate, explicitly unverified field and cannot replace it.
        reason = observed_change_reason(card, previous)
        method = (
            forecast.get("method")
            if forecast
            else "Không ngoại suy: chuỗi chưa đủ kỳ cùng định nghĩa hoặc không phải chỉ tiêu thời điểm."
        )
        confidence = forecast.get("confidence") if forecast else "WAITING_FOR_DATA"
        forecast_1m = forecast.get("forecast_1m") if forecast else None
        forecast_3m = forecast.get("forecast_3m") if forecast else None
        forecast_observations = forecast.get("observations") if forecast else None
        if forecast_observations is None and forecast:
            source_observations = [
                numeric_value(source.get("observations"))
                for source in forecast.get("forecast_sources", [])
                if isinstance(source, dict)
            ]
            forecast_observations = max(
                (value for value in source_observations if value is not None),
                default=None,
            )
        if confidence == "LOW" and not (
            forecast and forecast.get("forecast_status")
        ):
            forecast_1m = None
            forecast_3m = None
            method = (
                "Có dưới 4 kỳ cùng định nghĩa; không hiển thị ngoại suy định lượng. "
                "Chờ thêm dữ liệu đã xác minh."
            )
        forecast_1m = with_probability_bands(
            forecast_1m,
            card.get("value"),
            confidence=confidence,
            observations=forecast_observations,
            horizon_months=1,
        )
        forecast_3m = with_probability_bands(
            forecast_3m,
            card.get("value"),
            confidence=confidence,
            observations=forecast_observations,
            horizon_months=3,
        )

        change = None
        old_numeric = numeric_value(previous.get("value")) if previous else None
        current_numeric = numeric_value(card.get("value"))
        if old_numeric is not None and current_numeric is not None:
            absolute = current_numeric - old_numeric
            change = {
                "absolute": round(absolute, 8),
                "percent": round(absolute / abs(old_numeric) * 100, 4) if old_numeric else None,
                "direction": "up" if absolute > 0 else "down" if absolute < 0 else "flat",
            }

        insights[key] = {
            "key": key,
            "name_vi": card["name_vi"],
            "current": {
                **current_context,
                "source": card.get("source_primary"),
                "source_url": card.get("source_url"),
            },
            "previous": previous,
            "change": change,
            "forecast_1m": forecast_1m,
            "forecast_3m": forecast_3m,
            "forecast_status": (
                forecast.get("forecast_status")
                if forecast
                else "NOT_FORECASTABLE"
                if key not in FORECASTABLE_KEYS
                else "INSUFFICIENT_SOURCES"
            ),
            "forecast_sources": forecast.get("forecast_sources", []) if forecast else [],
            "forecast_warning": forecast.get("warning") if forecast else None,
            "gemini_assisted": gemini_assisted,
            "gemini_input_id": forecast.get("gemini_input_id") if forecast else None,
            "gemini_grounding_status": (
                ai_forecast_item.get("grounding_status") if gemini_assisted else None
            ),
            "reason_short": reason,
            "ai_context_unverified": ai_reason or None,
            "confidence": confidence,
            "method": method,
            "ai_sources": ai_sources,
            "disclaimer": "Dự báo chỉ mang tính tham khảo, không phải số liệu chính thức hay khuyến nghị đầu tư.",
        }

    trade = insights.get("trade_balance")
    exports = insights.get("exports")
    imports = insights.get("imports")
    if trade and exports and imports:
        trade_current = trade.get("current", {})
        export_current = exports.get("current", {})
        import_current = imports.get("current", {})
        trade_value = numeric_value(trade_current.get("value"))
        export_value = numeric_value(export_current.get("value"))
        import_value = numeric_value(import_current.get("value"))
        current_dates = [
            str(trade_current.get("date") or ""),
            str(export_current.get("date") or ""),
            str(import_current.get("date") or ""),
        ]
        aligned_dates = all(current_dates) and len(set(current_dates)) == 1
        current_units = [
            legacy_forecast_unit_signature("trade_balance", trade_current.get("unit")),
            legacy_forecast_unit_signature("exports", export_current.get("unit")),
            legacy_forecast_unit_signature("imports", import_current.get("unit")),
        ]
        aligned_units = all(current_units) and len(set(current_units)) == 1
        identity_tolerance = max(
            0.02,
            0.001 * max(abs(export_value or 0.0), abs(import_value or 0.0), 1.0),
        )
        current_identity_holds = (
            trade_value is not None
            and export_value is not None
            and import_value is not None
            and math.isclose(
                trade_value,
                export_value - import_value,
                rel_tol=0.0,
                abs_tol=identity_tolerance,
            )
        )
        derived: dict[str, dict[str, Any]] = {}
        for horizon_key in ("forecast_1m", "forecast_3m") if aligned_dates and aligned_units and current_identity_holds else ():
            direct_forecast = trade.get(horizon_key)
            export_forecast = exports.get(horizon_key)
            import_forecast = imports.get(horizon_key)
            if not all(
                isinstance(item, dict)
                for item in (direct_forecast, export_forecast, import_forecast)
            ):
                derived = {}
                break
            horizon_dates = {
                str(direct_forecast.get("as_of") or ""),
                str(export_forecast.get("as_of") or ""),
                str(import_forecast.get("as_of") or ""),
            }
            if len(horizon_dates) != 1:
                derived = {}
                break
            direct_values = {
                field: numeric_value(direct_forecast.get(field))
                for field in ("value", "low", "high")
            }
            export_values = {
                field: numeric_value(export_forecast.get(field))
                for field in ("value", "low", "high")
            }
            import_values = {
                field: numeric_value(import_forecast.get(field))
                for field in ("value", "low", "high")
            }
            if any(
                value is None
                for value in (
                    *direct_values.values(),
                    *export_values.values(),
                    *import_values.values(),
                )
            ):
                derived = {}
                break
            precision = cumulative_forecast_precision(
                float(numeric_value(trade.get("current", {}).get("value")) or 0.0)
            )
            center = export_values["value"] - import_values["value"]
            lower_width = max(0.0, direct_values["value"] - direct_values["low"])
            upper_width = max(0.0, direct_values["high"] - direct_values["value"])
            derived[horizon_key] = {
                "value": round(center, precision),
                "low": round(center - lower_width, precision),
                "high": round(center + upper_width, precision),
                "as_of": export_forecast.get("as_of"),
                "derived_from": ["exports", "imports"],
                "uncertainty_from": "direct_trade_balance_run_rate",
            }
        if derived:
            gemini_assisted = bool(
                exports.get("gemini_assisted") or imports.get("gemini_assisted")
            )
            trade["forecast_1m"] = with_probability_bands(
                derived["forecast_1m"],
                trade.get("current", {}).get("value"),
                confidence="LOW",
                observations=2,
                horizon_months=1,
            )
            trade["forecast_3m"] = with_probability_bands(
                derived["forecast_3m"],
                trade.get("current", {}).get("value"),
                confidence="LOW",
                observations=2,
                horizon_months=3,
            )
            trade["forecast_status"] = (
                "MODEL_ESTIMATE_GEMINI" if gemini_assisted else "MODEL_ESTIMATE"
            )
            trade["confidence"] = "LOW"
            trade["gemini_assisted"] = gemini_assisted
            trade["gemini_components"] = [
                key
                for key, component in (("exports", exports), ("imports", imports))
                if component.get("gemini_assisted")
            ]
            trade["method"] = (
                "Đồng nhất kế toán: cán cân thương mại dự báo bằng xuất khẩu trừ nhập khẩu "
                "ở từng kỳ; độ rộng bất định giữ theo mô hình cán cân trực tiếp để tránh "
                "coi hai cực trị xuất/nhập khẩu là độc lập."
            )
            trade["forecast_warning"] = (
                "ƯỚC TÍNH MÔ HÌNH: kết quả phụ thuộc trực tiếp vào hai kịch bản xuất khẩu "
                "và nhập khẩu, không phải số công bố chính thức."
            )
            component_gemini_sources = [
                {**source, "component": component_key}
                for component_key, component in (("exports", exports), ("imports", imports))
                for source in component.get("forecast_sources", [])
                if isinstance(source, dict) and source.get("source_kind") == "bounded_ai_scenario"
            ]
            trade["forecast_sources"] = [
                {
                    "provider": "Mô hình ViMO",
                    "input_provider": "Xuất khẩu, nhập khẩu và lịch sử cán cân",
                    "source_kind": "derived_accounting_identity",
                    "source_url": trade_current.get("source_url"),
                    "component_source_urls": [
                        export_current.get("source_url"),
                        import_current.get("source_url"),
                    ],
                    "as_of": trade_current.get("date"),
                    "forecast_1m": trade["forecast_1m"],
                    "forecast_3m": trade["forecast_3m"],
                    "official": False,
                },
                *component_gemini_sources,
            ]
            if gemini_assisted:
                component_reasons = [
                    f"{component['name_vi']}: {component.get('ai_context_unverified')}"
                    for component in (exports, imports)
                    if component.get("gemini_assisted") and component.get("ai_context_unverified")
                ]
                trade["ai_context_unverified"] = " ".join(component_reasons) or None
                trade["ai_sources"] = list(
                    dict.fromkeys(
                        url
                        for component in (exports, imports)
                        if component.get("gemini_assisted")
                        for url in component.get("ai_sources", [])
                    )
                )
                trade["gemini_grounding_status"] = "component_model_provided_urls_not_independently_verified"
    return insights


def build_macro_strategy(cards: list[dict[str, Any]], gemini_analysis: dict[str, Any]) -> dict[str, Any]:
    values = {str(card["key"]): numeric_value(card.get("value")) for card in cards}
    positive: list[str] = []
    negative: list[str] = []
    neutral: list[str] = []
    score = 0

    if values.get("pmi_manufacturing") is not None:
        if values["pmi_manufacturing"] >= 52:
            score += 1
            positive.append(f"PMI {values['pmi_manufacturing']:g} cho thấy mở rộng tương đối rõ")
        elif values["pmi_manufacturing"] < 50:
            score -= 1
            negative.append(f"PMI {values['pmi_manufacturing']:g} dưới ngưỡng 50")
        else:
            neutral.append(f"PMI {values['pmi_manufacturing']:g} chỉ nhỉnh hơn ngưỡng 50, cần thêm kỳ xác nhận")
    if values.get("iip") is not None:
        if values["iip"] >= 8:
            score += 1
            positive.append(f"IIP tăng {values['iip']:g}% YoY")
        elif values["iip"] < 4:
            score -= 1
            negative.append(f"IIP chỉ tăng {values['iip']:g}% YoY")
    if values.get("retail") is not None:
        if values["retail"] >= 10:
            score += 1
            positive.append(f"Bán lẻ tăng {values['retail']:g}% YoY")
        elif values["retail"] < 5:
            score -= 1
            negative.append(f"Bán lẻ chỉ tăng {values['retail']:g}% YoY")
    if values.get("credit") is not None:
        if 4 <= values["credit"] <= 10:
            neutral.append(f"Tín dụng tăng {values['credit']:g}% YTD; chưa đủ để kết luận chất lượng dòng vốn")
        elif values["credit"] > 14:
            score -= 1
            negative.append(f"Tín dụng tăng nhanh {values['credit']:g}% YTD, cần theo dõi chất lượng tài sản")
        else:
            score -= 1
            negative.append(f"Tín dụng tăng thấp {values['credit']:g}% YTD")
    if values.get("cpi") is not None and values["cpi"] > 4.5:
        score -= 2
        negative.append(f"CPI {values['cpi']:g}% YoY tạo áp lực lãi suất")
    if values.get("trade_balance") is not None and values["trade_balance"] < 0:
        score -= 1
        negative.append(f"Cán cân thương mại âm {abs(values['trade_balance']):g} tỷ USD")
    elif values.get("trade_balance") is not None and values["trade_balance"] > 5:
        score += 1
        positive.append(f"Cán cân thương mại dương {values['trade_balance']:g} tỷ USD")
    if values.get("interbank_rate") is not None and values["interbank_rate"] > 6:
        score -= 1
        negative.append(f"Lãi suất liên ngân hàng {values['interbank_rate']:g}% còn cao")
    if values.get("dxy") is not None and values["dxy"] > 105:
        score -= 1
        negative.append(f"DXY {values['dxy']:g} gây áp lực lên tỷ giá")
    if values.get("us_10y_yield") is not None and values["us_10y_yield"] > 4.5:
        score -= 1
        negative.append(f"Lợi suất Mỹ 10Y {values['us_10y_yield']:g}% làm tăng chi phí vốn toàn cầu")
    if values.get("oil_prices") is not None and values["oil_prices"] > 90:
        score -= 1
        negative.append(f"Dầu {values['oil_prices']:g} USD/thùng làm tăng rủi ro chi phí")

    if score >= 4:
        stance = "CÓ THỂ TÍCH LŨY TỪNG PHẦN / KHÔNG MUA ĐUỔI"
    elif score >= 1:
        stance = "NẮM GIỮ / TÍCH LŨY RẤT CHỌN LỌC"
    elif score >= -2:
        stance = "NẮM GIỮ / CHỜ XÁC NHẬN"
    elif score >= -4:
        stance = "PHÒNG THỦ / HẠN CHẾ TĂNG TỶ TRỌNG"
    else:
        stance = "GIẢM TỶ TRỌNG RỦI RO"

    strategy = {
        "stance": stance,
        "score": score,
        "reason_short": "Tín hiệu thuận và bất lợi đang đan xen; chưa đủ cơ sở để nâng tỷ trọng trên diện rộng.",
        "positive_drivers": positive,
        "risk_drivers": negative,
        "neutral_drivers": neutral,
        "base_case": "Nắm giữ vị thế đã qua sàng lọc, ưu tiên biên an toàn và chờ 2-3 chỉ báo cùng xác nhận trước khi tăng tỷ trọng.",
        "bull_case": "Kịch bản chỉ cải thiện khi CPI hạ, thanh khoản dịu và PMI duy trì trên 52 qua nhiều kỳ; vẫn tránh mua đuổi.",
        "bear_case": "Nếu lạm phát, dầu, tỷ giá hoặc lãi suất tăng lại, ưu tiên tiền mặt và giảm các vị thế nhạy với chi phí vốn.",
        "confidence": "LOW",
        "method": "Thang điểm vĩ mô bất đối xứng: bằng chứng thuận lợi cần ngưỡng xác nhận cao hơn, còn rủi ro được ghi nhận sớm hơn.",
        "gemini_status": gemini_analysis.get("status", "unknown"),
        "disclaimer": "Quan điểm chung cho 1-3 tháng, chỉ để tham khảo. Không phải khuyến nghị mua/bán cho cá nhân hoặc mã cổ phiếu cụ thể.",
    }
    return strategy


def build_frontend_api(
    payload: dict[str, Any],
    history: dict[str, Any],
    memory: dict[str, Any],
    gemini_analysis: dict[str, Any],
    card_insights: dict[str, dict[str, Any]],
) -> None:
    DOCS_API_DIR.mkdir(exist_ok=True)
    indicators = []
    facts = []
    for card in payload["cards"]:
        if card["value"] is None:
            continue
        indicators.append(
            {
                "id": card["key"],
                "group": card["group"],
                "name": card["name_vi"],
                "value": card["value"],
                "unit": card["unit"],
                "change_label": card_change_label(card),
                "direction": card["direction"],
                "source": card["source_primary"],
                "source_url": card.get("source_url"),
                "source_quality": card.get("source_quality"),
                "source_note": card.get("source_note"),
                "schedule": card["frequency"],
                "health": "OK",
                "vip": card["vip"],
                "updated_at": card["as_of"],
            }
        )
        facts.append(
            {
                "id": card["key"],
                "value": card["value"],
                "unit": card["unit"],
                "definition": card.get("definition"),
                "as_of": card["as_of"],
                "source": card["source_primary"],
                "source_url": card.get("source_url"),
                "source_quality": card.get("source_quality"),
                "status": "ok",
            }
        )
    (DOCS_API_DIR / "indicators.json").write_text(json.dumps(indicators, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    facts_feed = {
        "schema_version": "vimo.facts.v1",
        "producer": "maikhanhthieu-droid/vimo-VN",
        "generated_at": payload["generated_at_utc"],
        "as_of": max(
            (
                str(item["as_of"])
                for item in facts
                if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", str(item.get("as_of") or ""))
            ),
            default=None,
        ),
        "facts": facts,
        "quality": {
            "facts_only": True,
            "ai_output_included": False,
            "missing_values_omitted": True,
        },
    }
    facts_feed["status"] = (
        "ok"
        if facts and facts_feed["as_of"]
        else "degraded"
        if facts
        else "missing"
    )
    (DOCS_API_DIR / "facts.json").write_text(json.dumps(facts_feed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    forecast_rows = []
    for key, insight in card_insights.items():
        status = insight.get("forecast_status")
        if not status or status == "NOT_FORECASTABLE":
            continue
        forecast_rows.append(
            {
                "id": key,
                "current": insight.get("current"),
                "forecast_1m": insight.get("forecast_1m"),
                "forecast_3m": insight.get("forecast_3m"),
                "forecast_status": status,
                "confidence": insight.get("confidence"),
                "method": insight.get("method"),
                "warning": insight.get("forecast_warning"),
                "sources": insight.get("forecast_sources", []),
                "gemini_assisted": insight.get("gemini_assisted", False),
                "gemini_context": insight.get("ai_context_unverified"),
                "gemini_sources": insight.get("ai_sources", []),
                "gemini_grounding_status": insight.get("gemini_grounding_status"),
                "disclaimer": insight.get("disclaimer"),
            }
        )
    numeric_forecasts = [
        row
        for row in forecast_rows
        if row.get("forecast_1m") is not None and row.get("forecast_3m") is not None
    ]
    forecasts_feed = {
        "schema_version": "vimo.forecasts.v1",
        "producer": "maikhanhthieu-droid/vimo-VN",
        "generated_at": payload["generated_at_utc"],
        "as_of": max(
            (
                str(row.get("current", {}).get("date"))
                for row in forecast_rows
                if re.fullmatch(
                    r"20\d{2}-\d{2}-\d{2}",
                    str(row.get("current", {}).get("date") or ""),
                )
            ),
            default=None,
        ),
        "status": "ok" if numeric_forecasts else "degraded" if forecast_rows else "missing",
        "horizons": ["1_month", "3_months"],
        "forecasts": forecast_rows,
        "provider_health": payload.get("forecast_provider_health", []),
        "quality": {
            "facts_endpoint_separate": True,
            "ai_output_included": any(
                bool(row.get("gemini_assisted")) for row in forecast_rows
            ),
            "ai_scenario_is_bounded_to_model_interval": True,
            "ai_scenario_weight": GEMINI_FORECAST_WEIGHT,
            "disputed_consensus_is_null": True,
            "single_source_is_explicitly_low_confidence": True,
            "local_history_scenario_is_explicitly_low_confidence": True,
            "model_estimate_is_not_source_consensus": True,
            "probability_bands_sum_to_100_percent": True,
            "probability_bands_are_scenario_weights_not_calibrated_odds": True,
        },
        "disclaimer": (
            "Đây là đầu ra mô hình/kịch bản, không phải số liệu chính thức "
            "hay khuyến nghị đầu tư."
        ),
    }
    (DOCS_API_DIR / "forecasts.json").write_text(
        json.dumps(forecasts_feed, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (DOCS_API_DIR / "history.json").write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (DOCS_API_DIR / "indicator_memory.json").write_text(json.dumps(memory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (DOCS_API_DIR / "gemini_analysis.json").write_text(json.dumps(gemini_analysis, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (DOCS_API_DIR / "card_insights.json").write_text(json.dumps(card_insights, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if payload.get("pine_signals") is not None:
        (DOCS_API_DIR / "pine_signals.json").write_text(
            json.dumps(payload["pine_signals"], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def render_html(payload: dict[str, Any]) -> str:
    cards = payload["cards"]
    available = payload["coverage"]["available_cards"]
    total = payload["coverage"]["total_cards"]
    generated = html.escape(payload["generated_at_bkk"])
    tabs = []
    sections = []
    history = payload.get("history", {}).get("series", {})
    insights = payload.get("card_insights", {})
    strategy = payload.get("macro_strategy", {})
    for group_key, group_name in GROUPS.items():
        active = " active" if not tabs else ""
        group_cards = [c for c in cards if c["group"] == group_key]
        tabs.append(f'<button class="tab{active}" data-tab="{group_key}">{html.escape(group_name)} <span>{len(group_cards)}</span></button>')
        card_html = []
        visible_cards = [c for c in group_cards if c["value"] is not None]
        if not visible_cards:
            card_html.append('<div class="empty">Chưa có dữ liệu tự động chắc chắn cho nhóm này. Nguồn vẫn được kiểm tra mỗi sáng.</div>')
        for card in visible_cards:
            value_text = "Chờ nguồn" if card["value"] is None else html.escape(str(card["value"]))
            unit_text = html.escape(str(card.get("unit") or ""))
            value_class = " value-text" if isinstance(card["value"], str) else ""
            data_date = html.escape(str(card.get("as_of") or "không rõ"))
            source_note = html.escape(str(card.get("source_note") or ""))
            source_note_html = f'\n          <p class="source-note">{source_note}</p>' if source_note else ""
            status = "ok"
            vip = '<b class="vip">VIP</b>' if card.get("vip") else ""
            health = "OK" if card["value"] is not None else "CHECK"
            icon = "↗" if card["direction"] == "up" else "↘" if card["direction"] == "down" else "–"
            has_chart = len(numeric_history_points(history.get(card["key"], []))) >= 2
            chart_attr = f' data-key="{html.escape(card["key"])}" tabindex="0" role="button" aria-label="Xem số cũ, dự báo và lý do của {html.escape(card["name_vi"])}"'
            chart_class = " inspectable" + (" has-chart" if has_chart else "")
            chart_hint = '<span class="chart-hint">Bấm xem số cũ, dự báo &amp; lý do</span>'
            card_html.append(
                f"""
        <article class="card {status}{chart_class}"{chart_attr}>
          <div class="card-top">
            <span class="group-label">{html.escape(card["group_name"])}</span>
            <span class="health">{health}</span>
          </div>
          <h3>{html.escape(card["name_vi"])} {vip}</h3>
          <p class="value{value_class}">{value_text}<span class="value-unit">{unit_text}</span></p>
          <p class="change"><span>{icon}</span>{html.escape(card_change_label(card))}</p>
          {chart_hint}
          <p class="data-date">Ngày dữ liệu: <strong>{data_date}</strong></p>
          <p class="source">Nguồn: <a href="{html.escape(card["source_url"])}">{html.escape(card["source_primary"])}</a></p>{source_note_html}
        </article>"""
            )
        sections.append(f'<section id="{group_key}" class="panel{active}">' + "\n".join(card_html) + "</section>")

    tabs.append('<button class="tab" data-tab="strategy">Ghi chú 1–3 tháng</button>')
    positive_items = "".join(f"<li>{html.escape(str(item))}</li>" for item in strategy.get("positive_drivers", []))
    risk_items = "".join(f"<li>{html.escape(str(item))}</li>" for item in strategy.get("risk_drivers", []))
    neutral_items = "".join(f"<li>{html.escape(str(item))}</li>" for item in strategy.get("neutral_drivers", []))
    if not positive_items:
        positive_items = "<li>Chưa có đủ tín hiệu thuận lợi rõ ràng.</li>"
    if not risk_items:
        risk_items = "<li>Chưa có tín hiệu rủi ro vượt ngưỡng của mô hình.</li>"
    if not neutral_items:
        neutral_items = "<li>Không có chỉ báo nào nằm trong vùng trung tính.</li>"
    gemini_status = html.escape(str(strategy.get("gemini_status") or "unknown"))
    strategy_html = f"""
      <section id="strategy" class="panel strategy-panel">
        <div class="strategy-head">
          <p class="group-label">Quan điểm tham khảo · 1–3 tháng</p>
          <h2>{html.escape(str(strategy.get('stance') or 'CHỜ DỮ LIỆU'))}</h2>
          <p>{html.escape(str(strategy.get('reason_short') or 'Chưa đủ dữ liệu để hình thành quan điểm.'))}</p>
          <div class="strategy-meta"><span>Điểm vĩ mô: {html.escape(str(strategy.get('score', 0)))}</span><span>Độ tin cậy: {html.escape(str(strategy.get('confidence', 'LOW')))}</span><span>Gemini: {gemini_status}</span></div>
        </div>
        <div class="driver-grid">
          <div><h3>Tín hiệu hỗ trợ</h3><ul>{positive_items}</ul></div>
          <div><h3>Chưa đủ xác nhận</h3><ul>{neutral_items}</ul></div>
          <div><h3>Rủi ro cần theo dõi</h3><ul>{risk_items}</ul></div>
        </div>
        <div class="scenario-grid">
          <div><span>Cơ sở</span><p>{html.escape(str(strategy.get('base_case') or ''))}</p></div>
          <div><span>Thuận lợi</span><p>{html.escape(str(strategy.get('bull_case') or ''))}</p></div>
          <div><span>Bất lợi</span><p>{html.escape(str(strategy.get('bear_case') or ''))}</p></div>
        </div>
        <p class="strategy-method">{html.escape(str(strategy.get('method') or ''))}</p>
        <p class="disclaimer">{html.escape(str(strategy.get('disclaimer') or ''))}</p>
      </section>"""
    sections.append(strategy_html)

    pine_tab_btn, pine_section_html, pine_js = render_pine_tab_html(payload.get("pine_signals"))
    tabs.append(pine_tab_btn)
    sections.append(pine_section_html)

    source_rows = []
    for key, source in payload["source_health"].items():
        badge = "OK" if source["available"] else "CHECK"
        cls = "source-ok" if source["available"] else "source-warn"
        source_rows.append(
            f'<tr><td>{html.escape(source["name"])}</td><td>{html.escape(source["role"])}</td><td>{html.escape(source["release_lag"])}</td><td class="{cls}">{badge}</td></tr>'
        )
    source_table = "<table><thead><tr><th>Nguồn</th><th>Vai trò</th><th>Lịch</th><th>Health</th></tr></thead><tbody>" + "".join(source_rows) + "</tbody></table>"

    detail_data = {
        card["key"]: {
            "name": card["name_vi"],
            "unit": card["unit"],
            "points": numeric_history_points(history.get(card["key"], [])),
            "insight": insights.get(card["key"], {}),
        }
        for card in cards
    }
    detail_data_json = json.dumps(detail_data, ensure_ascii=False).replace("</", "<\\/")

    return f"""<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>vimo-VN Macro Monitor</title>
  <style>
    :root {{ color-scheme: dark; --ink:#f8fafc; --muted:#94a3b8; --line:rgba(255,255,255,.09); --ok:#34d399; --warn:#f59e0b; --bg:#090b10; --panel:#0f1119; }}
    * {{ box-sizing: border-box; }}
    body {{ margin:0; font-family: Arial, sans-serif; background:var(--bg); color:var(--ink); }}
    body.modal-open {{ overflow:hidden; }}
    header {{ padding:30px 20px 10px; }}
    .wrap {{ max-width:1060px; margin:0 auto; }}
    .eyebrow {{ display:inline-flex; gap:8px; align-items:center; margin-bottom:10px; }}
    .pill {{ font-size:11px; font-weight:700; color:#c7d2fe; background:rgba(99,102,241,.16); border:1px solid rgba(129,140,248,.28); border-radius:999px; padding:5px 9px; }}
    h1 {{ margin:0 0 8px; font-size:28px; letter-spacing:0; }}
    .meta {{ color:var(--muted); margin:0; }}
    .summary {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-top:18px; }}
    .metric {{ background:rgba(255,255,255,.035); border:1px solid var(--line); border-radius:8px; padding:14px; }}
    .metric strong {{ display:block; font-size:24px; color:#fff; }}
    nav {{ display:flex; gap:8px; flex-wrap:wrap; padding:16px 20px; }}
    .tab {{ border:1px solid var(--line); background:rgba(255,255,255,.03); color:var(--muted); border-radius:8px; padding:9px 12px; cursor:pointer; }}
    .tab.active {{ border-color:rgba(129,140,248,.65); color:#fff; background:rgba(99,102,241,.16); }}
    .tab span {{ color:var(--muted); }}
    main {{ padding:20px; }}
    .panel {{ display:none; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:14px; }}
    .panel.active {{ display:grid; }}
    .card {{ text-align:left; background:rgba(255,255,255,.035); border:1px solid var(--line); border-radius:8px; padding:18px; min-height:178px; transition:background .2s,border-color .2s; }}
    .card:hover {{ background:rgba(255,255,255,.06); border-color:rgba(255,255,255,.16); }}
    .card.inspectable {{ cursor:pointer; }}
    .card.inspectable:focus-visible {{ outline:2px solid #818cf8; outline-offset:3px; }}
    .card-top {{ display:flex; justify-content:space-between; gap:12px; align-items:flex-start; }}
    .group-label {{ font-size:11px; text-transform:uppercase; color:#94a3b8; font-weight:700; }}
    .health {{ color:#34d399; background:rgba(52,211,153,.1); border-radius:999px; padding:2px 7px; font-size:10px; font-weight:700; }}
    h3 {{ margin:14px 0 6px; font-size:15px; color:#cbd5e1; font-weight:600; }}
    .vip {{ display:inline-block; margin-left:6px; color:#fde68a; background:rgba(245,158,11,.12); border:1px solid rgba(245,158,11,.35); border-radius:4px; padding:1px 5px; font-size:10px; vertical-align:middle; }}
    .value {{ font-size:25px; font-weight:700; margin:0 0 8px; color:#fff; }}
    .value-text {{ font-size:18px; line-height:1.35; overflow-wrap:anywhere; }}
    .value-unit {{ display:block; margin-top:4px; color:#94a3b8; font-size:12px; font-weight:500; line-height:1.35; overflow-wrap:anywhere; }}
    .change {{ display:flex; gap:6px; align-items:flex-start; color:#94a3b8; font-size:12px; line-height:1.35; }}
    .chart-hint {{ display:inline-block; margin-top:10px; color:#a5b4fc; font-size:12px; }}
    .data-date {{ color:#94a3b8; font-size:12px; margin:12px 0 0; }}
    .data-date strong {{ color:#cbd5e1; }}
    .source {{ color:#64748b; font-size:12px; margin:6px 0 0; }}
    .source-note {{ color:#64748b; font-size:11px; margin:6px 0 0; }}
    p {{ line-height:1.45; }}
    a {{ color:#93c5fd; text-decoration:none; font-size:13px; }}
    .empty {{ grid-column:1/-1; color:#94a3b8; border:1px dashed var(--line); border-radius:8px; padding:18px; background:rgba(255,255,255,.025); }}
    .sources {{ margin-top:22px; background:rgba(255,255,255,.035); border:1px solid var(--line); border-radius:8px; overflow:hidden; }}
    .sources h2 {{ margin:0; padding:14px 16px; font-size:18px; border-bottom:1px solid var(--line); }}
    table {{ width:100%; border-collapse:collapse; font-size:14px; }}
    th,td {{ text-align:left; padding:10px 12px; border-bottom:1px solid var(--line); vertical-align:top; }}
    th {{ color:var(--muted); font-weight:600; background:rgba(255,255,255,.03); }}
    .source-ok {{ color:var(--ok); font-weight:700; }}
    .source-warn {{ color:var(--warn); font-weight:700; }}
    .strategy-panel.active {{ display:block; }}
    .strategy-head {{ border-top:1px solid var(--line); border-bottom:1px solid var(--line); padding:24px 0; }}
    .strategy-head h2 {{ margin:8px 0; font-size:28px; color:#fff; }}
    .strategy-head > p:not(.group-label) {{ max-width:760px; color:#cbd5e1; }}
    .strategy-meta {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:14px; }}
    .strategy-meta span {{ border:1px solid var(--line); border-radius:6px; padding:7px 9px; color:#a5b4fc; font-size:12px; }}
    .driver-grid {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:28px; padding:24px 0; border-bottom:1px solid var(--line); }}
    .driver-grid h3 {{ margin:0 0 10px; color:#e2e8f0; }}
    .driver-grid ul {{ margin:0; padding-left:20px; color:#cbd5e1; }}
    .driver-grid li {{ margin:8px 0; line-height:1.45; }}
    .scenario-grid {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:1px; margin:24px 0; background:var(--line); border:1px solid var(--line); }}
    .scenario-grid > div {{ background:var(--bg); padding:16px; }}
    .scenario-grid span {{ color:#a5b4fc; font-size:11px; font-weight:700; text-transform:uppercase; }}
    .scenario-grid p {{ color:#cbd5e1; margin-bottom:0; }}
    .strategy-method {{ color:#94a3b8; font-size:12px; }}
    .disclaimer {{ color:#fbbf24; border-left:3px solid #f59e0b; padding:10px 12px; background:rgba(245,158,11,.06); font-size:12px; }}
    .modal {{ position:fixed; inset:0; display:none; align-items:center; justify-content:center; background:rgba(0,0,0,.72); padding:18px; z-index:50; }}
    .modal.open {{ display:flex; }}
    .modal-box {{ width:min(860px,100%); max-height:calc(100vh - 36px); overflow:auto; background:#0f1119; border:1px solid var(--line); border-radius:8px; padding:18px; box-shadow:0 22px 80px rgba(0,0,0,.45); }}
    .modal-head {{ display:flex; justify-content:space-between; gap:12px; align-items:flex-start; margin-bottom:12px; }}
    .modal-title {{ margin:0; font-size:18px; }}
    .modal-close {{ background:rgba(255,255,255,.06); color:#fff; border:1px solid var(--line); border-radius:6px; padding:7px 10px; cursor:pointer; }}
    .detail-grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); border:1px solid var(--line); background:var(--line); gap:1px; }}
    .detail-stat {{ background:#0f1119; padding:13px; min-width:0; }}
    .detail-stat span {{ display:block; color:#64748b; font-size:11px; margin-bottom:6px; }}
    .detail-stat strong {{ display:block; color:#fff; font-size:17px; overflow-wrap:anywhere; }}
    .detail-stat small {{ display:block; color:#94a3b8; margin-top:5px; overflow-wrap:anywhere; }}
    .detail-stat.modeled {{ background:rgba(245,158,11,.055); }}
    .detail-stat.modeled strong {{ color:#fde68a; }}
    .reason-block {{ margin:16px 0; padding:14px 0; border-top:1px solid var(--line); border-bottom:1px solid var(--line); }}
    .reason-block h3 {{ margin:0 0 7px; color:#e2e8f0; }}
    .reason-block p {{ margin:0; color:#cbd5e1; }}
    .forecast-badge {{ display:inline-flex; margin:12px 0 0; color:#fde68a; background:rgba(245,158,11,.1); border:1px solid rgba(245,158,11,.35); border-radius:999px; padding:5px 9px; font-size:11px; font-weight:700; }}
    .forecast-badge[hidden],.forecast-note[hidden] {{ display:none; }}
    .forecast-note {{ color:#fbbf24; border-left:3px solid #f59e0b; padding:8px 10px; background:rgba(245,158,11,.055); font-size:12px; }}
    .forecast-disclaimer {{ color:#94a3b8; font-size:12px; }}
    .probability-wrap {{ margin:14px 0 0; }}
    .probability-wrap[hidden],.probability-panel[hidden] {{ display:none; }}
    .probability-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }}
    .probability-panel {{ border:1px solid var(--line); border-radius:8px; padding:12px; background:rgba(255,255,255,.025); }}
    .probability-panel h3 {{ margin:0 0 10px; color:#cbd5e1; font-size:13px; }}
    .probability-list {{ display:grid; gap:8px; }}
    .probability-row {{ display:grid; grid-template-columns:minmax(112px,auto) minmax(90px,1fr) 48px; gap:9px; align-items:center; font-size:12px; }}
    .probability-range {{ color:#cbd5e1; overflow-wrap:anywhere; }}
    .probability-track {{ height:8px; overflow:hidden; border-radius:999px; background:rgba(148,163,184,.18); }}
    .probability-fill {{ height:100%; border-radius:inherit; background:#60a5fa; }}
    .probability-percent {{ color:#dbeafe; text-align:right; font-variant-numeric:tabular-nums; font-weight:700; }}
    .probability-row.top .probability-range,.probability-row.top .probability-percent {{ color:#fff; font-weight:700; }}
    .probability-row.top .probability-fill {{ background:#3b82f6; }}
    .probability-top-label {{ display:inline-block; margin-left:6px; color:#93c5fd; font-size:10px; font-weight:800; text-transform:uppercase; }}
    .probability-note {{ margin:10px 0 0; color:#64748b; font-size:11px; }}
    .gemini-context {{ margin:12px 0; padding:11px 12px; border-left:3px solid #60a5fa; background:rgba(59,130,246,.06); }}
    .gemini-context[hidden] {{ display:none; }}
    .gemini-context strong {{ color:#bfdbfe; font-size:12px; }}
    .gemini-context p {{ margin:5px 0 7px; color:#cbd5e1; }}
    .gemini-links {{ display:flex; flex-wrap:wrap; gap:8px; }}
    .gemini-links a {{ color:#93c5fd; font-size:11px; }}
    .chart-wrap[hidden] {{ display:none; }}
    .chart-svg {{ width:100%; height:300px; display:block; background:rgba(255,255,255,.025); border:1px solid var(--line); border-radius:8px; }}
    .chart-meta {{ color:#94a3b8; font-size:12px; margin-top:10px; }}
    @media (max-width:720px) {{ .summary {{ grid-template-columns:1fr; }} h1 {{ font-size:23px; }} .detail-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .driver-grid,.scenario-grid,.probability-grid {{ grid-template-columns:1fr; }} }}
    @media (max-width:480px) {{ .modal {{ padding:0; }} .modal-box {{ min-height:100dvh; max-height:100dvh; border-radius:0; }} .detail-grid {{ grid-template-columns:1fr; }} .probability-row {{ grid-template-columns:1fr auto; gap:6px 10px; }} .probability-track {{ grid-column:1 / -1; grid-row:2; }} }}
    {PINE_CSS}
  </style>
</head>
<body>
  <header>
    <div class="wrap">
      <div class="eyebrow"><span class="pill">Báo cáo vĩ mô Việt Nam</span><span class="meta">Cập nhật: {generated}</span></div>
      <h1>Tình hình Kinh tế · Tiền tệ · Tài chính</h1>
      <p class="meta">Tự động quét mỗi sáng qua GitHub Actions. Khi nguồn mới chưa đọc được, card dùng số gần nhất đã xác minh và ghi rõ ngày dữ liệu.</p>
      <div class="summary">
        <div class="metric"><strong>{available}/{total}</strong><span>card có dữ liệu có nguồn</span></div>
        <div class="metric"><strong>{payload["coverage"]["source_count"]}</strong><span>nguồn theo dõi</span></div>
        <div class="metric"><strong>{html.escape(payload["status"])}</strong><span>trạng thái pipeline</span></div>
      </div>
    </div>
  </header>
  <nav class="wrap">{"".join(tabs)}</nav>
  <main class="wrap">{"".join(sections)}<section class="sources"><h2>Nguồn độc lập đang theo dõi</h2>{source_table}</section></main>
  <div class="modal" id="chartModal" aria-hidden="true">
    <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="chartTitle" aria-describedby="detailMethod detailForecastWarning detailDisclaimer">
      <div class="modal-head">
        <div>
          <p class="group-label">Số cũ · dự báo tham khảo · lý do</p>
          <h2 class="modal-title" id="chartTitle" tabindex="-1">Chi tiết chỉ số</h2>
        </div>
        <button class="modal-close" id="chartClose" type="button" title="Đóng" aria-label="Đóng">×</button>
      </div>
      <div class="detail-grid">
        <div class="detail-stat"><span>Hiện tại</span><strong id="detailCurrent">—</strong><small id="detailCurrentDate"></small></div>
        <div class="detail-stat"><span>Kỳ trước</span><strong id="detailPrevious">—</strong><small id="detailPreviousDate"></small></div>
        <div class="detail-stat"><span>Dự báo +1 tháng</span><strong id="detailForecast1">—</strong><small id="detailForecast1Range"></small></div>
        <div class="detail-stat"><span>Dự báo +3 tháng</span><strong id="detailForecast3">—</strong><small id="detailForecast3Range"></small></div>
      </div>
      <p class="forecast-badge" id="detailForecastBadge" hidden>KỊCH BẢN MÔ HÌNH · ĐỘ TIN CẬY THẤP</p>
      <div class="probability-wrap" id="detailProbabilityWrap" aria-live="polite" hidden>
        <div class="probability-grid">
          <section class="probability-panel" id="detailProbability1Panel" aria-labelledby="detailProbability1Title">
            <h3 id="detailProbability1Title">Các vùng dự báo +1 tháng</h3>
            <div class="probability-list" id="detailProbability1" role="list"></div>
          </section>
          <section class="probability-panel" id="detailProbability3Panel" aria-labelledby="detailProbability3Title">
            <h3 id="detailProbability3Title">Các vùng dự báo +3 tháng</h3>
            <div class="probability-list" id="detailProbability3" role="list"></div>
          </section>
        </div>
        <p class="probability-note">Tỷ lệ là trọng số kịch bản từ khoảng bất định và độ tin cậy của mô hình, chưa phải xác suất đã được kiểm định.</p>
      </div>
      <div class="reason-block"><h3>Lý do ngắn</h3><p id="detailReason"></p></div>
      <div class="gemini-context" id="detailGeminiContext" hidden>
        <strong id="detailGeminiLabel">Bối cảnh Gemini · có URL tham chiếu</strong>
        <p id="detailGeminiText"></p>
        <div class="gemini-links" id="detailGeminiLinks"></div>
      </div>
      <p class="chart-meta" id="detailMethod"></p>
      <p class="chart-meta" id="detailForecastSources"></p>
      <p class="forecast-note" id="detailForecastWarning" hidden></p>
      <p class="forecast-disclaimer" id="detailDisclaimer"></p>
      <div class="chart-wrap" id="chartWrap">
        <svg class="chart-svg" id="chartSvg" viewBox="0 0 720 300" role="img"></svg>
        <p class="chart-meta" id="chartMeta"></p>
      </div>
    </div>
  </div>
  <script>
    const detailData = {detail_data_json};
    const tabs = document.querySelectorAll('.tab');
    const panels = document.querySelectorAll('.panel');
    tabs.forEach(tab => tab.addEventListener('click', () => {{
      tabs.forEach(t => t.classList.remove('active'));
      panels.forEach(p => p.classList.remove('active'));
      tab.classList.add('active');
      document.getElementById(tab.dataset.tab).classList.add('active');
    }}));
    const modal = document.getElementById('chartModal');
    const closeBtn = document.getElementById('chartClose');
    const title = document.getElementById('chartTitle');
    const svg = document.getElementById('chartSvg');
    const meta = document.getElementById('chartMeta');
    const chartWrap = document.getElementById('chartWrap');
    const currentEl = document.getElementById('detailCurrent');
    const currentDateEl = document.getElementById('detailCurrentDate');
    const previousEl = document.getElementById('detailPrevious');
    const previousDateEl = document.getElementById('detailPreviousDate');
    const forecast1El = document.getElementById('detailForecast1');
    const forecast1RangeEl = document.getElementById('detailForecast1Range');
    const forecast3El = document.getElementById('detailForecast3');
    const forecast3RangeEl = document.getElementById('detailForecast3Range');
    const forecastBadgeEl = document.getElementById('detailForecastBadge');
    const probabilityWrapEl = document.getElementById('detailProbabilityWrap');
    const probability1PanelEl = document.getElementById('detailProbability1Panel');
    const probability3PanelEl = document.getElementById('detailProbability3Panel');
    const probability1El = document.getElementById('detailProbability1');
    const probability3El = document.getElementById('detailProbability3');
    const reasonEl = document.getElementById('detailReason');
    const geminiContextEl = document.getElementById('detailGeminiContext');
    const geminiLabelEl = document.getElementById('detailGeminiLabel');
    const geminiTextEl = document.getElementById('detailGeminiText');
    const geminiLinksEl = document.getElementById('detailGeminiLinks');
    const methodEl = document.getElementById('detailMethod');
    const forecastSourcesEl = document.getElementById('detailForecastSources');
    const forecastWarningEl = document.getElementById('detailForecastWarning');
    const disclaimerEl = document.getElementById('detailDisclaimer');
    let lastFocused = null;

    function formatValue(value, unit) {{
      if (value === null || value === undefined || value === '') return 'Chưa có';
      const shown = typeof value === 'number'
        ? new Intl.NumberFormat('vi-VN', {{ maximumFractionDigits: 3 }}).format(value)
        : String(value);
      return `${{shown}}${{unit ? ` ${{unit}}` : ''}}`;
    }}

    function forecastRange(forecast, unit, status) {{
      if (!forecast && status === 'DISAGREEMENT') return 'Các nguồn đang bất đồng';
      if (!forecast && status === 'NOT_FORECASTABLE') return 'Không áp dụng mô hình số';
      if (!forecast) return 'Chưa đủ lịch sử phù hợp';
      return `${{formatValue(forecast.low, unit)}} – ${{formatValue(forecast.high, unit)}} · đến ${{forecast.as_of}}`;
    }}

    function forecastStatusLabel(status) {{
      return ({{
        MODEL_ESTIMATE: 'ƯỚC TÍNH MÔ HÌNH',
        MODEL_ESTIMATE_GEMINI: 'VIMO + GEMINI GIỚI HẠN',
        SINGLE_SOURCE: 'MỘT NGUỒN',
        CONSENSUS: 'ĐỒNG THUẬN NGUỒN',
        DISAGREEMENT: 'NGUỒN BẤT ĐỒNG',
        INSUFFICIENT_SOURCES: 'CHƯA ĐỦ NGUỒN',
        NOT_FORECASTABLE: 'KHÔNG NGOẠI SUY',
      }})[status] || status || 'CHƯA ĐỦ NGUỒN';
    }}

    function confidenceLabel(confidence) {{
      return ({{
        HIGH: 'CAO',
        MEDIUM: 'TRUNG BÌNH',
        LOW: 'THẤP',
        WAITING_FOR_DATA: 'CHỜ DỮ LIỆU',
      }})[confidence] || confidence || 'CHỜ DỮ LIỆU';
    }}

    function formatNumber(value) {{
      return new Intl.NumberFormat('vi-VN', {{ maximumFractionDigits: 3 }}).format(value);
    }}

    function renderProbabilityBands(container, forecast, unit, horizonLabel) {{
      container.replaceChildren();
      const bands = Array.isArray(forecast && forecast.probability_bands)
        ? [...forecast.probability_bands]
            .sort((left, right) =>
              Number(left.rank || 999) - Number(right.rank || 999) ||
              Number(right.probability || 0) - Number(left.probability || 0)
            )
            .slice(0, 3)
        : [];
      bands
        .sort((left, right) => Number(left.low) - Number(right.low))
        .forEach(band => {{
          const probability = Math.max(0, Math.min(100, Number(band.probability) || 0));
          const range = `${{formatNumber(band.low)}}–${{formatNumber(band.high)}}${{unit ? ` ${{unit}}` : ''}}`;
          const row = document.createElement('div');
          row.className = `probability-row${{Number(band.rank) === 1 ? ' top' : ''}}`;
          row.setAttribute('role', 'listitem');
          const rangeEl = document.createElement('span');
          rangeEl.className = 'probability-range';
          rangeEl.textContent = range;
          if (Number(band.rank) === 1) {{
            const topLabel = document.createElement('small');
            topLabel.className = 'probability-top-label';
            topLabel.textContent = 'Cao nhất';
            rangeEl.appendChild(topLabel);
          }}
          const track = document.createElement('span');
          track.className = 'probability-track';
          track.setAttribute('role', 'meter');
          track.setAttribute('aria-label', `${{horizonLabel}}, hạng ${{Number(band.rank) || 'chưa xếp'}}, ${{range}}`);
          track.setAttribute('aria-valuemin', '0');
          track.setAttribute('aria-valuemax', '100');
          track.setAttribute('aria-valuenow', `${{probability}}`);
          track.setAttribute('aria-valuetext', `${{formatNumber(probability)}} phần trăm`);
          const fill = document.createElement('span');
          fill.className = 'probability-fill';
          fill.style.width = `${{probability}}%`;
          track.appendChild(fill);
          const percent = document.createElement('strong');
          percent.className = 'probability-percent';
          percent.textContent = `${{formatNumber(probability)}}%`;
          row.append(rangeEl, track, percent);
          container.appendChild(row);
        }});
      return bands.length > 0;
    }}

    function drawChart(item) {{
      const pts = item.points.slice(-{HISTORY_LIMIT});
      const values = pts.map(p => Number(p.value));
      const min = Math.min(...values);
      const max = Math.max(...values);
      const pad = max === min ? Math.max(1, Math.abs(max) * 0.02) : (max - min) * 0.08;
      const lo = min - pad, hi = max + pad;
      const x = i => 42 + i * (636 / Math.max(1, pts.length - 1));
      const y = v => 252 - ((v - lo) / Math.max(0.000001, hi - lo)) * 204;
      const line = pts.map((p, i) => `${{x(i).toFixed(1)}},${{y(Number(p.value)).toFixed(1)}}`).join(' ');
      const first = pts[0], last = pts[pts.length - 1];
      svg.innerHTML = `
        <line x1="42" y1="252" x2="678" y2="252" stroke="rgba(255,255,255,.16)" />
        <line x1="42" y1="48" x2="42" y2="252" stroke="rgba(255,255,255,.16)" />
        <text x="44" y="38" fill="#94a3b8" font-size="12">${{hi.toFixed(2)}}</text>
        <text x="44" y="276" fill="#94a3b8" font-size="12">${{lo.toFixed(2)}}</text>
        <polyline points="${{line}}" fill="none" stroke="#818cf8" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" />
        <circle cx="${{x(pts.length - 1).toFixed(1)}}" cy="${{y(Number(last.value)).toFixed(1)}}" r="4" fill="#34d399" />
      `;
      svg.setAttribute('aria-label', `Biểu đồ ${{item.name}} gồm ${{pts.length}} điểm, từ ${{first.date.slice(0,10)}} đến ${{last.date.slice(0,10)}}`);
      meta.textContent = `${{pts.length}} điểm · mới nhất: ${{last.value}} ${{item.unit || ''}} · từ ${{first.date.slice(0,10)}} đến ${{last.date.slice(0,10)}}`;
    }}

    function openDetail(key, trigger) {{
      const item = detailData[key];
      if (!item) return;
      const insight = item.insight || {{}};
      const current = insight.current || {{}};
      const previous = insight.previous;
      const forecastStatus = insight.forecast_status || 'INSUFFICIENT_SOURCES';
      const isModelEstimate = ['MODEL_ESTIMATE', 'MODEL_ESTIMATE_GEMINI'].includes(forecastStatus);
      title.textContent = item.name;
      currentEl.textContent = formatValue(current.value, current.unit || item.unit);
      currentDateEl.textContent = current.date ? `Ngày dữ liệu: ${{current.date}}` : '';
      previousEl.textContent = previous ? formatValue(previous.value, previous.unit || item.unit) : 'Chưa có kỳ so sánh';
      previousDateEl.textContent = previous && previous.date ? `Ngày dữ liệu: ${{previous.date.slice(0, 10)}}` : 'Không tạo số thay thế';
      forecast1El.textContent = insight.forecast_1m ? formatValue(insight.forecast_1m.value, item.unit) : 'Chưa đủ dữ liệu';
      forecast1RangeEl.textContent = forecastRange(insight.forecast_1m, item.unit, forecastStatus);
      forecast3El.textContent = insight.forecast_3m ? formatValue(insight.forecast_3m.value, item.unit) : 'Chưa đủ dữ liệu';
      forecast3RangeEl.textContent = forecastRange(insight.forecast_3m, item.unit, forecastStatus);
      forecast1El.closest('.detail-stat').classList.toggle('modeled', isModelEstimate);
      forecast3El.closest('.detail-stat').classList.toggle('modeled', isModelEstimate);
      const hasForecast = Boolean(insight.forecast_1m || insight.forecast_3m);
      forecastBadgeEl.textContent = `${{forecastStatusLabel(forecastStatus)}} · ĐỘ TIN CẬY ${{confidenceLabel(insight.confidence)}}`;
      forecastBadgeEl.hidden = !hasForecast;
      const hasProbability1 = renderProbabilityBands(probability1El, insight.forecast_1m, item.unit, 'Dự báo một tháng');
      const hasProbability3 = renderProbabilityBands(probability3El, insight.forecast_3m, item.unit, 'Dự báo ba tháng');
      probability1PanelEl.hidden = !hasProbability1;
      probability3PanelEl.hidden = !hasProbability3;
      probabilityWrapEl.hidden = !hasProbability1 && !hasProbability3;
      reasonEl.textContent = insight.reason_short || 'Chưa có phân tích nguyên nhân.';
      const aiSources = Array.isArray(insight.ai_sources) ? insight.ai_sources : [];
      geminiTextEl.textContent = insight.ai_context_unverified || '';
      geminiLabelEl.textContent = insight.gemini_assisted
        ? 'Gemini hỗ trợ kịch bản · URL tham chiếu · trọng số bị giới hạn'
        : 'Bối cảnh Gemini · có URL tham chiếu';
      geminiLinksEl.replaceChildren();
      aiSources.slice(0, 3).forEach((url, index) => {{
        try {{
          const parsed = new URL(url);
          if (!['http:', 'https:'].includes(parsed.protocol)) return;
          const link = document.createElement('a');
          link.href = parsed.href;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = `Nguồn ${{index + 1}}`;
          geminiLinksEl.appendChild(link);
        }} catch (_error) {{}}
      }});
      geminiContextEl.hidden = !insight.ai_context_unverified || geminiLinksEl.childElementCount === 0;
      methodEl.textContent = `${{insight.method || ''}} Trạng thái: ${{forecastStatusLabel(forecastStatus)}} · Độ tin cậy: ${{confidenceLabel(insight.confidence)}}.`;
      const forecastSources = Array.isArray(insight.forecast_sources) ? insight.forecast_sources : [];
      forecastSourcesEl.textContent = forecastSources.length
        ? `${{isModelEstimate ? 'Cơ sở mô hình' : 'Nguồn dự báo'}}: ${{forecastSources.map(source => `${{source.provider}}${{source.input_provider ? ` · đầu vào ${{source.input_provider}}` : ''}} (${{source.as_of || 'chưa rõ ngày'}})`).join(' · ')}}`
        : 'Nguồn dự báo: chưa đủ nguồn hợp lệ.';
      forecastWarningEl.textContent = insight.forecast_warning || '';
      forecastWarningEl.hidden = !insight.forecast_warning;
      disclaimerEl.textContent = insight.disclaimer || 'Dự báo chỉ mang tính tham khảo.';
      if (item.points && item.points.length >= 2) {{
        chartWrap.hidden = false;
        drawChart(item);
      }} else {{
        chartWrap.hidden = true;
        svg.innerHTML = '';
        meta.textContent = '';
      }}
      lastFocused = trigger || document.activeElement;
      document.body.classList.add('modal-open');
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      title.focus();
    }}
    document.querySelectorAll('.card.inspectable').forEach(card => {{
      card.addEventListener('click', event => {{
        if (!event.target.closest('a')) openDetail(card.dataset.key, card);
      }});
      card.addEventListener('keydown', event => {{
        if (event.key === 'Enter' || event.key === ' ') {{
          event.preventDefault();
          openDetail(card.dataset.key, card);
        }}
      }});
    }});
    closeBtn.addEventListener('click', () => {{
      document.body.classList.remove('modal-open');
      modal.classList.remove('open');
      modal.setAttribute('aria-hidden', 'true');
      if (lastFocused) lastFocused.focus();
    }});
    modal.addEventListener('click', event => {{ if (event.target === modal) closeBtn.click(); }});
    document.addEventListener('keydown', event => {{
      if (event.key === 'Escape' && modal.classList.contains('open')) closeBtn.click();
      if (event.key === 'Tab' && modal.classList.contains('open')) {{
        const focusable = [...modal.querySelectorAll('button, a[href], [tabindex]:not([tabindex="-1"])')]
          .filter(element => !element.hidden);
        if (!focusable.length) return;
        const first = focusable[0], last = focusable[focusable.length - 1];
        if (!focusable.includes(document.activeElement)) {{
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }}
        else if (event.shiftKey && document.activeElement === first) {{ event.preventDefault(); last.focus(); }}
        else if (!event.shiftKey && document.activeElement === last) {{ event.preventDefault(); first.focus(); }}
      }}
    }});
    {pine_js}
  </script>
</body>
</html>
"""


def main() -> None:
    now = datetime.now(timezone.utc)
    OUTPUT_DIR.mkdir(exist_ok=True)
    DOCS_DIR.mkdir(exist_ok=True)
    cards = build_cards(now)
    sources = source_health()
    history = update_history(cards, now)
    memory = update_indicator_memory(cards, now)
    external_forecast_data = collect_external_forecast_data(
        now,
        fred_api_key=os.environ.get("FRED_API_KEY", "").strip(),
        eia_api_key=os.environ.get("EIA_API_KEY", "").strip(),
        cached_data=load_forecast_source_cache(),
    )
    baseline_insights = build_card_insights(
        cards,
        history,
        {"analysis_data": {"indicators": [], "forecast_scenarios": []}},
        external_forecast_data,
    )
    gemini_analysis = analyze_indicator_changes(
        memory,
        cards,
        now,
        baseline_insights,
    )
    card_insights = build_card_insights(
        cards,
        history,
        gemini_analysis,
        external_forecast_data,
    )
    macro_strategy = build_macro_strategy(cards, gemini_analysis)
    pine_signals = evaluate_pine_suite(now=now, vimo_cards=cards, vimo_history=history)
    memory_summary = change_memory_summary(memory)
    available = sum(1 for card in cards if card["value"] is not None)
    payload = {
        "project": "vimo-VN",
        "status": "ok",
        "generated_at_utc": now.isoformat(),
        "generated_at_bkk": now.astimezone(ZoneInfo("Asia/Bangkok")).isoformat(),
        "coverage": {
            "available_cards": available,
            "total_cards": len(cards),
            "source_count": len({card["source_primary"] for card in cards}),
            "vip_cards": sum(1 for card in cards if card.get("vip")),
            "vip_available": sum(1 for card in cards if card.get("vip") and card["value"] is not None),
            "note": (
                "Observed values use live parsers, dated cache, then sourced "
                "verified baselines; model scenarios stay separate from facts."
            ),
        },
        "change_memory": memory_summary,
        "gemini_analysis": {
            "status": gemini_analysis["status"],
            "model": gemini_analysis["model"],
            "generated_at": gemini_analysis["generated_at"],
            "event_count": gemini_analysis["event_count"],
            "forecast_scenario_count": gemini_analysis.get("forecast_scenario_count", 0),
            "api_url": "api/gemini_analysis.json",
        },
        "card_insights": card_insights,
        "forecast_provider_health": external_forecast_data.get("providers", []),
        "macro_strategy": macro_strategy,
        "pine_signals": pine_signals,
        "source_health": sources,
        "history": history,
        "cards": cards,
    }

    (OUTPUT_DIR / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUTPUT_DIR / "pine_signals.json").write_text(json.dumps(pine_signals, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    MEMORY_FILE.write_text(json.dumps(memory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    GEMINI_ANALYSIS_FILE.write_text(json.dumps(gemini_analysis, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    FORECAST_SOURCE_CACHE_FILE.write_text(
        json.dumps(external_forecast_data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    build_frontend_api(payload, history, memory, gemini_analysis, card_insights)
    (DOCS_DIR / "index.html").write_text(render_html(payload), encoding="utf-8")

    vip_available = payload["coverage"]["vip_available"]
    vip_cards = payload["coverage"]["vip_cards"]
    pine_line = format_pine_telegram_summary(pine_signals)
    summary = (
        f"vimo-VN updated: {available}/{len(cards)} cards have observed values; "
        f"VIP {vip_available}/{vip_cards}; Gemini {gemini_analysis['status']}; "
        f"pending changes {memory_summary['pending_ai_events']}.%0A{pine_line}"
    )
    (OUTPUT_DIR / "telegram_summary.txt").write_text(summary + "\n", encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"vimo-VN pipeline failed: {exc}", file=sys.stderr)
        raise
