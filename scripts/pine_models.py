"""Python implementation of the 7 TradingView Pine Script models for vimo-VN.

Ports the quantitative engines from:
1. MacroAcademic VI v7.0.0
2. MAVN VI v3.2.1
3. VN YieldCurveLab 2.3.0 VI
4. Ban do chi so VN v3.1.3e
5. Macro TP VN v8.2.2
6. VN ValModel Lab v2.3a
7. VN FinVal v2.1

Outputs remain descriptive quantitative associations and screening filters,
separate from observed ``facts.json`` and never investment recommendations.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timezone
from typing import Any

from pine_data import MARKET_INDICES, SECTOR_INDICES, collect_pine_inputs


Z95 = 1.959964
Z_FWER95 = 2.394
Z_FWER90 = 2.128
Z_SECTOR = 2.61
Z_BONFERRONI_11 = 2.837596

MARKET_META = {
    "VNINDEX": "VN-Index (Toàn sàn)",
    "VN30": "VN30 (Vốn hóa lớn)",
    "VN100": "VN100",
    "VNALLSHARE": "VNAllshare",
    "VNMIDCAP": "VNMidcap (Vừa)",
    "VNSMALLCAP": "VNSmallcap (Nhỏ)",
}

SECTOR_META = {
    "VNFIN": "Tài chính",
    "VNFINSELECT": "Tài chính chọn lọc",
    "VNIND": "Công nghiệp",
    "VNIT": "Công nghệ thông tin",
    "VNREAL": "Bất động sản",
    "VNCONS": "Tiêu dùng thiết yếu",
    "VNCOND": "Tiêu dùng không thiết yếu",
    "VNENE": "Năng lượng",
    "VNMAT": "Nguyên vật liệu",
    "VNHEAL": "Chăm sóc sức khỏe",
    "VNUTI": "Tiện ích",
}


# ---------------------------------------------------------------------------
# Math & statistical helpers
# ---------------------------------------------------------------------------

def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _round_opt(x: float | None, digits: int = 2) -> float | None:
    return round(float(x), digits) if _is_num(x) else None


def _wavg(pairs: list[tuple[float | None, float]]) -> float | None:
    s = 0.0
    w = 0.0
    for val, weight in pairs:
        if _is_num(val) and weight > 0:
            s += float(val) * weight
            w += weight
    return s / w if w > 0 else None


def _ema_series(values: list[float | None], length: int) -> list[float | None]:
    if length <= 1:
        return list(values)
    alpha = 2.0 / (length + 1.0)
    out: list[float | None] = []
    prev: float | None = None
    for v in values:
        if not _is_num(v):
            out.append(prev)
            continue
        fv = float(v)
        prev = fv if prev is None else alpha * fv + (1.0 - alpha) * prev
        out.append(prev)
    return out


def _last_percentrank(values: list[float | None], length: int, min_periods: int = 60) -> float | None:
    if not values or not _is_num(values[-1]):
        return None
    win = [float(v) for v in values[-length:] if _is_num(v)]
    if len(win) < min_periods:
        return None
    fcur = float(values[-1])  # type: ignore[arg-type]
    return 100.0 * sum(1 for x in win if x <= fcur) / len(win)


def _last_robust_z(values: list[float | None], length: int, clip: float = 3.0, min_periods: int = 24) -> float | None:
    if not values or not _is_num(values[-1]):
        return None
    win = [float(v) for v in values[-length:] if _is_num(v)]
    if len(win) < min_periods:
        return None
    return _robust_z_from_window(win, float(values[-1]), clip)  # type: ignore[arg-type]


def _rolling_percentrank(values: list[float | None], length: int, min_periods: int = 60) -> list[float | None]:
    out: list[float | None] = []
    for i, cur in enumerate(values):
        if not _is_num(cur):
            out.append(None)
            continue
        win = [float(v) for v in values[max(0, i - length + 1) : i + 1] if _is_num(v)]
        if len(win) < min_periods:
            out.append(None)
            continue
        fcur = float(cur)
        le = sum(1 for x in win if x <= fcur)
        out.append(100.0 * le / len(win))
    return out


def _rolling_percentile(values: list[float | None], length: int, pct: float, min_periods: int = 60) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(values)):
        win = sorted(float(v) for v in values[max(0, i - length + 1) : i + 1] if _is_num(v))
        if len(win) < min_periods:
            out.append(None)
            continue
        pos = _clamp(pct / 100.0, 0.0, 1.0) * (len(win) - 1)
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        val = win[lo] if lo == hi else win[lo] + (win[hi] - win[lo]) * (pos - lo)
        out.append(val)
    return out


def _rolling_roc(values: list[float | None], period: int) -> list[float | None]:
    out: list[float | None] = []
    for i, cur in enumerate(values):
        if i < period or not _is_num(cur) or not _is_num(values[i - period]):
            out.append(None)
            continue
        prev = float(values[i - period])  # type: ignore[arg-type]
        out.append(((float(cur) / prev) - 1.0) * 100.0 if prev != 0 else None)
    return out


def _rolling_stdev(values: list[float | None], length: int, min_periods: int = 20) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(values)):
        win = [float(v) for v in values[max(0, i - length + 1) : i + 1] if _is_num(v)]
        if len(win) < min_periods:
            out.append(None)
            continue
        out.append(statistics.stdev(win) if len(win) > 1 else 0.0)
    return out


def _robust_z_from_window(win: list[float], cur: float, clip: float = 3.0) -> float | None:
    if len(win) < 12 or not _is_num(cur):
        return None
    med = statistics.median(win)
    mad = statistics.median(abs(x - med) for x in win)
    denom = 1.4826 * mad
    if denom <= 1e-10 and len(win) > 1:
        denom = statistics.stdev(win)
    if denom <= 1e-10:
        return 0.0
    return _clamp((float(cur) - med) / denom, -clip, clip)


def _rolling_robust_z(values: list[float | None], length: int, clip: float = 3.0, min_periods: int = 24) -> list[float | None]:
    out: list[float | None] = []
    for i, cur in enumerate(values):
        if not _is_num(cur):
            out.append(None)
            continue
        win = [float(v) for v in values[max(0, i - length + 1) : i + 1] if _is_num(v)]
        if len(win) < min_periods:
            out.append(None)
            continue
        out.append(_robust_z_from_window(win, float(cur), clip))
    return out


def _tcrit_approx(z: float, df: float | None) -> float | None:
    if df is None or df <= 2:
        return None
    inv = 1.0 / df
    return z + (z**3 + z) * inv / 4.0 + (5.0 * z**5 + 16.0 * z**3 + 3.0 * z) * inv * inv / 96.0


def _tcrit95_table(n: int) -> float:
    df = n - 1
    if df <= 1:
        return 12.706
    if df <= 2:
        return 4.303
    if df <= 3:
        return 3.182
    if df <= 4:
        return 2.776
    if df <= 5:
        return 2.571
    if df <= 6:
        return 2.447
    if df <= 8:
        return 2.306
    if df <= 12:
        return 2.179
    if df <= 15:
        return 2.131
    if df <= 20:
        return 2.086
    if df <= 30:
        return 2.042
    if df <= 60:
        return 2.000
    if df <= 120:
        return 1.980
    return Z95


def _welch_effect(c_vals: list[float], o_vals: list[float]) -> dict[str, Any]:
    nc, no = len(c_vals), len(o_vals)
    c_mean = statistics.mean(c_vals) if nc > 0 else None
    o_mean = statistics.mean(o_vals) if no > 0 else None
    diff = (c_mean - o_mean) if (c_mean is not None and o_mean is not None) else None
    c_var = statistics.variance(c_vals) if nc > 1 else None
    o_var = statistics.variance(o_vals) if no > 1 else None
    a = (c_var / nc) if (c_var is not None and nc > 0) else None
    b = (o_var / no) if (o_var is not None and no > 0) else None
    se = math.sqrt(a + b) if (a is not None and b is not None) else None
    t_stat = (diff / se) if (diff is not None and se and se > 0) else None
    df_den = (a * a / (nc - 1.0) + b * b / (no - 1.0)) if (a is not None and b is not None and nc > 1 and no > 1) else None
    df = ((a + b) ** 2 / df_den) if (a is not None and b is not None and df_den and df_den > 0) else None
    pooled_var = (
        (((nc - 1.0) * c_var + (no - 1.0) * o_var) / (nc + no - 2.0))
        if (c_var is not None and o_var is not None and (nc + no) > 2)
        else None
    )
    hedges_g = None
    if diff is not None and pooled_var is not None and pooled_var > 0 and (nc + no) > 3:
        d = diff / math.sqrt(pooled_var)
        j = 1.0 - 3.0 / (4.0 * (nc + no) - 9.0)
        hedges_g = d * j
    crit95 = _tcrit_approx(Z_FWER95, df)
    crit90 = _tcrit_approx(Z_FWER90, df)
    lcb95 = (diff - crit95 * se) if (diff is not None and se is not None and crit95 is not None) else None
    ucb95 = (diff + crit95 * se) if (diff is not None and se is not None and crit95 is not None) else None
    lcb90 = (diff - crit90 * se) if (diff is not None and se is not None and crit90 is not None) else None
    ucb90 = (diff + crit90 * se) if (diff is not None and se is not None and crit90 is not None) else None
    return {
        "n_reg": nc,
        "n_oth": no,
        "c_mean": c_mean,
        "o_mean": o_mean,
        "effect": diff,
        "se": se,
        "t_stat": t_stat,
        "df": df,
        "hedges_g": hedges_g,
        "lcb95": lcb95,
        "ucb95": ucb95,
        "lcb90": lcb90,
        "ucb90": ucb90,
    }


def _wilson_ci(successes: int, total: int, z: float = Z95) -> tuple[float | None, float | None]:
    if total <= 0:
        return None, None
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total) / denom
    return max(0.0, center - half), min(1.0, center + half)


# ---------------------------------------------------------------------------
# Alignment on VNINDEX daily trading calendar
# ---------------------------------------------------------------------------

def _align_ffill_series(dates: list[str], dated_map: dict[str, float]) -> tuple[list[float | None], list[int | None]]:
    """Forward-fill sparse daily/weekly series onto trading dates and track age in days."""
    sorted_pts = sorted((dt, float(val)) for dt, val in dated_map.items() if _is_num(val))
    out_vals: list[float | None] = []
    out_ages: list[int | None] = []
    p_idx = -1
    for dt in dates:
        while p_idx + 1 < len(sorted_pts) and sorted_pts[p_idx + 1][0] <= dt:
            p_idx += 1
        if p_idx >= 0:
            src_dt, src_val = sorted_pts[p_idx]
            out_vals.append(src_val)
            age = (datetime.fromisoformat(dt) - datetime.fromisoformat(src_dt)).days
            out_ages.append(max(0, age))
        else:
            out_vals.append(None)
            out_ages.append(None)
    return out_vals, out_ages


def _build_aligned_daily(inputs: dict[str, Any]) -> dict[str, Any]:
    index_bars = inputs.get("index_bars") or {}
    vni_bars = index_bars.get("VNINDEX") or []
    dates = [b["date"] for b in vni_bars]
    daily_maps = inputs.get("daily_series") or {}

    series_vals: dict[str, list[float | None]] = {}
    series_ages: dict[str, list[int | None]] = {}
    for key, mp in daily_maps.items():
        vals, ages = _align_ffill_series(dates, mp)
        series_vals[key] = vals
        series_ages[key] = ages

    idx_close: dict[str, list[float | None]] = {}
    idx_high: dict[str, list[float | None]] = {}
    idx_low: dict[str, list[float | None]] = {}
    for sym in MARKET_INDICES + SECTOR_INDICES:
        bar_map = {b["date"]: b for b in (index_bars.get(sym) or [])}
        c_arr: list[float | None] = []
        h_arr: list[float | None] = []
        l_arr: list[float | None] = []
        last_c = last_h = last_l = None
        for dt in dates:
            b = bar_map.get(dt)
            if b:
                last_c, last_h, last_l = float(b["close"]), float(b["high"]), float(b["low"])
            c_arr.append(last_c)
            h_arr.append(last_h)
            l_arr.append(last_l)
        idx_close[sym] = c_arr
        idx_high[sym] = h_arr
        idx_low[sym] = l_arr

    return {
        "dates": dates,
        "series": series_vals,
        "ages": series_ages,
        "idx_close": idx_close,
        "idx_high": idx_high,
        "idx_low": idx_low,
    }


def _bucket_from_risk(risk: float | None) -> int | None:
    if not _is_num(risk):
        return None
    r = float(risk)
    if r < 20:
        return 0
    if r < 40:
        return 1
    if r < 60:
        return 2
    if r < 80:
        return 3
    return 4


def _bucket_label_vi(b: int | None) -> str:
    return {
        0: "B0 ÔN HÒA",
        1: "B1 THẤP",
        2: "B2 VỪA",
        3: "B3 CAO",
        4: "B4 CỰC ĐOAN",
    }.get(b if b is not None else -1, "CHƯA ĐỦ MẪU")


# ---------------------------------------------------------------------------
# 1) MacroAcademic VI v7.0.0
# ---------------------------------------------------------------------------

def run_macro_academic_v7(aligned: dict[str, Any]) -> dict[str, Any]:
    dates: list[str] = aligned["dates"]
    n = len(dates)
    s = aligned["series"]
    ages = aligned["ages"]
    if n < 60:
        return {"id": "macro_academic_v7", "status": "INSUFFICIENT_DATA", "observations": n}

    policy = s["vnintr"]
    b2 = s["vn02y"]
    b10 = s["vn10y"]
    us10 = s["us10y"]
    ib = s["vninbr"]
    fx = s["usdvnd"]
    fed = s["usintr"]

    liq_stress = [(ib[i] - policy[i]) if (_is_num(ib[i]) and _is_num(policy[i])) else None for i in range(n)]
    curve_10_2 = [(b10[i] - b2[i]) if (_is_num(b10[i]) and _is_num(b2[i])) else None for i in range(n)]
    vn_us_gap = [(b10[i] - us10[i]) if (_is_num(b10[i]) and _is_num(us10[i])) else None for i in range(n)]
    long_pol_gap = [(b10[i] - policy[i]) if (_is_num(b10[i]) and _is_num(policy[i])) else None for i in range(n)]
    fed_gap = [(fed[i] - policy[i]) if (_is_num(fed[i]) and _is_num(policy[i])) else None for i in range(n)]

    lb = 504
    min_p = 60
    stress_risk = _rolling_percentrank(liq_stress, lb, min_p)
    curve_rk = _rolling_percentrank(curve_10_2, lb, min_p)
    intl_rk = _rolling_percentrank(vn_us_gap, lb, min_p)
    spread_rk = _rolling_percentrank(long_pol_gap, lb, min_p)
    curve_risk = [(100.0 - v) if _is_num(v) else None for v in curve_rk]
    intl_risk = [(100.0 - v) if _is_num(v) else None for v in intl_rk]
    spread_risk = [(100.0 - v) if _is_num(v) else None for v in spread_rk]

    fx_yoy = _rolling_roc(fx, 252)
    fx_dep_yoy = [max(v, 0.0) if _is_num(v) else None for v in fx_yoy]
    fx_ret21 = _rolling_roc(fx, 21)
    fx_vol3m = _rolling_stdev(fx_ret21, 63, 20)
    fx_dep_risk = _rolling_percentrank(fx_dep_yoy, lb, min_p)
    fx_vol_risk = _rolling_percentrank(fx_vol3m, lb, min_p)
    fx_pressure = [_wavg([(fx_dep_risk[i], 0.65), (fx_vol_risk[i], 0.35)]) for i in range(n)]
    fed_gap_risk = _rolling_percentrank(fed_gap, lb, min_p)

    layer_funding = stress_risk
    layer_domestic = [_wavg([(curve_risk[i], 0.60), (spread_risk[i], 0.40)]) for i in range(n)]
    layer_external = [_wavg([(intl_risk[i], 0.35), (fed_gap_risk[i], 0.25), (fx_pressure[i], 0.40)]) for i in range(n)]

    latent_w: list[float | None] = []
    latent_eq: list[float | None] = []
    constraint_lat: list[float | None] = []
    dq_series: list[float | None] = []
    freshness_last = 0.0

    for i in range(n):
        comps = [stress_risk[i], curve_risk[i], spread_risk[i], intl_risk[i], fed_gap_risk[i], fx_pressure[i]]
        c_cnt = sum(1 for v in comps if _is_num(v))
        layers = [layer_funding[i], layer_domestic[i], layer_external[i]]
        l_cnt = sum(1 for v in layers if _is_num(v))
        valid = c_cnt >= 4 and l_cnt >= 2
        latent_w.append(_wavg([(layer_funding[i], 0.40), (layer_domestic[i], 0.35), (layer_external[i], 0.25)]) if valid else None)
        latent_eq.append(_wavg([(layer_funding[i], 1.0), (layer_domestic[i], 1.0), (layer_external[i], 1.0)]) if valid else None)
        constraint_lat.append(_wavg([(layer_funding[i], 0.40), (layer_domestic[i], 0.25), (layer_external[i], 0.35)]) if valid else None)

        src_vals = [policy[i], b2[i], b10[i], us10[i], ib[i], fx[i], fed[i]]
        src_cov = sum(1 for v in src_vals if _is_num(v)) / 7.0 * 100.0
        comp_cov = c_cnt / 6.0 * 100.0
        fresh_items = []
        for k, tol in (("vnintr", 14.0), ("vn02y", 5.0), ("vn10y", 5.0), ("us10y", 5.0), ("vninbr", 7.0), ("usdvnd", 5.0), ("usintr", 14.0)):
            age_d = ages[k][i]
            if age_d is not None:
                fresh_items.append(_clamp(150.0 - 50.0 * age_d / tol, 0.0, 100.0))
        fresh = statistics.mean(fresh_items) if fresh_items else 0.0
        if i == n - 1:
            freshness_last = fresh
        dq_series.append(_wavg([(comp_cov, 0.50), (src_cov, 0.25), (fresh, 0.25)]))

    risk_pct = _rolling_percentrank(latent_w, lb, min_p)
    risk_eq_pct = _rolling_percentrank(latent_eq, lb, min_p)
    constraint_idx = _rolling_percentrank(constraint_lat, lb, min_p)
    buckets = [_bucket_from_risk(r) for r in risk_pct]

    last = n - 1
    r_now = risk_pct[last]
    b_now = buckets[last]
    r_20ago = risk_pct[last - 20] if last >= 20 else None
    impulse = (r_now - r_20ago) if (_is_num(r_now) and _is_num(r_20ago)) else None

    recent_b = [b for b in buckets[max(0, last - 5) : last] if b is not None]
    persistence = (100.0 * sum(1 for b in recent_b if b == b_now) / len(recent_b)) if (b_now is not None and recent_b) else None

    layers_now = [v for v in (layer_funding[last], layer_domestic[last], layer_external[last]) if _is_num(v)]
    concordance = None
    if layers_now:
        l_mean = statistics.mean(layers_now)
        l_disp = math.sqrt(sum((x - l_mean) ** 2 for x in layers_now) / len(layers_now))
        concordance = _clamp(100.0 - 2.0 * l_disp, 0.0, 100.0)

    spec_score = None
    if _is_num(r_now) and _is_num(risk_eq_pct[last]):
        spec_score = _clamp(100.0 - 2.0 * abs(float(r_now) - float(risk_eq_pct[last])), 0.0, 100.0)

    dq_now = dq_series[last]
    rel_raw = _wavg([(concordance, 0.35), (persistence, 0.25), (dq_now, 0.20), (spec_score, 0.20)])
    rel_now = rel_raw
    if _is_num(rel_raw) and _is_num(concordance) and _is_num(spec_score):
        if concordance < 25 or spec_score < 40:
            rel_now = min(rel_raw, 44.0)
        elif concordance < 40 or spec_score < 60:
            rel_now = min(rel_raw, 59.0)

    # Non-overlapping horizon evidence for VNINDEX
    vni = aligned["idx_close"]["VNINDEX"]
    vni_low = aligned["idx_low"]["VNINDEX"]
    split_ts = "2020-01-01" if any(dt < "2020-01-01" for dt in dates) else dates[n // 2]

    def _horizon_evidence(horizon: int, min_effect: float) -> dict[str, Any]:
        c_rets: list[float] = []
        o_rets: list[float] = []
        c_dds: list[float] = []
        c_qs: list[float] = []
        o_qs: list[float] = []
        pre_c: list[float] = []
        pre_o: list[float] = []
        post_c: list[float] = []
        post_o: list[float] = []
        phase_agree = 0
        phase_valid = 0

        # Primary phase (slot 0)
        for i in range(horizon, n, horizon):
            entry = i - horizon
            eb = buckets[entry]
            if eb is None or not _is_num(vni[i]) or not _is_num(vni[entry]) or vni[entry] <= 0:
                continue
            ret = math.log(float(vni[i]) / float(vni[entry]))
            if abs(ret) > 2.0:
                continue
            win_lows = [float(vni_low[j]) for j in range(entry, i + 1) if _is_num(vni_low[j])]
            dd = min(0.0, min(win_lows) / float(vni[entry]) - 1.0) if win_lows else 0.0
            dq_e = dq_series[entry]
            is_pre = dates[entry] < split_ts
            if eb == b_now:
                c_rets.append(ret)
                c_dds.append(dd)
                if _is_num(dq_e):
                    c_qs.append(float(dq_e))
                (pre_c if is_pre else post_c).append(ret)
            else:
                o_rets.append(ret)
                if _is_num(dq_e):
                    o_qs.append(float(dq_e))
                (pre_o if is_pre else post_o).append(ret)

        eff = _welch_effect(c_rets, o_rets)
        # Phase robustness slots 1..4
        step = max(1, horizon // 5)
        for p in range(1, 5):
            pc, po = [], []
            for i in range(horizon + p * step, n, horizon):
                entry = i - horizon
                eb = buckets[entry]
                if eb is None or not _is_num(vni[i]) or not _is_num(vni[entry]) or vni[entry] <= 0:
                    continue
                ret = math.log(float(vni[i]) / float(vni[entry]))
                (pc if eb == b_now else po).append(ret)
            if len(pc) >= 12 and len(po) >= 12 and eff["effect"] is not None:
                peff = statistics.mean(pc) - statistics.mean(po)
                if peff != 0:
                    phase_valid += 1
                    if (eff["effect"] > 0 and peff > 0) or (eff["effect"] < 0 and peff < 0):
                        phase_agree += 1
        phase_pct = (100.0 * phase_agree / phase_valid) if phase_valid >= 3 else None

        pre_eff = _welch_effect(pre_c, pre_o)
        post_eff = _welch_effect(post_c, post_o)
        split_label = "NA"
        if all(x is not None for x in (pre_eff["effect"], post_eff["effect"], pre_eff["se"], post_eff["se"])) and len(pre_c) >= 12 and len(pre_o) >= 12 and len(post_c) >= 12 and len(post_o) >= 12:
            same_pos = pre_eff["effect"] > 0 and post_eff["effect"] > 0
            same_neg = pre_eff["effect"] < 0 and post_eff["effect"] < 0
            b_se = math.sqrt(pre_eff["se"] ** 2 + post_eff["se"] ** 2)
            shift = abs(pre_eff["effect"] - post_eff["effect"]) / b_se > Z95 if b_se > 0 else False
            split_label = ("ĐỔI PHA+" if shift else "ỔN ĐỊNH+") if same_pos else ("ĐỔI PHA-" if shift else "ỔN ĐỊNH-") if same_neg else "HỖN HỢP"

        q_pair = min(statistics.mean(c_qs), statistics.mean(o_qs)) if (c_qs and o_qs) else dq_now
        grade = "D"
        if eff["n_reg"] >= 12 and eff["n_oth"] >= 12 and eff["effect"] is not None and eff["hedges_g"] is not None:
            ci95 = eff["lcb95"] is not None and eff["ucb95"] is not None and (eff["lcb95"] > 0 or eff["ucb95"] < 0)
            ci90 = eff["lcb90"] is not None and eff["ucb90"] is not None and (eff["lcb90"] > 0 or eff["ucb90"] < 0)
            stable_dir = (eff["effect"] > 0 and split_label == "ỔN ĐỊNH+") or (eff["effect"] < 0 and split_label == "ỔN ĐỊNH-")
            material = abs(eff["effect"]) >= min_effect and abs(eff["hedges_g"]) >= 0.20
            if eff["n_reg"] >= 30 and eff["n_oth"] >= 30 and (q_pair or 0) >= 85 and stable_dir and material and (phase_pct or 0) >= 75 and ci95:
                grade = "A"
            elif eff["n_reg"] >= 20 and eff["n_oth"] >= 20 and (q_pair or 0) >= 70 and stable_dir and material and (phase_pct or 0) >= 75 and ci90:
                grade = "B"
            elif (q_pair or 0) >= 70 and stable_dir and material and (phase_pct or 0) >= 50:
                grade = "C+"
            else:
                grade = "C"

        win_rate = (100.0 * sum(1 for r in c_rets if r > 0) / len(c_rets)) if c_rets else None
        return {
            "horizon": f"{horizon}D",
            "c_mean_pct": _round_opt((math.exp(eff["c_mean"]) - 1.0) * 100.0 if eff["c_mean"] is not None else None),
            "o_mean_pct": _round_opt((math.exp(eff["o_mean"]) - 1.0) * 100.0 if eff["o_mean"] is not None else None),
            "effect_pct": _round_opt((math.exp(eff["effect"]) - 1.0) * 100.0 if eff["effect"] is not None else None),
            "hedges_g": _round_opt(eff["hedges_g"]),
            "t_stat": _round_opt(eff["t_stat"]),
            "win_rate_pct": _round_opt(win_rate, 1),
            "avg_dd_pct": _round_opt(statistics.mean(c_dds) * 100.0 if c_dds else None),
            "n_reg": eff["n_reg"],
            "n_oth": eff["n_oth"],
            "split_label": split_label,
            "phase_agree_pct": _round_opt(phase_pct, 0),
            "grade": grade,
        }

    ev5 = _horizon_evidence(5, 0.005)
    ev20 = _horizon_evidence(20, 0.010)
    ev60 = _horizon_evidence(60, 0.020)

    # 20D non-overlapping market & sector summary in current bucket
    markets_out: list[dict[str, Any]] = []
    for sym in MARKET_INDICES:
        cls_s = aligned["idx_close"][sym]
        low_s = aligned["idx_low"][sym]
        rets, dds = [], []
        for i in range(20, n, 20):
            e = i - 20
            if buckets[e] == b_now and _is_num(cls_s[i]) and _is_num(cls_s[e]) and cls_s[e] > 0:
                r = math.log(float(cls_s[i]) / float(cls_s[e]))
                if abs(r) <= 2.0:
                    rets.append(r)
                    w_low = [float(low_s[j]) for j in range(e, i + 1) if _is_num(low_s[j])]
                    dds.append(min(0.0, min(w_low) / float(cls_s[e]) - 1.0) if w_low else 0.0)
        nn = len(rets)
        mm = statistics.mean(rets) if nn else None
        se = (statistics.stdev(rets) / math.sqrt(nn)) if nn > 1 else None
        win = (100.0 * sum(1 for r in rets if r > 0) / nn) if nn else None
        markets_out.append({
            "symbol": sym,
            "name_vi": MARKET_META.get(sym, sym),
            "last_close": _round_opt(cls_s[last], 2),
            "mean_20d_pct": _round_opt((math.exp(mm) - 1.0) * 100.0 if mm is not None else None),
            "se_pct": _round_opt(se * 100.0 if se is not None else None),
            "win_rate_pct": _round_opt(win, 1),
            "avg_dd_pct": _round_opt(statistics.mean(dds) * 100.0 if dds else None),
            "n": nn,
            "sample_grade": "ĐẠT" if nn >= 30 else ("MẪU THẤP" if nn >= 12 else "THIẾU MẪU"),
        })

    sectors_out: list[dict[str, Any]] = []
    for sym in SECTOR_INDICES:
        cls_s = aligned["idx_close"][sym]
        rrs = []
        for i in range(20, n, 20):
            e = i - 20
            if buckets[e] == b_now and _is_num(cls_s[i]) and _is_num(cls_s[e]) and _is_num(vni[i]) and _is_num(vni[e]) and cls_s[e] > 0 and vni[e] > 0:
                rs = math.log(float(cls_s[i]) / float(cls_s[e]))
                rb = math.log(float(vni[i]) / float(vni[e]))
                if abs(rs) <= 2.0 and abs(rb) <= 2.0:
                    rrs.append(rs - rb)
        nn = len(rrs)
        mm = statistics.mean(rrs) if nn else None
        se = (statistics.stdev(rrs) / math.sqrt(nn)) if nn > 1 else None
        shr = (mm * (nn / (nn + 20.0))) if (mm is not None and nn > 0) else None
        crit = _tcrit_approx(Z_SECTOR, nn - 1.0) if nn >= 12 else None
        lead_bound = (shr - crit * se) if (shr is not None and se is not None and crit is not None) else None
        lag_bound = (shr + crit * se) if (shr is not None and se is not None and crit is not None) else None
        side = "TRUNG TÍNH"
        if shr is not None and lead_bound is not None and lag_bound is not None:
            if lead_bound > 0:
                side = "DẪN ĐẦU ĐÃ XÁC NHẬN"
            elif lag_bound < 0:
                side = "TỤT HẬU ĐÃ XÁC NHẬN"
            elif shr > 0:
                side = "DẪN ĐẦU TẠM THỜI"
            elif shr < 0:
                side = "TỤT HẬU TẠM THỜI"
        sectors_out.append({
            "symbol": sym,
            "name_vi": SECTOR_META.get(sym, sym),
            "last_close": _round_opt(cls_s[last], 2),
            "mean_rr_pct": _round_opt((math.exp(mm) - 1.0) * 100.0 if mm is not None else None),
            "shrink_rr_pct": _round_opt((math.exp(shr) - 1.0) * 100.0 if shr is not None else None),
            "se_pct": _round_opt(se * 100.0 if se is not None else None),
            "lead_bound_pct": _round_opt(lead_bound * 100.0 if lead_bound is not None else None),
            "lag_bound_pct": _round_opt(lag_bound * 100.0 if lag_bound is not None else None),
            "n": nn,
            "side": side,
        })
    sectors_out.sort(key=lambda x: x["shrink_rr_pct"] if x["shrink_rr_pct"] is not None else -999.0, reverse=True)

    c_idx_now = constraint_idx[last]
    c_zone = "NA" if not _is_num(c_idx_now) else ("RÀNG BUỘC CAO" if c_idx_now >= 70 else ("DƯ ĐỊA NỚI LỎNG" if c_idx_now <= 30 else "RÀNG BUỘC VỪA"))
    imp_txt = "NA" if not _is_num(impulse) else ("TĂNG NHANH" if impulse >= 10 else ("ĐANG TĂNG" if impulse >= 4 else ("GIẢM NHANH" if impulse <= -10 else ("ĐANG GIẢM" if impulse <= -4 else "ỔN ĐỊNH"))))

    if not _is_num(r_now):
        regime_lbl = "THIẾU DỮ LIỆU"
    else:
        rise = _is_num(impulse) and impulse >= 4
        fall = _is_num(impulse) and impulse <= -4
        if r_now >= 80:
            regime_lbl = "ÁP LỰC CỰC ĐOAN / TĂNG TỐC" if rise else ("ÁP LỰC CỰC ĐOAN / HẠ NHIỆT" if fall else "ÁP LỰC CỰC ĐOAN / KÉO DÀI")
        elif r_now >= 60:
            regime_lbl = "ÁP LỰC CAO / ĐANG TĂNG" if rise else ("ÁP LỰC CAO / HẠ NHIỆT" if fall else "ÁP LỰC CAO / ỔN ĐỊNH")
        elif r_now >= 40:
            regime_lbl = "ÁP LỰC THẮT CHẶT / ĐANG TĂNG" if rise else ("ÁP LỰC ĐANG BÌNH THƯỜNG HÓA" if fall else "RỦI RO VỪA / ỔN ĐỊNH")
        else:
            regime_lbl = "RỦI RO THẤP / ĐANG TĂNG" if rise else ("ÁP LỰC ĐANG HẠ NHIỆT" if fall else "RỦI RO THẤP / ỔN ĐỊNH")

    ev20_ok = ev20["grade"] in {"A", "B"}
    eff20 = ev20["effect_pct"]
    tactical_bias = "CHƯA RÕ"
    if eff20 is not None and ev20["n_reg"] >= 12 and ev20["n_oth"] >= 12:
        if ev20_ok and eff20 < 0:
            tactical_bias = "PHÒNG THỦ"
        elif ev20_ok and eff20 > 0:
            tactical_bias = "ƯA RỦI RO"
        else:
            tactical_bias = "TRUNG TÍNH"

    return {
        "id": "macro_academic_v7",
        "title": "MacroAcademic VI v7.0.0",
        "subtitle": "Hệ thống cảnh báo vĩ mô 3 lớp & Độ bền học thuật",
        "as_of": dates[last],
        "observations": n,
        "risk_pct": _round_opt(r_now, 1),
        "bucket": b_now,
        "bucket_label": _bucket_label_vi(b_now),
        "macro_regime": regime_lbl,
        "risk_impulse_20d": _round_opt(impulse, 1),
        "impulse_label": imp_txt,
        "layers": {
            "funding": _round_opt(layer_funding[last], 1),
            "domestic": _round_opt(layer_domestic[last], 1),
            "external": _round_opt(layer_external[last], 1),
        },
        "spreads": {
            "liquidity_stress": _round_opt(liq_stress[last], 3),
            "curve_10y_2y": _round_opt(curve_10_2[last], 3),
            "vn_us_10y_gap": _round_opt(vn_us_gap[last], 3),
            "long_policy_gap": _round_opt(long_pol_gap[last], 3),
            "fed_gap": _round_opt(fed_gap[last], 3),
        },
        "constraint_index": _round_opt(c_idx_now, 1),
        "constraint_zone": c_zone,
        "persistence_score": _round_opt(persistence, 1),
        "concordance_score": _round_opt(concordance, 1),
        "specification_score": _round_opt(spec_score, 1),
        "freshness_score": _round_opt(freshness_last, 1),
        "data_quality_score": _round_opt(dq_now, 1),
        "model_reliability": _round_opt(rel_now, 1),
        "tactical_bias": tactical_bias,
        "horizons": [ev5, ev20, ev60],
        "markets": markets_out,
        "sectors": sectors_out,
    }


# ---------------------------------------------------------------------------
# 2) MAVN VI v3.2.1 (Monthly/Quarterly Macro Engine & Taylor Rule)
# ---------------------------------------------------------------------------

def _monthly_last_map(dated_map: dict[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    for dt, val in sorted(dated_map.items()):
        if _is_num(val):
            out[dt[:7]] = float(val)
    return out


def run_mavn_v321(inputs: dict[str, Any], aligned: dict[str, Any], vimo_cards: list[dict[str, Any]]) -> dict[str, Any]:
    rolling = inputs.get("rolling_series") or {}
    tv_glob = inputs.get("tv_global") or {}
    daily = inputs.get("daily_series") or {}

    card_vals = {c["key"]: c["value"] for c in vimo_cards if _is_num(c.get("value"))}

    # Build monthly series for CPI, Policy, Interbank, VN10Y, VN02Y, FX, Oil, GDP
    cpi_monthly = _monthly_last_map(rolling.get("cpi_yoy") or {})
    # Backfill annual WB CPI onto months if monthly NSO series is short
    for yr_dt, val in (inputs.get("wb_cpi_annual") or {}).items():
        yr = yr_dt[:4]
        for m in range(1, 13):
            ym = f"{yr}-{m:02d}"
            cpi_monthly.setdefault(ym, float(val))
    if _is_num(card_vals.get("cpi")):
        cpi_monthly[inputs["as_of_date"][:7]] = float(card_vals["cpi"])
    elif _is_num((tv_glob.get("ECONOMICS:VNIRYY") or {}).get("close")):
        cpi_monthly[inputs["as_of_date"][:7]] = float(tv_glob["ECONOMICS:VNIRYY"]["close"])

    gdp_monthly = _monthly_last_map(rolling.get("gdp_yoy") or {})
    for yr_dt, val in (inputs.get("wb_gdp_annual") or {}).items():
        yr = yr_dt[:4]
        for m in range(1, 13):
            gdp_monthly.setdefault(f"{yr}-{m:02d}", float(val))
    if _is_num((tv_glob.get("ECONOMICS:VNGDPYY") or {}).get("close")):
        gdp_monthly[inputs["as_of_date"][:7]] = float(tv_glob["ECONOMICS:VNGDPYY"]["close"])

    ib_m = _monthly_last_map(daily.get("vninbr") or {})
    pol_m = _monthly_last_map(daily.get("vnintr") or {})
    vn10_m = _monthly_last_map(daily.get("vn10y") or {})
    vn02_m = _monthly_last_map(daily.get("vn02y") or {})
    fx_m = _monthly_last_map(daily.get("usdvnd") or {})
    oil_m = _monthly_last_map(daily.get("ukoil") or {})

    months = sorted(set(cpi_monthly) & set(vn10_m) & set(pol_m))
    if len(months) < 12:
        months = sorted(set(vn10_m) | set(pol_m) | set(cpi_monthly))

    # Forward-fill across canonical sorted months
    all_months = sorted(set(cpi_monthly) | set(gdp_monthly) | set(ib_m) | set(pol_m) | set(vn10_m) | set(vn02_m) | set(fx_m) | set(oil_m))
    if not all_months:
        return {"id": "mavn_v321", "title": "MAVN VI v3.2.1", "status": "INSUFFICIENT_DATA"}

    def _ff(mp: dict[str, float]) -> list[float | None]:
        res, prev = [], None
        for m in all_months:
            if m in mp:
                prev = mp[m]
            res.append(prev)
        return res

    cpi_s = _ff(cpi_monthly)
    gdp_s = _ff(gdp_monthly)
    ib_s = _ff(ib_m)
    pol_s = _ff(pol_m)
    vn10_s = _ff(vn10_m)
    vn02_s = _ff(vn02_m)
    fx_s = _ff(fx_m)
    oil_s = _ff(oil_m)

    m_cnt = len(all_months)
    cpi_trend = _ema_series(cpi_s, 24)
    cpi_ewma = _ema_series(cpi_s, 6)
    cpi_gap = [(cpi_s[i] - cpi_trend[i]) if (_is_num(cpi_s[i]) and _is_num(cpi_trend[i])) else None for i in range(m_cnt)]
    cpi_mom = [(cpi_s[i] - cpi_s[i - 1]) if (i > 0 and _is_num(cpi_s[i]) and _is_num(cpi_s[i - 1])) else None for i in range(m_cnt)]
    cpi_fcst = [
        (0.55 * cpi_ewma[i - 1] + 0.45 * cpi_trend[i - 1]) if (i > 0 and _is_num(cpi_ewma[i - 1]) and _is_num(cpi_trend[i - 1])) else cpi_s[i]
        for i in range(m_cnt)
    ]
    cpi_err = [(cpi_s[i] - cpi_fcst[i]) if (_is_num(cpi_s[i]) and _is_num(cpi_fcst[i])) else None for i in range(m_cnt)]

    gdp_trend = _ema_series(gdp_s, 36)
    gdp_gap = [(gdp_s[i] - gdp_trend[i]) if (_is_num(gdp_s[i]) and _is_num(gdp_trend[i])) else None for i in range(m_cnt)]
    gdp_accel = [(gdp_s[i] - gdp_s[i - 3]) if (i >= 3 and _is_num(gdp_s[i]) and _is_num(gdp_s[i - 3])) else None for i in range(m_cnt)]

    fx_ret = [(100.0 * math.log(fx_s[i] / fx_s[i - 1])) if (i > 0 and _is_num(fx_s[i]) and _is_num(fx_s[i - 1]) and fx_s[i] > 0 and fx_s[i - 1] > 0) else None for i in range(m_cnt)]
    oil_ret = [(100.0 * math.log(oil_s[i] / oil_s[i - 1])) if (i > 0 and _is_num(oil_s[i]) and _is_num(oil_s[i - 1]) and oil_s[i] > 0 and oil_s[i - 1] > 0) else None for i in range(m_cnt)]

    z_cpi_gap = _rolling_robust_z(cpi_gap, 60, 3.0, 12)
    z_cpi_mom = _rolling_robust_z(cpi_mom, 60, 3.0, 12)
    z_cpi_sur = _rolling_robust_z(cpi_err, 60, 3.0, 12)
    z_gdp_gap = _rolling_robust_z(gdp_gap, 60, 3.0, 12)
    z_gdp_acc = _rolling_robust_z(gdp_accel, 60, 3.0, 12)
    z_fx = _rolling_robust_z(fx_ret, 60, 3.0, 12)
    z_oil = _rolling_robust_z(oil_ret, 60, 3.0, 12)

    pi_target = 4.0
    r_star = 1.0
    phi_pi = 0.5
    phi_y = 0.5

    real_pol = [(pol_s[i] - cpi_fcst[i]) if (_is_num(pol_s[i]) and _is_num(cpi_fcst[i])) else None for i in range(m_cnt)]
    ib_spr = [(ib_s[i] - pol_s[i]) if (_is_num(ib_s[i]) and _is_num(pol_s[i])) else None for i in range(m_cnt)]
    imp_pol = [(r_star + cpi_s[i] + phi_pi * (cpi_s[i] - pi_target) + phi_y * (gdp_gap[i] or 0.0)) if _is_num(cpi_s[i]) else None for i in range(m_cnt)]
    pol_gap = [(pol_s[i] - imp_pol[i]) if (_is_num(pol_s[i]) and _is_num(imp_pol[i])) else None for i in range(m_cnt)]
    curve_slope = [(vn10_s[i] - vn02_s[i]) if (_is_num(vn10_s[i]) and _is_num(vn02_s[i])) else None for i in range(m_cnt)]
    long_pol = [(vn10_s[i] - pol_s[i]) if (_is_num(vn10_s[i]) and _is_num(pol_s[i])) else None for i in range(m_cnt)]

    z_real_pol = _rolling_robust_z(real_pol, 60, 3.0, 12)
    z_ib_spr = _rolling_robust_z(ib_spr, 60, 3.0, 12)
    z_pol_gap = _rolling_robust_z(pol_gap, 60, 3.0, 12)
    z_slope = _rolling_robust_z(curve_slope, 60, 3.0, 12)
    z_long_pol = _rolling_robust_z(long_pol, 60, 3.0, 12)

    infl_b = [_wavg([(z_cpi_gap[i], 0.50), (z_cpi_mom[i], 0.30), (z_cpi_sur[i], 0.20)]) for i in range(m_cnt)]
    mon_b = [_wavg([(z_real_pol[i], 0.45), (z_ib_spr[i], 0.35), (z_pol_gap[i], 0.20)]) for i in range(m_cnt)]
    grow_b = [_wavg([(-z_gdp_gap[i] if _is_num(z_gdp_gap[i]) else None, 0.70), (-z_gdp_acc[i] if _is_num(z_gdp_acc[i]) else None, 0.30)]) for i in range(m_cnt)]
    ext_b = [_wavg([(z_fx[i], 0.60), (z_oil[i], 0.40)]) for i in range(m_cnt)]
    curv_b = [_wavg([(-z_slope[i] if _is_num(z_slope[i]) else None, 0.65), (z_long_pol[i], 0.35)]) for i in range(m_cnt)]

    stress_s = [_wavg([(infl_b[i], 0.28), (mon_b[i], 0.28), (grow_b[i], 0.20), (ext_b[i], 0.14), (curv_b[i], 0.10)]) for i in range(m_cnt)]
    fci_s = [_wavg([(mon_b[i], 0.40), (ext_b[i], 0.25), (curv_b[i], 0.25), (grow_b[i], 0.10)]) for i in range(m_cnt)]
    pass_s = [_wavg([(ext_b[i], 0.35), (mon_b[i], 0.30), (infl_b[i], 0.25), (curv_b[i], 0.10)]) for i in range(m_cnt)]

    last = m_cnt - 1
    stress_now = stress_s[last]
    stress_valid = [v for v in stress_s if _is_num(v)]
    p_stress = (100.0 * sum(1 for v in stress_valid if v <= stress_now) / len(stress_valid)) if (_is_num(stress_now) and len(stress_valid) >= 12) else None

    if not _is_num(stress_now) or p_stress is None:
        stress_bucket = "NA"
    elif stress_now >= 1.0 and p_stress >= 90:
        stress_bucket = "B4"
    elif stress_now >= 0.35 and p_stress >= 75:
        stress_bucket = "B3"
    elif stress_now <= -1.0 and p_stress <= 10:
        stress_bucket = "B0"
    elif stress_now <= -0.35 and p_stress <= 25:
        stress_bucket = "B1"
    else:
        stress_bucket = "B2"

    # Regime classification with 2-month hysteresis
    confirmed_reg = 0
    cand_reg = 0
    cand_cnt = 0
    flips: list[int] = []
    for i in range(m_cnt):
        ib_v, gb_v = infl_b[i], grow_b[i]
        raw_reg = 0
        if _is_num(ib_v) and _is_num(gb_v):
            gc = -float(gb_v)
            ih, il = ib_v >= 0.50, ib_v <= -0.35
            gh, gl = gc >= 0.35, gc <= -0.35
            raw_reg = 1 if (ih and gh) else 2 if (ih and gl) else 3 if (il and gh) else 4 if (il and gl) else 0
        old = confirmed_reg
        if raw_reg == confirmed_reg:
            cand_reg = raw_reg
            cand_cnt = 0
        else:
            cand_cnt = (cand_cnt + 1) if raw_reg == cand_reg else 1
            cand_reg = raw_reg
            if cand_cnt >= 2:
                confirmed_reg = cand_reg
                cand_cnt = 0
        flips.append(1 if confirmed_reg != old else 0)

    regime_map = {
        1: "QUÁ NHIỆT",
        2: "ĐÌNH LẠM",
        3: "GOLDILOCKS",
        4: "GIẢM LẠM PHÁT / CHẬM LẠI",
        0: "TRUNG TÍNH / CHUYỂN TIẾP",
    }

    # 4-condition easing checklist
    inf_v = infl_b[last]
    gro_v = grow_b[last]
    ext_v = ext_b[last]
    z_cm_v = z_cpi_mom[last]
    z_fx_v = z_fx[last]
    z_rp_v = z_real_pol[last]
    z_pg_v = z_pol_gap[last]

    cond_infl = _is_num(inf_v) and _is_num(z_cm_v) and inf_v <= 0.10 and z_cm_v <= 0.10
    cond_grow = _is_num(gro_v) and gro_v >= 0.25
    cond_ext = _is_num(ext_v) and _is_num(z_fx_v) and ext_v <= 0.25 and z_fx_v <= 0.75
    cond_rest = (_is_num(z_rp_v) and z_rp_v >= 0.25) or (_is_num(z_pg_v) and z_pg_v >= 0.25)
    easing_cnt = sum(1 for c in (cond_infl, cond_grow, cond_ext, cond_rest) if c)
    easing_readiness = _wavg([
        (-inf_v if _is_num(inf_v) else None, 0.30),
        (gro_v, 0.25),
        (z_rp_v, 0.20),
        (z_pg_v, 0.15),
        (-ext_v if _is_num(ext_v) else None, 0.10),
    ])
    easing_level = (
        "Cao" if (easing_cnt >= 3 and (easing_readiness or -1) >= 0.35) else
        "Trung bình" if (easing_cnt >= 2 and (easing_readiness or -1) >= 0.0) else
        "Thấp"
    )

    imp_1m = (stress_now - stress_s[last - 1]) if (last >= 1 and _is_num(stress_now) and _is_num(stress_s[last - 1])) else 0.0
    imp_3m = (stress_now - stress_s[last - 3]) if (last >= 3 and _is_num(stress_now) and _is_num(stress_s[last - 3])) else 0.0
    macro_accel = imp_1m + 0.50 * imp_3m
    posture = (
        "Phòng thủ cao" if stress_bucket == "B4" else
        "Tăng phòng thủ" if (stress_bucket == "B3" and macro_accel >= 0.20) else
        "Có thể linh hoạt hơn" if stress_bucket in {"B0", "B1"} else
        "Giữ cân bằng"
    )

    avail_blocks = sum(1 for v in (infl_b[last], mon_b[last], grow_b[last], ext_b[last], curv_b[last]) if _is_num(v))
    cov_score = 100.0 * avail_blocks / 5.0
    sample_score = min(100.0, 100.0 * len(stress_valid) / 60.0)
    stab_score = max(0.0, 100.0 - 18.0 * sum(flips[-12:]))
    state_conf = 0.40 * cov_score + 0.30 * sample_score + 0.30 * stab_score

    return {
        "id": "mavn_v321",
        "title": "MAVN VI v3.2.1",
        "subtitle": "Chu kỳ vĩ mô tháng/quý, Quy tắc Taylor & Checklist giảm lãi suất",
        "as_of_month": all_months[last],
        "months_available": len(all_months),
        "regime_text": regime_map[confirmed_reg],
        "stress_bucket": stress_bucket,
        "p_stress": _round_opt(p_stress, 1),
        "macro_stress_z": _round_opt(stress_now, 2),
        "financial_conditions_z": _round_opt(fci_s[last], 2),
        "pass_through_z": _round_opt(pass_s[last], 2),
        "decision_posture": posture,
        "cpi_yoy": _round_opt(cpi_s[last], 2),
        "cpi_forecast": _round_opt(cpi_fcst[last], 2),
        "gdp_yoy": _round_opt(gdp_s[last], 2),
        "policy_rate": _round_opt(pol_s[last], 2),
        "implied_policy_taylor": _round_opt(imp_pol[last], 2),
        "policy_rule_gap": _round_opt(pol_gap[last], 2),
        "real_policy_rate": _round_opt(real_pol[last], 2),
        "easing_confirm_count": easing_cnt,
        "easing_level": easing_level,
        "easing_checklist": [
            {"label": "Lạm phát hạ nhiệt", "passed": cond_infl},
            {"label": "Tăng trưởng chậm lại", "passed": cond_grow},
            {"label": "Áp lực đối ngoại dịu", "passed": cond_ext},
            {"label": "Lãi suất thực/điều hành đủ thắt", "passed": cond_rest},
        ],
        "blocks": {
            "inflation": _round_opt(infl_b[last], 2),
            "monetary": _round_opt(mon_b[last], 2),
            "growth": _round_opt(grow_b[last], 2),
            "external": _round_opt(ext_b[last], 2),
            "curve": _round_opt(curv_b[last], 2),
        },
        "state_confidence": _round_opt(state_conf, 1),
    }


# ---------------------------------------------------------------------------
# 3) VN YieldCurveLab 2.3.0 VI
# ---------------------------------------------------------------------------

def run_yield_curve_lab_v230(aligned: dict[str, Any]) -> dict[str, Any]:
    dates: list[str] = aligned["dates"]
    n = len(dates)
    s = aligned["series"]
    vni = aligned["idx_close"]["VNINDEX"]
    if n < 60:
        return {"id": "yield_curve_lab_v230", "title": "VN YieldCurveLab 2.3.0 VI", "status": "INSUFFICIENT_DATA"}

    y1, y2, y3, y5, y7, y10 = s["vn01y"], s["vn02y"], s["vn03y"], s["vn05y"], s["vn07y"], s["vn10y"]
    ib, pr = s["vninbr"], s["vnintr"]

    level = [((y2[i] + y5[i] + y10[i]) / 3.0) if (_is_num(y2[i]) and _is_num(y5[i]) and _is_num(y10[i])) else None for i in range(n)]
    slope = [(y10[i] - y2[i]) if (_is_num(y10[i]) and _is_num(y2[i])) else None for i in range(n)]
    curv = [(2.0 * y5[i] - y2[i] - y10[i]) if (_is_num(y2[i]) and _is_num(y5[i]) and _is_num(y10[i])) else None for i in range(n)]

    lvl_p = _rolling_percentrank(level, 756, 60)
    slp_p = _rolling_percentrank(slope, 756, 60)
    crv_p = _rolling_percentrank(curv, 756, 60)

    curve_stress: list[float | None] = []
    for i in range(n):
        if _is_num(lvl_p[i]) and _is_num(slp_p[i]) and _is_num(crv_p[i]) and _is_num(slope[i]):
            slp_risk = 100.0 if slope[i] <= 0 else (100.0 - float(slp_p[i]))  # type: ignore[operator]
            crv_risk = abs(float(crv_p[i]) - 50.0) * 2.0  # type: ignore[arg-type]
            curve_stress.append(0.45 * float(lvl_p[i]) + 0.45 * slp_risk + 0.10 * crv_risk)  # type: ignore[arg-type]
        else:
            curve_stress.append(None)

    stress_pct = _rolling_percentrank(curve_stress, 756, 60)
    liq_gap = [(ib[i] - pr[i]) if (_is_num(ib[i]) and _is_num(pr[i])) else None for i in range(n)]
    liq_p = _rolling_percentrank(liq_gap, 756, 60)

    last = n - 1
    lp, sp = lvl_p[last], slp_p[last]
    sl_val = slope[last]
    lvl_reg = "NA" if not _is_num(lp) else ("CAO" if lp >= 80 else ("THẤP" if lp <= 20 else "VỪA"))
    slp_reg = "NA" if not _is_num(sp) else ("ĐẢO NGƯỢC" if (sl_val is not None and sl_val <= 0) else ("DỐC CAO" if sp >= 80 else ("DỐC THẤP" if sp <= 20 else "DỐC BÌNH THƯỜNG")))

    if lvl_reg == "CAO" and slp_reg not in {"DỐC CAO", "NA"}:
        yc_code, yc_label = "YC4", "Mức cao + không dốc/đảo ngược"
    elif lvl_reg == "CAO" and slp_reg == "DỐC CAO":
        yc_code, yc_label = "YC3", "Mức cao + dốc"
    elif lvl_reg == "THẤP" and slp_reg == "DỐC CAO":
        yc_code, yc_label = "YC2", "Mức thấp + dốc"
    elif lvl_reg == "THẤP":
        yc_code, yc_label = "YC1", "Trạng thái hạ nhiệt mức thấp"
    else:
        yc_code, yc_label = "YC0", "Trung tính/Hỗn hợp"

    z_tenors = [_last_robust_z(arr, 756, 3.0, 60) for arr in (y1, y2, y3, y5, y7, y10)]
    z_valid = [float(z) for z in z_tenors if _is_num(z)]
    structure_state = "NA"
    if len(z_valid) >= 4:
        zm = statistics.mean(z_valid)
        disp = math.sqrt(sum((z - zm) ** 2 for z in z_valid) / len(z_valid))
        structure_state = "NHẤT QUÁN" if disp < 0.30 else ("PHÂN TÁN" if disp > 0.70 else "HỖN HỢP")

    st_pct_now = stress_pct[last]
    stress_state = "NA" if not _is_num(st_pct_now) else ("HIGH" if st_pct_now >= 75 else ("LOW" if st_pct_now <= 25 else "MID"))
    liq_p_now = liq_p[last]
    liq_state = "NA" if not _is_num(liq_p_now) else ("CĂNG" if liq_p_now >= 75 else ("DỄ" if liq_p_now <= 25 else "BÌNH THƯỜNG"))

    # Weekly state aggregation for Tactical 1W & Strategic 4W
    weekly_pts: list[tuple[str, str, float]] = []
    seen_weeks: set[str] = set()
    for i in range(n - 1, -1, -1):
        wk = datetime.fromisoformat(dates[i]).strftime("%G-W%V")
        if wk not in seen_weeks and _is_num(stress_pct[i]) and _is_num(vni[i]) and vni[i] > 0:
            seen_weeks.add(wk)
            st = "HIGH" if stress_pct[i] >= 75 else ("LOW" if stress_pct[i] <= 25 else "MID")  # type: ignore[operator]
            weekly_pts.append((wk, st, float(vni[i])))
    weekly_pts.reverse()

    def _horizon_wk(step_wk: int) -> dict[str, Any]:
        c_rets, o_rets = [], []
        for idx in range(step_wk, len(weekly_pts)):
            _, st_entry, c_entry = weekly_pts[idx - step_wk]
            _, _, c_end = weekly_pts[idx]
            ret = math.log(c_end / c_entry)
            (c_rets if st_entry == stress_state else o_rets).append(ret)
        eff = _welch_effect(c_rets, o_rets)
        hit = (100.0 * sum(1 for r in c_rets if r > 0) / len(c_rets)) if c_rets else None
        return {
            "n": eff["n_reg"],
            "mean_pct": _round_opt((math.exp(eff["c_mean"]) - 1.0) * 100.0 if eff["c_mean"] is not None else None),
            "diff_vs_other_pct": _round_opt((math.exp(eff["effect"]) - 1.0) * 100.0 if eff["effect"] is not None else None),
            "hit_rate_pct": _round_opt(hit, 1),
            "t_stat": _round_opt(eff["t_stat"]),
        }

    return {
        "id": "yield_curve_lab_v230",
        "title": "VN YieldCurveLab 2.3.0 VI",
        "subtitle": "Đường cong lợi suất TPCP 1Y–10Y & Chiến thuật 1W/4W",
        "as_of": dates[last],
        "tenors": {
            "1Y": _round_opt(y1[last], 3),
            "2Y": _round_opt(y2[last], 3),
            "3Y": _round_opt(y3[last], 3),
            "5Y": _round_opt(y5[last], 3),
            "7Y": _round_opt(y7[last], 3),
            "10Y": _round_opt(y10[last], 3),
        },
        "level": _round_opt(level[last], 3),
        "slope_10y_2y": _round_opt(sl_val, 3),
        "curvature": _round_opt(curv[last], 3),
        "stress_pct": _round_opt(st_pct_now, 1),
        "stress_state": stress_state,
        "yc_code": yc_code,
        "yc_label": yc_label,
        "structure_state": structure_state,
        "liquidity_state": liq_state,
        "tactical_1w": _horizon_wk(1),
        "strategic_4w": _horizon_wk(4),
    }


# ---------------------------------------------------------------------------
# 4) Ban do chi so VN v3.1.3e (Hysteresis, Path MAE/MFE/MDD, Matrix, Sectors)
# ---------------------------------------------------------------------------

def run_index_map_v313e(aligned: dict[str, Any]) -> dict[str, Any]:
    dates: list[str] = aligned["dates"]
    n = len(dates)
    s = aligned["series"]
    if n < 60:
        return {"id": "index_map_v313e", "title": "Bản đồ chỉ số VN v3.1.3e", "status": "INSUFFICIENT_DATA"}

    policy, b2, b10, us10, ib = s["vnintr"], s["vn02y"], s["vn10y"], s["us10y"], s["vninbr"]
    liq = [(ib[i] - policy[i]) if (_is_num(ib[i]) and _is_num(policy[i])) else None for i in range(n)]
    crv = [(b10[i] - b2[i]) if (_is_num(b10[i]) and _is_num(b2[i])) else None for i in range(n)]
    ext = [(b10[i] - us10[i]) if (_is_num(b10[i]) and _is_num(us10[i])) else None for i in range(n)]
    lng = [(b10[i] - policy[i]) if (_is_num(b10[i]) and _is_num(policy[i])) else None for i in range(n)]

    def _compute_hysteresis(lb: int) -> tuple[list[float | None], list[int | None]]:
        s1 = _rolling_percentrank(liq, lb, 60)
        s2 = [100.0 - v if _is_num(v) else None for v in _rolling_percentrank(crv, lb, 60)]
        s3 = [100.0 - v if _is_num(v) else None for v in _rolling_percentrank(ext, lb, 60)]
        s4 = [100.0 - v if _is_num(v) else None for v in _rolling_percentrank(lng, lb, 60)]
        raw = [_wavg([(s1[i], 0.35), (s2[i], 0.30), (s3[i], 0.20), (s4[i], 0.15)]) for i in range(n)]
        sm = _ema_series(raw, 5)
        b_list: list[int | None] = []
        cur_b: int | None = None
        for v in sm:
            if not _is_num(v):
                b_list.append(None)
                continue
            fv = float(v)
            if cur_b is None:
                cur_b = _bucket_from_risk(fv)
            else:
                while cur_b < 4 and fv >= (cur_b + 1) * 20.0 + 3.0:
                    cur_b += 1
                while cur_b > 0 and fv < cur_b * 20.0 - 3.0:
                    cur_b -= 1
            b_list.append(cur_b)
        return sm, b_list

    risk_756, b_756 = _compute_hysteresis(756)
    risk_504, b_504 = _compute_hysteresis(504)
    risk_1260, b_1260 = _compute_hysteresis(1260)

    last = n - 1
    b_now = b_756[last]
    spec_buckets = [b_504[last], b_756[last], b_1260[last]]
    spec_text = "/".join(f"B{b}" if b is not None else "--" for b in spec_buckets)
    spec_agree = len({b for b in spec_buckets if b is not None})
    spec_agreement = 3 if (spec_agree == 1 and all(b is not None for b in spec_buckets)) else (2 if spec_agree == 2 else 1)

    # Dominant pillar (only needed at last observation)
    s_liq_now = _last_percentrank(liq, 756, 60)
    v_crv = _last_percentrank(crv, 756, 60)
    v_ext = _last_percentrank(ext, 756, 60)
    v_lng = _last_percentrank(lng, 756, 60)
    s_crv_now = (100.0 - v_crv) if _is_num(v_crv) else None
    s_ext_now = (100.0 - v_ext) if _is_num(v_ext) else None
    s_lng_now = (100.0 - v_lng) if _is_num(v_lng) else None
    pillars = [
        ("Thanh khoản", s_liq_now),
        ("Đường cong", s_crv_now),
        ("Quốc tế", s_ext_now),
        ("Dài hạn–Điều hành", s_lng_now),
    ]
    valid_p = [(nm, float(sc)) for nm, sc in pillars if _is_num(sc)]
    dom_name, dom_score = max(valid_p, key=lambda x: x[1]) if valid_p else ("N/A", None)
    breadth60 = sum(1 for _, sc in valid_p if sc >= 60.0)
    breadth80 = sum(1 for _, sc in valid_p if sc >= 80.0)
    disp = statistics.stdev(sc for _, sc in valid_p) if len(valid_p) > 1 else 0.0
    consensus_state = (
        "CĂNG THẲNG DIỆN RỘNG" if breadth80 >= 2 else
        "RỦI RO DIỆN RỘNG" if breadth60 >= 3 else
        "PHÂN KỲ" if disp >= 25.0 else
        "CÂN BẰNG"
    )

    # Path outcomes (20D) for VNINDEX in current hysteresis bucket
    vni = aligned["idx_close"]["VNINDEX"]
    vni_h = aligned["idx_high"]["VNINDEX"]
    vni_l = aligned["idx_low"]["VNINDEX"]
    rets20, maes, mfes, mdds = [], [], [], []
    for i in range(20, n, 20):
        e = i - 20
        if b_756[e] == b_now and _is_num(vni[i]) and _is_num(vni[e]) and vni[e] > 0:
            c_e = float(vni[e])
            r = _clamp(float(vni[i]) / c_e - 1.0, -0.60, 0.80)
            rets20.append(r)
            lows = [float(vni_l[j]) for j in range(e + 1, i + 1) if _is_num(vni_l[j])]
            highs = [float(vni_h[j]) for j in range(e + 1, i + 1) if _is_num(vni_h[j])]
            maes.append(min(lows) / c_e - 1.0 if lows else 0.0)
            mfes.append(max(highs) / c_e - 1.0 if highs else 0.0)
            peak = c_e
            mdd = 0.0
            for j in range(e, i + 1):
                if _is_num(vni[j]) and vni[j] > 0:
                    peak = max(peak, float(vni[j]))
                    mdd = min(mdd, float(vni[j]) / peak - 1.0)
            mdds.append(mdd)

    # 5x5 transition probabilities from current bucket
    trans_counts = [0] * 5
    trans_rets: list[list[float]] = [[] for _ in range(5)]
    for i in range(20, n, 20):
        e = i - 20
        if b_756[e] == b_now and b_756[i] is not None and _is_num(vni[i]) and _is_num(vni[e]) and vni[e] > 0:
            dest = b_756[i]
            assert dest is not None
            trans_counts[dest] += 1
            trans_rets[dest].append(float(vni[i]) / float(vni[e]) - 1.0)
    total_trans = sum(trans_counts)
    transitions = []
    for dest in range(5):
        cnt = trans_counts[dest]
        prob = (100.0 * cnt / total_trans) if total_trans > 0 else None
        lo_ci, hi_ci = _wilson_ci(cnt, total_trans)
        transitions.append({
            "to_bucket": f"B{dest}",
            "count": cnt,
            "prob_pct": _round_opt(prob, 1),
            "ci_low_pct": _round_opt(lo_ci * 100.0 if lo_ci is not None else None, 1),
            "ci_high_pct": _round_opt(hi_ci * 100.0 if hi_ci is not None else None, 1),
            "mean_ret_pct": _round_opt(statistics.mean(trans_rets[dest]) * 100.0 if trans_rets[dest] else None),
        })

    # Bonferroni-11 sector arithmetic relative return in current hysteresis bucket
    sector_table = []
    for sym in SECTOR_INDICES:
        cls_s = aligned["idx_close"][sym]
        rrs = []
        for i in range(20, n, 20):
            e = i - 20
            if b_756[e] == b_now and _is_num(cls_s[i]) and _is_num(cls_s[e]) and _is_num(vni[i]) and _is_num(vni[e]) and cls_s[e] > 0 and vni[e] > 0:
                rs = _clamp(float(cls_s[i]) / float(cls_s[e]) - 1.0, -0.60, 0.80)
                rb = _clamp(float(vni[i]) / float(vni[e]) - 1.0, -0.60, 0.80)
                if 1.0 + rb != 0:
                    rrs.append((1.0 + rs) / (1.0 + rb) - 1.0)
        nn = len(rrs)
        mu = statistics.mean(rrs) if nn else None
        se = (statistics.stdev(rrs) / math.sqrt(nn)) if nn > 1 else None
        z_stat = (mu / se) if (mu is not None and se and se > 0) else None
        ev_lbl = "THIẾU MẪU"
        if nn >= 12 and mu is not None and z_stat is not None:
            stat_sig = abs(z_stat) >= Z_BONFERRONI_11
            econ_sig = abs(mu) >= 0.01
            ev_lbl = "BỀN VỮNG" if (stat_sig and econ_sig) else ("CHỈ THỐNG KÊ" if stat_sig else ("CHỈ KINH TẾ" if econ_sig else "YẾU"))
        sector_table.append({
            "symbol": sym,
            "name_vi": SECTOR_META.get(sym, sym),
            "n": nn,
            "mean_rr_pct": _round_opt(mu * 100.0 if mu is not None else None),
            "z_stat": _round_opt(z_stat),
            "evidence": ev_lbl,
        })
    sector_table.sort(key=lambda x: x["mean_rr_pct"] if x["mean_rr_pct"] is not None else -999.0, reverse=True)

    return {
        "id": "index_map_v313e",
        "title": "Bản đồ chỉ số VN v3.1.3e",
        "subtitle": "Chế độ Hysteresis B0–B4, Path Risk & Ma trận chuyển đổi",
        "as_of": dates[last],
        "risk_pct": _round_opt(risk_756[last], 1),
        "bucket": b_now,
        "bucket_label": _bucket_label_vi(b_now),
        "dominant_pillar": dom_name,
        "dominant_score": _round_opt(dom_score, 1),
        "consensus_state": consensus_state,
        "spec_buckets": spec_text,
        "spec_agreement": spec_agreement,
        "vni_path_20d": {
            "n": len(rets20),
            "mean_ret_pct": _round_opt(statistics.mean(rets20) * 100.0 if rets20 else None),
            "win_rate_pct": _round_opt(100.0 * sum(1 for r in rets20 if r > 0) / len(rets20) if rets20 else None, 1),
            "avg_mae_pct": _round_opt(statistics.mean(maes) * 100.0 if maes else None),
            "avg_mfe_pct": _round_opt(statistics.mean(mfes) * 100.0 if mfes else None),
            "avg_close_mdd_pct": _round_opt(statistics.mean(mdds) * 100.0 if mdds else None),
        },
        "transitions_from_current": transitions,
        "sector_bonferroni": sector_table,
    }


# ---------------------------------------------------------------------------
# 5) Macro TP VN v8.2.2 (Bond Transmission P1–P6)
# ---------------------------------------------------------------------------

def _ols_oos_channel(
    x: list[float | None],
    y: list[float | None],
    expected_sign: int,
    train_win: int = 180,
    select_win: int = 60,
    hold_win: int = 60,
) -> dict[str, Any]:
    """Run rolling 1-step OOS lag-selected OLS when sufficient observations exist."""
    pairs = [(xi, yi) for xi, yi in zip(x, y) if _is_num(xi) and _is_num(yi)]
    needed = train_win + select_win + hold_win + 10
    if len(pairs) < needed:
        return {"enough_history": False, "observations": len(pairs), "needed": needed}

    xv = [float(a) for a, _ in pairs]
    yv = [float(b) for _, b in pairs]
    m = len(xv)
    best_cand: dict[str, Any] | None = None

    for lag in (0, 1, 3, 5):
        preds: list[float | None] = [None] * m
        resids: list[float | None] = [None] * m
        betas: list[float | None] = [None] * m
        # O(m) prefix-sum rolling OLS
        px = [0.0] * (m + 1)
        px2 = [0.0] * (m + 1)
        py = [0.0] * (m + 1)
        pxy = [0.0] * (m + 1)
        for k in range(m):
            xk = xv[k - lag] if k >= lag else 0.0
            yk = yv[k]
            px[k + 1] = px[k] + xk
            px2[k + 1] = px2[k] + xk * xk
            py[k + 1] = py[k] + yk
            pxy[k + 1] = pxy[k] + xk * yk
        for t in range(train_win + lag + 1, m):
            lo = t - train_win
            sx = px[t] - px[lo]
            sx2 = px2[t] - px2[lo]
            sy = py[t] - py[lo]
            sxy = pxy[t] - pxy[lo]
            mx = sx / train_win
            my = sy / train_win
            var_x = sx2 - sx * mx
            cov_xy = sxy - sx * my
            beta = cov_xy / var_x if var_x > 1e-12 else 0.0
            alpha = my - beta * mx
            p = alpha + beta * xv[t - lag]
            preds[t] = p
            resids[t] = yv[t] - p
            betas[t] = beta

        def _eval_slice(end_idx: int, win: int) -> tuple[float | None, float | None, float | None]:
            start_idx = end_idx - win
            sl_r = [resids[k] for k in range(start_idx, end_idx) if _is_num(resids[k])]
            sl_y = [yv[k] for k in range(start_idx, end_idx) if _is_num(resids[k])]
            sl_p = [preds[k] for k in range(start_idx, end_idx) if _is_num(resids[k])]
            if len(sl_r) < 20:
                return None, None, None
            mse_m = statistics.mean(r * r for r in sl_r)
            mse_z = statistics.mean(v * v for v in sl_y)
            oos_r2 = (1.0 - mse_m / mse_z) if mse_z > 1e-12 else None
            hits = sum(1 for p, v in zip(sl_p, sl_y) if (p > 0 and v > 0) or (p < 0 and v < 0))
            hit = 100.0 * hits / len(sl_y)
            up_share = sum(1 for v in sl_y if v > 0) / len(sl_y)
            naive = 100.0 * max(up_share, 1.0 - up_share)
            return oos_r2, hit, hit - naive

        sel_r2, _, sel_dir = _eval_slice(m - hold_win, select_win)
        hld_r2, hld_hit, hld_dir = _eval_slice(m, hold_win)
        beta_now = betas[-1]
        sign_ok = (beta_now is not None) and (expected_sign == 0 or beta_now * expected_sign > 0)
        sel_score = 50.0 + 50.0 * _clamp((sel_r2 or -0.1) / 0.1, -1.0, 1.0) + 0.2 * (sel_dir or 0.0) + (10.0 if sign_ok else 0.0) - 3.0 * lag
        if best_cand is None or sel_score > best_cand["sel_score"]:
            best_cand = {
                "enough_history": True,
                "observations": m,
                "lag": lag,
                "beta": beta_now,
                "sel_score": sel_score,
                "select_oos_r2": sel_r2,
                "hold_oos_r2": hld_r2,
                "hold_hit": hld_hit,
                "hold_dir_skill": hld_dir,
                "sign_ok": sign_ok,
            }
    assert best_cand is not None
    return best_cand


def run_macro_tp_v822(inputs: dict[str, Any], aligned: dict[str, Any]) -> dict[str, Any]:
    s = aligned["series"]
    n = len(aligned["dates"])
    tv_bonds = inputs.get("tv_bonds") or {}
    tv_glob = inputs.get("tv_global") or {}
    if n < 30:
        return {"id": "macro_tp_v822", "title": "Macro TP VN v8.2.2", "status": "INSUFFICIENT_DATA"}

    def _bp_chg(arr: list[float | None]) -> list[float | None]:
        raw = [((arr[i] - arr[i - 1]) * 100.0) if (i > 0 and _is_num(arr[i]) and _is_num(arr[i - 1])) else None for i in range(n)]
        return _ema_series(raw, 3)

    def _pct_chg(arr: list[float | None], sign: float = 1.0) -> list[float | None]:
        raw = [(sign * (arr[i] / arr[i - 1] - 1.0) * 100.0) if (i > 0 and _is_num(arr[i]) and _is_num(arr[i - 1]) and arr[i - 1] != 0) else None for i in range(n)]
        return _ema_series(raw, 3)

    def _z_to_score(z: float | None) -> float | None:
        return _clamp(50.0 + (100.0 / 6.0) * float(z), 0.0, 100.0) if _is_num(z) else None

    d_vn10 = _bp_chg(s["vn10y"])
    d_us10 = _bp_chg(s["us10y"])
    d_us02 = _bp_chg(s["us02y"])
    d_ib = _bp_chg(s["vninbr"])
    d_fx = _pct_chg(s["usdvnd"])
    d_dxy = _pct_chg(s["dxy"])
    d_vix = _pct_chg(s["vix"])
    d_yen = _pct_chg(s["usdjpy"], sign=-1.0)

    z_vn10 = _rolling_robust_z(d_vn10, 252, 3.0, 30)
    z_us10 = _rolling_robust_z(d_us10, 252, 3.0, 30)
    z_us02 = _rolling_robust_z(d_us02, 252, 3.0, 30)
    z_ib = _rolling_robust_z(d_ib, 252, 3.0, 30)
    z_fx = _rolling_robust_z(d_fx, 252, 3.0, 30)
    z_dxy = _rolling_robust_z(d_dxy, 252, 3.0, 30)
    z_vix = _rolling_robust_z(d_vix, 252, 3.0, 30)
    z_yen = _rolling_robust_z(d_yen, 252, 3.0, 30)

    # Snapshot Perf.W helper when multi-year series for JP/DE/GB are still accumulating
    def _snap_pressure(sym_list: list[tuple[str, dict[str, Any], float]]) -> float | None:
        vals = []
        for sym, mp, mult in sym_list:
            pw = (mp.get(sym) or {}).get("Perf.W")
            if _is_num(pw):
                vals.append(_clamp(50.0 + float(pw) * mult, 0.0, 100.0))
        return statistics.mean(vals) if vals else None

    last = n - 1
    z_vn10_now = z_vn10[last]
    target_p = _z_to_score(z_vn10_now)

    # Build 6 channels
    channels_cfg = [
        ("P1", "BOJ / JGB → VN10Y", d_us10 if not any(_is_num(v) for v in s["jp10y"]) else _bp_chg(s["jp10y"]),
         _snap_pressure([("TVC:JP10Y", tv_bonds, 3.5), ("TVC:VN10Y", tv_bonds, 4.0)]), 1),
        ("P2", "Đầu dài toàn cầu → VN10Y", z_us10,
         _wavg([(_z_to_score(z_us10[last]), 0.45), (_snap_pressure([("TVC:DE10Y", tv_bonds, 3.5), ("TVC:GB10Y", tv_bonds, 3.5), ("TVC:AU10Y", tv_bonds, 3.5)]), 0.35), (target_p, 0.20)]), 1),
        ("P3", "Mức & đường cong toàn cầu→VN10Y", [(_wavg([(z_us10[i], 0.5), (z_us02[i], 0.5)])) for i in range(n)],
         _wavg([(_z_to_score(_wavg([(z_us10[last], 0.5), (z_us02[last], 0.5)])), 0.65), (target_p, 0.35)]), 1),
        ("P4", "Yen carry stress → VN10Y", [(_wavg([(z_yen[i], 0.5), (z_vix[i], 0.5)])) for i in range(n)],
         _wavg([(_z_to_score(_wavg([(z_yen[last], 0.5), (z_vix[last], 0.5)])), 0.65), (target_p, 0.35)]), 1),
        ("P5", "FX & thanh khoản→VN10Y", [(_wavg([(z_fx[i], 0.5), (z_ib[i], 0.5)])) for i in range(n)],
         _wavg([(_z_to_score(_wavg([(z_fx[last], 0.5), (z_ib[last], 0.5)])), 0.65), (target_p, 0.35)]), 1),
        ("P6", "Chuỗi Toàn cầu→FX→IB→VN10Y", [(_wavg([(z_us02[i], 0.34), (z_dxy[i], 0.33), (z_fx[i], 0.33)])) for i in range(n)],
         _wavg([(_z_to_score(_wavg([(z_us02[last], 0.34), (z_dxy[last], 0.33), (z_fx[last], 0.33)])), 0.65), (target_p, 0.35)]), 1),
    ]

    channels_out: list[dict[str, Any]] = []
    for cid, cname, drv_series, obs_snap, exp_sign in channels_cfg:
        # For P1, if JP10Y history has < 100 obs, mark as waiting OOS accumulation
        is_p1_short = cid == "P1" and sum(1 for v in s["jp10y"] if _is_num(v)) < 100
        oos = {"enough_history": False, "observations": sum(1 for v in s["jp10y"] if _is_num(v)), "needed": 310} if is_p1_short else _ols_oos_channel(drv_series, d_vn10, exp_sign)
        if oos.get("enough_history"):
            strict = (oos.get("hold_oos_r2") or -1) > 0.0 and (oos.get("hold_dir_skill") or -99) > 0.0 and bool(oos.get("sign_ok"))
            watch = (oos.get("hold_oos_r2") or -1) > -0.05 and bool(oos.get("sign_ok"))
            state = "ĐẠT" if strict else ("THEO DÕI" if watch else "KHÔNG ĐẠT")
        else:
            state = "TÍCH LŨY MẪU"
        obs_val = obs_snap if obs_snap is not None else _snap_pressure([("TVC:VN10Y", tv_bonds, 5.0)])
        channels_out.append({
            "id": cid,
            "name": cname,
            "observed_pressure": _round_opt(obs_val, 1),
            "state": state,
            "observations": oos.get("observations", 0),
            "lag": oos.get("lag"),
            "oos_r2": _round_opt(oos.get("hold_oos_r2"), 3),
            "dir_skill": _round_opt(oos.get("hold_dir_skill"), 1),
        })

    obs_vals = sorted(c["observed_pressure"] for c in channels_out[:5] if _is_num(c["observed_pressure"]))
    sys_obs = statistics.mean(obs_vals[1:-1]) if len(obs_vals) == 5 else (statistics.mean(obs_vals) if obs_vals else None)
    valid_cnt = sum(1 for c in channels_out[:5] if c["state"] == "ĐẠT")
    watch_cnt = sum(1 for c in channels_out[:5] if c["state"] == "THEO DÕI")
    sys_state = "ĐẠT" if valid_cnt >= 2 else ("THEO DÕI" if (valid_cnt == 1 or watch_cnt >= 2) else "CHỜ XÁC NHẬN OOS")

    return {
        "id": "macro_tp_v822",
        "title": "Macro TP VN v8.2.2",
        "subtitle": "Truyền dẫn trái phiếu VN10Y qua 6 kênh P1–P6",
        "as_of": aligned["dates"][last],
        "system_observed": _round_opt(sys_obs, 1),
        "system_state": sys_state,
        "vn10y_now": _round_opt(s["vn10y"][last], 3),
        "us10y_now": _round_opt(s["us10y"][last], 3),
        "dxy_now": _round_opt(s["dxy"][last], 2),
        "vix_now": _round_opt(s["vix"][last], 2),
        "channels": channels_out,
    }


# ---------------------------------------------------------------------------
# 6 & 7) VN ValModel Lab v2.3a + VN FinVal v2.1 (Stock Valuation & Macro Filter)
# ---------------------------------------------------------------------------

def _map_stock_to_hose_sector(sector: str | None, industry: str | None, ticker: str = "") -> str:
    tk = ticker.upper()
    if tk in {"PLX", "PVD", "PVS", "BSR"}:
        return "VNENE"
    if tk in {"FRT"}:
        return "VNCOND"
    sec = (sector or "").lower()
    ind = (industry or "").lower()
    if "real estate" in ind or "reit" in ind or "homebuilding" in ind:
        return "VNREAL"
    if "bank" in ind or "capital market" in ind or "insurance" in ind or "financial" in ind or sec == "finance":
        return "VNFIN"
    if "non-energy" in sec or "steel" in ind or "metal" in ind or "chemical" in ind or "process industries" in sec:
        return "VNMAT"
    if "technology services" in sec or "software" in ind or "it service" in ind or "telecom" in ind:
        return "VNIT"
    if "health" in sec or "pharma" in ind or "medical" in ind:
        return "VNHEAL"
    if "utilities" in sec or "electric" in ind or "power generation" in ind or "water" in ind:
        return "VNUTI"
    if "energy" in sec or "oil" in ind or "coal" in ind:
        return "VNENE"
    if "consumer non-durables" in sec or "food" in ind or "beverage" in ind or "tobacco" in ind or "household" in ind:
        return "VNCONS"
    if "retail" in sec or "consumer" in sec or "electronics distributors" in ind or "apparel" in ind or "hotel" in ind or "restaurant" in ind:
        return "VNCOND"
    return "VNIND"


def run_equity_valuation_filter(
    inputs: dict[str, Any],
    macro_v7: dict[str, Any],
    index_map: dict[str, Any],
) -> dict[str, Any]:
    stocks = inputs.get("hose_stocks") or []
    stock_bars = inputs.get("stock_bars") or {}

    v7_sec_map = {s["symbol"]: s for s in (macro_v7.get("sectors") or [])}
    im_sec_map = {s["symbol"]: s for s in (index_map.get("sector_bonferroni") or [])}

    # Compute sector peer medians for PE / PB / PS
    mapped_rows: list[tuple[dict[str, Any], str]] = []
    sec_pe: dict[str, list[float]] = {}
    sec_pb: dict[str, list[float]] = {}
    sec_ps: dict[str, list[float]] = {}

    for st in stocks:
        hose_sec = _map_stock_to_hose_sector(st.get("sector"), st.get("industry"), str(st.get("name") or ""))
        mapped_rows.append((st, hose_sec))
        pe = st.get("price_earnings_ttm")
        pb = st.get("price_book_fq")
        ps = st.get("price_sales_ratio")
        if _is_num(pe) and 0 < float(pe) < 200:
            sec_pe.setdefault(hose_sec, []).append(float(pe))
        if _is_num(pb) and 0 < float(pb) < 50:
            sec_pb.setdefault(hose_sec, []).append(float(pb))
        if _is_num(ps) and 0 < float(ps) < 50:
            sec_ps.setdefault(hose_sec, []).append(float(ps))

    all_pe = [v for arr in sec_pe.values() for v in arr]
    all_pb = [v for arr in sec_pb.values() for v in arr]
    all_ps = [v for arr in sec_ps.values() for v in arr]
    med_all_pe = statistics.median(all_pe) if all_pe else None
    med_all_pb = statistics.median(all_pb) if all_pb else None
    med_all_ps = statistics.median(all_ps) if all_ps else None

    results: list[dict[str, Any]] = []
    for st, hose_sec in mapped_rows:
        ticker = str(st.get("name") or "")
        close = st.get("close")
        if not ticker or not _is_num(close):
            continue
        fclose = float(close)

        pe = float(st["price_earnings_ttm"]) if _is_num(st.get("price_earnings_ttm")) and float(st["price_earnings_ttm"]) > 0 else None
        pb = float(st["price_book_fq"]) if _is_num(st.get("price_book_fq")) and float(st["price_book_fq"]) > 0 else None
        ps = float(st["price_sales_ratio"]) if _is_num(st.get("price_sales_ratio")) and float(st["price_sales_ratio"]) > 0 else None
        eps = st.get("earnings_per_share_diluted_ttm")
        bvps = st.get("book_value_per_share_fq")
        rev_tot = st.get("total_revenue_ttm")
        shares = st.get("total_shares_outstanding_current")
        rev_ps = (float(rev_tot) / float(shares)) if (_is_num(rev_tot) and _is_num(shares) and float(shares) > 0) else None

        pe_med = statistics.median(sec_pe.get(hose_sec, [])) if len(sec_pe.get(hose_sec, [])) >= 3 else med_all_pe
        pb_med = statistics.median(sec_pb.get(hose_sec, [])) if len(sec_pb.get(hose_sec, [])) >= 3 else med_all_pb
        ps_med = statistics.median(sec_ps.get(hose_sec, [])) if len(sec_ps.get(hose_sec, [])) >= 3 else med_all_ps

        pe_imp = (float(eps) * pe_med) if (_is_num(eps) and float(eps) > 0 and pe_med) else None
        pb_imp = (float(bvps) * pb_med) if (_is_num(bvps) and float(bvps) > 0 and pb_med) else None
        ps_imp = (rev_ps * ps_med) if (rev_ps and rev_ps > 0 and ps_med) else None

        imps = [v for v in (pe_imp, pb_imp, ps_imp) if _is_num(v)]
        core_avg = statistics.mean(imps) if len(imps) >= 2 else (imps[0] if imps else None)
        core_disp = None
        if len(imps) >= 2 and core_avg and core_avg > 0:
            core_disp = (statistics.pstdev(imps) / core_avg) * 100.0
        consensus = "HIGH" if (core_disp is not None and core_disp <= 10.0) else ("MED" if (core_disp is not None and core_disp <= 25.0) else ("LOW" if core_disp is not None else "N/A"))

        # 5Y price band placement (VN ValModel Lab P25/P50/P75 + VN FinVal 5Y average deviation)
        bars = stock_bars.get(ticker) or []
        closes = [float(b["close"]) for b in bars if _is_num(b.get("close"))]
        band_pos = "N/A"
        p25 = p50 = p75 = price_avg5 = price_dev5 = None
        if len(closes) >= 60:
            s_cls = sorted(closes)
            p25 = s_cls[int(0.25 * (len(s_cls) - 1))]
            p50 = s_cls[int(0.50 * (len(s_cls) - 1))]
            p75 = s_cls[int(0.75 * (len(s_cls) - 1))]
            price_avg5 = statistics.mean(closes)
        else:
            cached_band = (inputs.get("stock_bands") or {}).get(ticker) or {}
            if _is_num(cached_band.get("p25")) and _is_num(cached_band.get("p50")) and _is_num(cached_band.get("p75")):
                p25 = float(cached_band["p25"])
                p50 = float(cached_band["p50"])
                p75 = float(cached_band["p75"])
                price_avg5 = float(cached_band["avg5"]) if _is_num(cached_band.get("avg5")) else None
        if p25 is not None and p50 is not None and p75 is not None:
            price_dev5 = ((fclose - price_avg5) / price_avg5 * 100.0) if (price_avg5 and price_avg5 > 0) else None
            band_pos = "DUOI P25" if fclose < p25 else ("P25-P50" if fclose <= p50 else ("P50-P75" if fclose <= p75 else "TREN P75"))

        roe = st.get("return_on_equity")
        roa = st.get("return_on_assets")
        roic = st.get("return_on_invested_capital")
        gm = st.get("gross_margin")
        nm = st.get("net_margin")
        de = st.get("debt_to_equity")
        cr = st.get("current_ratio")
        fcf = st.get("free_cash_flow_ttm")
        rev_g = st.get("total_revenue_yoy_growth_ttm")
        eps_g = st.get("earnings_per_share_diluted_yoy_growth_ttm")

        sec_info = v7_sec_map.get(hose_sec) or {}
        sec_side = sec_info.get("side") or "TRUNG TÍNH"
        sec_rr = sec_info.get("shrink_rr_pct")
        im_info = im_sec_map.get(hose_sec) or {}

        # Composite filter scoring (purely descriptive combination of macro-sector + valuation + quality)
        score = 50.0
        if "DẪN ĐẦU" in sec_side:
            score += 18.0
        elif "TỤT HẬU" in sec_side:
            score -= 14.0
        if band_pos in {"DUOI P25", "P25-P50"}:
            score += 12.0
        elif band_pos == "TREN P75":
            score -= 8.0
        if pe and pe_med:
            score += 10.0 if pe <= pe_med else -6.0
        if pb and pb_med:
            score += 6.0 if pb <= pb_med else -4.0
        if _is_num(roe) and float(roe) >= 15.0:
            score += 10.0
        elif _is_num(roe) and float(roe) < 8.0:
            score -= 8.0
        if _is_num(fcf) and float(fcf) > 0:
            score += 6.0
        if _is_num(de) and float(de) > 2.5 and hose_sec != "VNFIN":
            score -= 8.0
        score = _clamp(score, 0.0, 100.0)

        if score >= 72:
            filter_tag = "ƯU TIÊN CAO (Vĩ mô + Định giá)"
        elif score >= 58:
            filter_tag = "ĐỊNH GIÁ / CƠ BẢN KHÁ"
        elif score >= 44:
            filter_tag = "THEO DÕI"
        else:
            filter_tag = "THẬN TRỌNG"

        results.append({
            "ticker": ticker,
            "company": st.get("description") or ticker,
            "hose_sector": hose_sec,
            "hose_sector_vi": SECTOR_META.get(hose_sec, hose_sec),
            "sector_macro_side": sec_side,
            "sector_shrink_rr_pct": sec_rr,
            "sector_bonferroni": im_info.get("evidence"),
            "close": round(fclose, 2),
            "change_1d_pct": _round_opt(st.get("change"), 2),
            "perf_1m_pct": _round_opt(st.get("Perf.1M"), 2),
            "perf_3m_pct": _round_opt(st.get("Perf.3M"), 2),
            "market_cap_t_vnd": _round_opt(float(st["market_cap_basic"]) / 1e12, 2) if _is_num(st.get("market_cap_basic")) else None,
            "pe": _round_opt(pe, 2),
            "pb": _round_opt(pb, 2),
            "ps": _round_opt(ps, 2),
            "sector_med_pe": _round_opt(pe_med, 2),
            "sector_med_pb": _round_opt(pb_med, 2),
            "eps_ttm": _round_opt(eps, 1),
            "bvps_fq": _round_opt(bvps, 1),
            "implied_core_avg": _round_opt(core_avg, 0),
            "val_consensus": consensus,
            "band_pos": band_pos,
            "price_p25": _round_opt(p25, 0),
            "price_p50": _round_opt(p50, 0),
            "price_p75": _round_opt(p75, 0),
            "price_dev_5y_pct": _round_opt(price_dev5, 1),
            "roe_pct": _round_opt(roe, 2),
            "roa_pct": _round_opt(roa, 2),
            "roic_pct": _round_opt(roic, 2),
            "gross_margin_pct": _round_opt(gm, 2),
            "net_margin_pct": _round_opt(nm, 2),
            "debt_to_equity": _round_opt(de, 2),
            "current_ratio": _round_opt(cr, 2),
            "fcf_ttm_b_vnd": _round_opt(float(fcf) / 1e9, 1) if _is_num(fcf) else None,
            "rev_growth_yoy_pct": _round_opt(rev_g, 2),
            "eps_growth_yoy_pct": _round_opt(eps_g, 2),
            "filter_score": round(score, 1),
            "filter_tag": filter_tag,
        })

    results.sort(key=lambda r: r["filter_score"], reverse=True)
    return {
        "id": "equity_screener",
        "title": "VN ValModel Lab v2.3a & VN FinVal v2.1",
        "subtitle": "Sàng lọc định giá PE/PB/PS & Sức khỏe tài chính kết hợp Ngành Vĩ mô",
        "macro_bias": macro_v7.get("tactical_bias", "TRUNG TÍNH"),
        "stock_count": len(results),
        "stocks": results,
        "sector_medians": {
            sec: {
                "pe": _round_opt(statistics.median(sec_pe[sec]), 2) if sec_pe.get(sec) else None,
                "pb": _round_opt(statistics.median(sec_pb[sec]), 2) if sec_pb.get(sec) else None,
                "ps": _round_opt(statistics.median(sec_ps[sec]), 2) if sec_ps.get(sec) else None,
            }
            for sec in SECTOR_INDICES
        },
    }


def evaluate_pine_suite(
    *,
    now: datetime,
    vimo_cards: list[dict[str, Any]],
    vimo_history: dict[str, Any],
    inputs: dict[str, Any] | None = None,
    fetch_live: bool = True,
) -> dict[str, Any]:
    """Run all 7 Pine Script models and build the unified Pine filter payload."""
    data = inputs if inputs is not None else collect_pine_inputs(
        now=now,
        vimo_cards=vimo_cards,
        vimo_history=vimo_history,
        fetch_live=fetch_live,
    )
    aligned = _build_aligned_daily(data)
    macro_v7 = run_macro_academic_v7(aligned)
    mavn = run_mavn_v321(data, aligned, vimo_cards)
    yc_lab = run_yield_curve_lab_v230(aligned)
    index_map = run_index_map_v313e(aligned)
    macro_tp = run_macro_tp_v822(data, aligned)
    screener = run_equity_valuation_filter(data, macro_v7, index_map)

    return {
        "schema_version": "vimo.pine_signals.v1",
        "generated_at_utc": now.isoformat(),
        "as_of": aligned["dates"][-1] if aligned["dates"] else now.date().isoformat(),
        "disclaimer": (
            "Kết quả chạy mô hình chuyển đổi từ 7 Pine Script TradingView trên dữ liệu công khai "
            "(Vietcap, HNX, VBMA, US Treasury, Yahoo Finance, TradingView Scanner). "
            "Chỉ phục vụ thống kê & lọc tham khảo, không phải khuyến nghị mua/bán."
        ),
        "models": {
            "macro_academic_v7": macro_v7,
            "mavn_v321": mavn,
            "yield_curve_lab_v230": yc_lab,
            "index_map_v313e": index_map,
            "macro_tp_v822": macro_tp,
        },
        "equity_screener": screener,
    }


def format_pine_telegram_summary(pine_signals: dict[str, Any]) -> str:
    """Build a form-safe Telegram summary line (avoid &, +, bare % for curl -d)."""
    models = pine_signals.get("models") or {}
    v7 = models.get("macro_academic_v7") or {}
    mavn = models.get("mavn_v321") or {}
    yc = models.get("yield_curve_lab_v230") or {}
    tp = models.get("macro_tp_v822") or {}
    stocks = (pine_signals.get("equity_screener") or {}).get("stocks") or []
    top_stocks = [s["ticker"] for s in stocks if "ƯU TIÊN CAO" in str(s.get("filter_tag") or "")][:6]
    top_str = ", ".join(top_stocks) if top_stocks else "chua co"
    risk_txt = f"{v7.get('risk_pct')} pct" if _is_num(v7.get("risk_pct")) else "NA"
    line = (
        f"Pine TV: {v7.get('bucket_label', 'NA')} ({risk_txt}), "
        f"MAVN {mavn.get('regime_text', 'NA')}, "
        f"YieldCurve {yc.get('yc_code', 'NA')}, "
        f"TPCP {tp.get('system_state', 'NA')} ({tp.get('system_observed', 'NA')}), "
        f"Loc uu tien cao ({len([s for s in stocks if 'ƯU TIÊN CAO' in str(s.get('filter_tag') or '')])} ma): {top_str}"
    )
    return line.replace("&", "va").replace("+", " ").replace("%", " pct")
