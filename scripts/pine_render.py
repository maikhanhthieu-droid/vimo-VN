"""HTML/CSS/JS renderer for the Pine Script tab ('Bộ lọc Pine TV') in vimo-VN."""

from __future__ import annotations

import html
import json
from typing import Any


PINE_CSS = """
    .pine-panel.active { display:block; }
    .pine-banner { display:flex; flex-wrap:wrap; justify-content:space-between; gap:12px; align-items:center; padding:16px 18px; border:1px solid var(--line); border-radius:8px; background:rgba(99,102,241,.07); margin-bottom:16px; }
    .pine-banner h2 { margin:0 0 4px; font-size:20px; color:#fff; }
    .pine-banner p { margin:0; color:#cbd5e1; font-size:13px; }
    .pine-badge { display:inline-block; padding:3px 8px; border-radius:999px; font-size:11px; font-weight:700; border:1px solid var(--line); background:rgba(255,255,255,.04); color:#cbd5e1; }
    .pine-badge.good { color:#34d399; border-color:rgba(52,211,153,.35); background:rgba(52,211,153,.1); }
    .pine-badge.warn { color:#fbbf24; border-color:rgba(245,158,11,.35); background:rgba(245,158,11,.1); }
    .pine-badge.bad { color:#f87171; border-color:rgba(248,113,113,.35); background:rgba(248,113,113,.1); }
    .pine-badge.info { color:#93c5fd; border-color:rgba(96,165,250,.35); background:rgba(59,130,246,.12); }
    .pine-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:14px; margin-bottom:20px; }
    .pine-card { background:rgba(255,255,255,.035); border:1px solid var(--line); border-radius:8px; padding:16px; }
    .pine-card-head { display:flex; justify-content:space-between; gap:10px; align-items:flex-start; margin-bottom:10px; }
    .pine-card h3 { margin:2px 0 4px; font-size:15px; color:#fff; }
    .pine-sub { margin:0; color:#94a3b8; font-size:12px; }
    .pine-kv { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; margin-top:10px; }
    .pine-kv > div { background:rgba(255,255,255,.025); border:1px solid var(--line); border-radius:6px; padding:8px 10px; }
    .pine-kv span { display:block; font-size:11px; color:#94a3b8; margin-bottom:2px; }
    .pine-kv strong { font-size:14px; color:#f8fafc; }
    .pine-mini-table { width:100%; border-collapse:collapse; font-size:12px; margin-top:10px; }
    .pine-mini-table th,.pine-mini-table td { padding:6px 8px; border-bottom:1px solid var(--line); text-align:left; }
    .pine-mini-table th { color:#94a3b8; font-weight:600; background:rgba(255,255,255,.02); }
    .pine-section { margin-top:20px; background:rgba(255,255,255,.03); border:1px solid var(--line); border-radius:8px; padding:16px; }
    .pine-section-head { display:flex; flex-wrap:wrap; justify-content:space-between; gap:12px; align-items:center; margin-bottom:12px; }
    .pine-section-head h3 { margin:0; font-size:17px; color:#fff; }
    .pine-pills { display:flex; flex-wrap:wrap; gap:6px; }
    .pine-pill-btn { border:1px solid var(--line); background:rgba(255,255,255,.03); color:#cbd5e1; border-radius:999px; padding:5px 11px; font-size:12px; cursor:pointer; }
    .pine-pill-btn.active { border-color:rgba(129,140,248,.65); color:#fff; background:rgba(99,102,241,.2); }
    .pine-controls { display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:10px; margin-bottom:14px; align-items:end; }
    .pine-ctrl label { display:block; font-size:11px; color:#94a3b8; margin-bottom:4px; }
    .pine-ctrl input,.pine-ctrl select { width:100%; background:#0b0e17; color:#f8fafc; border:1px solid var(--line); border-radius:6px; padding:7px 9px; font-size:12px; }
    .pine-check { display:flex; align-items:center; gap:6px; font-size:12px; color:#cbd5e1; padding:7px 0; cursor:pointer; }
    .pine-check input { width:auto; }
    .pine-table-wrap { overflow-x:auto; border:1px solid var(--line); border-radius:8px; }
    .pine-stock-table { width:100%; border-collapse:collapse; font-size:12px; white-space:nowrap; }
    .pine-stock-table th { background:rgba(255,255,255,.04); color:#cbd5e1; font-weight:700; padding:9px 10px; cursor:pointer; user-select:none; border-bottom:1px solid var(--line); }
    .pine-stock-table th:hover { color:#fff; }
    .pine-stock-table td { padding:8px 10px; border-bottom:1px solid var(--line); color:#e2e8f0; }
    .pine-stock-table tbody tr { cursor:pointer; transition:background .15s; }
    .pine-stock-table tbody tr:hover { background:rgba(99,102,241,.09); }
    .pine-stock-detail { margin-top:12px; padding:14px; border:1px solid rgba(129,140,248,.35); border-radius:8px; background:rgba(15,23,42,.85); }
    .pine-stock-detail[hidden] { display:none; }
    .pine-checklist { list-style:none; padding:0; margin:8px 0 0; display:grid; gap:6px; }
    .pine-checklist li { display:flex; justify-content:space-between; font-size:12px; padding:5px 8px; border-radius:5px; background:rgba(255,255,255,.025); }
    .pine-reset-btn { background:rgba(255,255,255,.06); color:#fff; border:1px solid var(--line); border-radius:6px; padding:7px 11px; font-size:12px; cursor:pointer; }
    .pine-reset-btn:hover { background:rgba(255,255,255,.12); }
    .num-pos { color:#34d399; }
    .num-neg { color:#f87171; }
"""


def _fmt(val: Any, suffix: str = "") -> str:
    if val is None or val == "":
        return "--"
    if isinstance(val, float):
        txt = f"{val:,.2f}".rstrip("0").rstrip(".") if abs(val) >= 100 else f"{val:.2f}".rstrip("0").rstrip(".")
        return f"{txt}{suffix}"
    return f"{val}{suffix}"


def _tone_badge(text: str) -> str:
    up = str(text or "").upper()
    cls = "info"
    if any(k in up for k in ("ƯA RỦI RO", "DẪN ĐẦU", "GOLDILOCKS", "ĐẠT", "BỀN VỮNG", "LOW", "B0", "B1", "CAO", "LINH HOẠT")):
        cls = "good"
    if any(k in up for k in ("PHÒNG THỦ", "TỤT HẬU", "RỦI RO", "CỰC ĐOAN", "ĐÌNH LẠM", "QUÁ NHIỆT", "B4", "B3", "THẬN TRỌNG", "CĂNG", "KHÔNG ĐẠT", "YC4")):
        cls = "bad"
    elif any(k in up for k in ("TRUNG TÍNH", "THEO DÕI", "VỪA", "B2", "HỖN HỢP", "MẪU THẤP", "TÍCH LŨY")):
        cls = "warn"
    return f'<span class="pine-badge {cls}">{html.escape(str(text))}</span>'


def render_pine_tab_html(pine_payload: dict[str, Any] | None) -> tuple[str, str, str]:
    """Return ``(tab_button_html, section_html, inline_script_data_and_logic)``."""
    tab_btn = '<button class="tab" data-tab="pine_filter">Bộ lọc Pine TV <span>7</span></button>'
    if not pine_payload or not isinstance(pine_payload.get("models"), dict):
        empty_sec = (
            '<section id="pine_filter" class="panel pine-panel">'
            '<div class="empty">Chưa có dữ liệu chạy các mô hình Pine Script. Chạy pipeline để cập nhật.</div>'
            "</section>"
        )
        return tab_btn, empty_sec, "const pinePayload = null;"

    models = pine_payload.get("models", {})
    v7 = models.get("macro_academic_v7") or {}
    mavn = models.get("mavn_v321") or {}
    yc = models.get("yield_curve_lab_v230") or {}
    imap = models.get("index_map_v313e") or {}
    tp = models.get("macro_tp_v822") or {}
    screener = pine_payload.get("equity_screener") or {}

    # 1. Model summary cards
    v7_layers = v7.get("layers") or {}
    v7_ev_rows = "".join(
        f"<tr><td>{html.escape(str(h.get('horizon')))}</td>"
        f"<td>{_fmt(h.get('c_mean_pct'), '%')}</td>"
        f"<td>{_fmt(h.get('effect_pct'), '%')}</td>"
        f"<td>{_fmt(h.get('win_rate_pct'), '%')}</td>"
        f"<td>{h.get('n_reg', 0)}/{h.get('n_oth', 0)}</td>"
        f"<td>{_tone_badge('E' + str(h.get('grade', 'D')))}</td></tr>"
        for h in (v7.get("horizons") or [])
    )

    mavn_chk = "".join(
        f"<li><span>{html.escape(str(c.get('label')))}</span>"
        f"{_tone_badge('ĐẠT' if c.get('passed') else 'CHƯA ĐẠT')}</li>"
        for c in (mavn.get("easing_checklist") or [])
    )

    tenors = yc.get("tenors") or {}
    yc_tenor_rows = "".join(
        f"<div><span>VN {t}</span><strong>{_fmt(tenors.get(t), '%')}</strong></div>"
        for t in ("1Y", "2Y", "3Y", "5Y", "7Y", "10Y")
    )

    tp_rows = "".join(
        f"<tr><td><strong>{html.escape(str(ch.get('id')))}</strong></td>"
        f"<td>{html.escape(str(ch.get('name')))}</td>"
        f"<td>{_fmt(ch.get('observed_pressure'))}</td>"
        f"<td>{ch.get('observations', 0)}</td>"
        f"<td>{_tone_badge(ch.get('state', 'N/A'))}</td></tr>"
        for ch in (tp.get("channels") or [])
    )

    vni_path = imap.get("vni_path_20d") or {}
    tr_rows = "".join(
        f"<tr><td>{html.escape(str(tr.get('to_bucket')))}</td>"
        f"<td>{_fmt(tr.get('prob_pct'), '%')}</td>"
        f"<td>[{_fmt(tr.get('ci_low_pct'))}–{_fmt(tr.get('ci_high_pct'), '%')}]</td>"
        f"<td>{_fmt(tr.get('mean_ret_pct'), '%')}</td></tr>"
        for tr in (imap.get("transitions_from_current") or [])
    )

    # Sector options for stock filter
    sector_opts = "".join(
        f'<option value="{html.escape(s["symbol"])}">{html.escape(s["symbol"])} · {html.escape(s["name_vi"])} ({html.escape(s["side"])})</option>'
        for s in (v7.get("sectors") or [])
    )

    pine_json = json.dumps(pine_payload, ensure_ascii=False).replace("</", "<\\/")

    section_html = f"""
      <section id="pine_filter" class="panel pine-panel">
        <div class="pine-banner">
          <div>
            <p class="group-label">Tích hợp 7 Pine Script TradingView · Dữ liệu công khai hàng ngày</p>
            <h2>Mô hình Vĩ mô, Trái phiếu &amp; Bộ lọc Cổ phiếu</h2>
            <p>{html.escape(str(pine_payload.get('disclaimer') or ''))}</p>
          </div>
          <div>{_tone_badge('Bias 20D: ' + str(v7.get('tactical_bias', 'TRUNG TÍNH')))} {_tone_badge(str(v7.get('bucket_label', 'N/A')))}</div>
        </div>

        <div class="pine-grid">
          <article class="pine-card">
            <div class="pine-card-head">
              <div><p class="group-label">Pine #1 · {html.escape(str(v7.get('observations', 0)))} phiên</p><h3>MacroAcademic VI v7.0.0</h3><p class="pine-sub">{html.escape(str(v7.get('macro_regime', '')))}</p></div>
              {_tone_badge(str(v7.get('tactical_bias', 'N/A')))}
            </div>
            <div class="pine-kv">
              <div><span>Rủi ro tổng hợp</span><strong>{_fmt(v7.get('risk_pct'), '%')} ({html.escape(str(v7.get('bucket_label', '')))})</strong></div>
              <div><span>Không gian chính sách</span><strong>{_fmt(v7.get('constraint_index'))} · {html.escape(str(v7.get('constraint_zone', '')))}</strong></div>
              <div><span>Lớp Nguồn vốn / Nội / Ngoại</span><strong>{_fmt(v7_layers.get('funding'))} / {_fmt(v7_layers.get('domestic'))} / {_fmt(v7_layers.get('external'))}</strong></div>
              <div><span>Độ tin cậy / Chất lượng</span><strong>{_fmt(v7.get('model_reliability'))} / {_fmt(v7.get('data_quality_score'))}</strong></div>
            </div>
            <table class="pine-mini-table">
              <thead><tr><th>Khung</th><th>TB trạng thái</th><th>Tác động</th><th>Thắng</th><th>N</th><th>Hạng</th></tr></thead>
              <tbody>{v7_ev_rows}</tbody>
            </table>
          </article>

          <article class="pine-card">
            <div class="pine-card-head">
              <div><p class="group-label">Pine #2 · {html.escape(str(mavn.get('as_of_month', '')))}</p><h3>MAVN VI v3.2.1</h3><p class="pine-sub">Regime: {html.escape(str(mavn.get('regime_text', 'N/A')))}</p></div>
              {_tone_badge(str(mavn.get('decision_posture', 'N/A')))}
            </div>
            <div class="pine-kv">
              <div><span>Căng thẳng vĩ mô (Z / P)</span><strong>{_fmt(mavn.get('macro_stress_z'))} ({html.escape(str(mavn.get('stress_bucket', 'NA')))})</strong></div>
              <div><span>Điều kiện tài chính FCI</span><strong>{_fmt(mavn.get('financial_conditions_z'))}</strong></div>
              <div><span>Điều hành / Taylor ngụ ý</span><strong>{_fmt(mavn.get('policy_rate'), '%')} / {_fmt(mavn.get('implied_policy_taylor'), '%')}</strong></div>
              <div><span>Sẵn sàng giảm LS</span><strong>{mavn.get('easing_confirm_count', 0)}/4 ({html.escape(str(mavn.get('easing_level', 'N/A')))})</strong></div>
            </div>
            <ul class="pine-checklist">{mavn_chk}</ul>
          </article>

          <article class="pine-card">
            <div class="pine-card-head">
              <div><p class="group-label">Pine #3 · HNX + TVC Yield Curve</p><h3>VN YieldCurveLab 2.3.0 VI</h3><p class="pine-sub">{html.escape(str(yc.get('yc_code', 'YC0')))} · {html.escape(str(yc.get('yc_label', '')))}</p></div>
              {_tone_badge('Stress: ' + str(yc.get('stress_state', 'NA')))}
            </div>
            <div class="pine-kv" style="grid-template-columns:repeat(3,minmax(0,1fr));">{yc_tenor_rows}</div>
            <div class="pine-kv">
              <div><span>Độ dốc 10Y–2Y / Độ cong</span><strong>{_fmt(yc.get('slope_10y_2y'), '%')} / {_fmt(yc.get('curvature'), '%')}</strong></div>
              <div><span>Cấu trúc / Thanh khoản</span><strong>{html.escape(str(yc.get('structure_state', '')))} / {html.escape(str(yc.get('liquidity_state', '')))}</strong></div>
              <div><span>Chiến thuật 1W (VNINDEX)</span><strong>{_fmt((yc.get('tactical_1w') or {{}}).get('mean_pct'), '%')} (Win {_fmt((yc.get('tactical_1w') or {{}}).get('hit_rate_pct'), '%')})</strong></div>
              <div><span>Chiến lược 4W (VNINDEX)</span><strong>{_fmt((yc.get('strategic_4w') or {{}}).get('mean_pct'), '%')} (Win {_fmt((yc.get('strategic_4w') or {{}}).get('hit_rate_pct'), '%')})</strong></div>
            </div>
          </article>

          <article class="pine-card">
            <div class="pine-card-head">
              <div><p class="group-label">Pine #4 · Trụ cột: {html.escape(str(imap.get('dominant_pillar', '')))}</p><h3>Bản đồ chỉ số VN v3.1.3e</h3><p class="pine-sub">{html.escape(str(imap.get('consensus_state', '')))} · 504/756/1260: {html.escape(str(imap.get('spec_buckets', '--')))}</p></div>
              {_tone_badge(str(imap.get('bucket_label', 'N/A')))}
            </div>
            <div class="pine-kv">
              <div><span>VNINDEX 20D (N={vni_path.get('n', 0)})</span><strong>{_fmt(vni_path.get('mean_ret_pct'), '%')} (Win {_fmt(vni_path.get('win_rate_pct'), '%')})</strong></div>
              <div><span>MAE / MFE / Close MDD</span><strong>{_fmt(vni_path.get('avg_mae_pct'), '%')} / {_fmt(vni_path.get('avg_mfe_pct'), '%')} / {_fmt(vni_path.get('avg_close_mdd_pct'), '%')}</strong></div>
            </div>
            <table class="pine-mini-table">
              <thead><tr><th>Chuyển tới</th><th>Xác suất</th><th>Wilson 95%</th><th>TB 20D</th></tr></thead>
              <tbody>{tr_rows}</tbody>
            </table>
          </article>

          <article class="pine-card" style="grid-column:1 / -1;">
            <div class="pine-card-head">
              <div><p class="group-label">Pine #5 · Truyền dẫn trái phiếu VN10Y ({_fmt(tp.get('vn10y_now'), '%')})</p><h3>Macro TP VN v8.2.2</h3><p class="pine-sub">Áp lực quan sát toàn hệ thống: {_fmt(tp.get('system_observed'))}/100 · US10Y {_fmt(tp.get('us10y_now'), '%')} · DXY {_fmt(tp.get('dxy_now'))} · VIX {_fmt(tp.get('vix_now'))}</p></div>
              {_tone_badge(str(tp.get('system_state', 'N/A')))}
            </div>
            <table class="pine-mini-table">
              <thead><tr><th>Kênh</th><th>Mô tả truyền dẫn</th><th>Áp lực quan sát</th><th>Số phiên</th><th>Trạng thái OOS</th></tr></thead>
              <tbody>{tp_rows}</tbody>
            </table>
          </article>
        </div>

        <section class="pine-section">
          <div class="pine-section-head">
            <div>
              <p class="group-label">Lọc Ngành HOSE (Pine #1 &amp; #4)</p>
              <h3>Xếp hạng 11 Ngành &amp; 6 Chỉ số Vốn hóa</h3>
            </div>
            <div class="pine-pills" id="pineSectorPills">
              <button type="button" class="pine-pill-btn active" data-sector-filter="ALL">Tất cả (11)</button>
              <button type="button" class="pine-pill-btn" data-sector-filter="LEAD">Dẫn đầu</button>
              <button type="button" class="pine-pill-btn" data-sector-filter="NEUTRAL">Trung tính</button>
              <button type="button" class="pine-pill-btn" data-sector-filter="LAG">Tụt hậu</button>
            </div>
          </div>
          <div class="pine-table-wrap">
            <table class="pine-stock-table" id="pineSectorTable">
              <thead><tr><th>Chỉ số</th><th>Tên ngành</th><th>Điểm hiện tại</th><th>RR TB 20D</th><th>RR Co rút</th><th>Bonferroni Z</th><th>Kiểm định</th><th>Trạng thái Vĩ mô</th></tr></thead>
              <tbody></tbody>
            </table>
          </div>
        </section>

        <section class="pine-section">
          <div class="pine-section-head">
            <div>
              <p class="group-label">Pine #6 VN ValModel Lab v2.3a + Pine #7 VN FinVal v2.1 + Ngành Vĩ mô</p>
              <h3>Bộ lọc Cổ phiếu HOSE tích hợp kết quả Pine</h3>
            </div>
            <span class="pine-badge info" id="pineStockCount">0 / {screener.get('stock_count', 0)} mã</span>
          </div>
          <div class="pine-controls">
            <div class="pine-ctrl"><label for="pfSearch">Tìm mã / Công ty</label><input id="pfSearch" type="search" placeholder="VD: VCB, FPT, HPG..."></div>
            <div class="pine-ctrl"><label for="pfTag">Nhãn lọc tổng hợp</label><select id="pfTag"><option value="ALL">Tất cả nhãn</option><option value="ƯU TIÊN CAO">ƯU TIÊN CAO</option><option value="ĐỊNH GIÁ / CƠ BẢN KHÁ">ĐỊNH GIÁ / CƠ BẢN KHÁ</option><option value="THEO DÕI">THEO DÕI</option><option value="THẬN TRỌNG">THẬN TRỌNG</option></select></div>
            <div class="pine-ctrl"><label for="pfSector">Ngành HOSE</label><select id="pfSector"><option value="ALL">Tất cả ngành</option>{sector_opts}</select></div>
            <div class="pine-ctrl"><label for="pfMacroSide">Tín hiệu Ngành Vĩ mô</label><select id="pfMacroSide"><option value="ALL">Tất cả</option><option value="LEAD">Ngành Dẫn đầu</option><option value="LAG">Ngành Tụt hậu</option></select></div>
            <div class="pine-ctrl"><label for="pfBand">Vùng giá 5Y (ValModel)</label><select id="pfBand"><option value="ALL">Tất cả vùng</option><option value="DUOI P25">DUOI P25</option><option value="P25-P50">P25-P50</option><option value="P50-P75">P50-P75</option><option value="TREN P75">TREN P75</option></select></div>
            <div class="pine-ctrl"><label for="pfMaxPe">P/E tối đa</label><input id="pfMaxPe" type="number" step="0.5" min="0" placeholder="VD: 15"></div>
            <div class="pine-ctrl"><label for="pfMaxPb">P/B tối đa</label><input id="pfMaxPb" type="number" step="0.1" min="0" placeholder="VD: 2.5"></div>
            <div class="pine-ctrl"><label for="pfMinRoe">ROE tối thiểu (%)</label><input id="pfMinRoe" type="number" step="1" placeholder="VD: 12"></div>
            <div class="pine-ctrl"><label class="pine-check"><input id="pfFcfPos" type="checkbox"> FCF TTM &gt; 0</label><label class="pine-check"><input id="pfUnderPeer" type="checkbox"> P/E &le; TB ngành</label></div>
            <div class="pine-ctrl"><button type="button" class="pine-reset-btn" id="pfReset">Đặt lại bộ lọc</button></div>
          </div>
          <div class="pine-table-wrap">
            <table class="pine-stock-table" id="pineStockTable">
              <thead>
                <tr>
                  <th data-sort="ticker">Mã</th>
                  <th data-sort="hose_sector_vi">Ngành</th>
                  <th data-sort="sector_macro_side">Vĩ mô ngành</th>
                  <th data-sort="close">Giá</th>
                  <th data-sort="perf_1m_pct">1M %</th>
                  <th data-sort="pe">P/E</th>
                  <th data-sort="pb">P/B</th>
                  <th data-sort="roe_pct">ROE %</th>
                  <th data-sort="debt_to_equity">D/E</th>
                  <th data-sort="band_pos">Vùng 5Y</th>
                  <th data-sort="filter_score">Điểm lọc ▼</th>
                  <th data-sort="filter_tag">Kết quả lọc</th>
                </tr>
              </thead>
              <tbody></tbody>
            </table>
          </div>
          <div class="pine-stock-detail" id="pineStockDetail" hidden></div>
        </section>
      </section>
    """

    script_js = f"""
    const pinePayload = {pine_json};
    (function initPineFilter() {{
      if (!pinePayload || !pinePayload.models) return;
      const v7Sectors = pinePayload.models.macro_academic_v7?.sectors || [];
      const bonfMap = Object.fromEntries((pinePayload.models.index_map_v313e?.sector_bonferroni || []).map(x => [x.symbol, x]));
      const sectorTbody = document.querySelector('#pineSectorTable tbody');
      const pillBtns = document.querySelectorAll('#pineSectorPills .pine-pill-btn');

      const badgeHtml = (txt) => {{
        const u = String(txt || '').toUpperCase();
        let cls = 'info';
        if (u.includes('DẪN ĐẦU') || u.includes('ƯU TIÊN') || u.includes('BỀN VỮNG') || u.includes('DUOI P25')) cls = 'good';
        else if (u.includes('TỤT HẬU') || u.includes('THẬN TRỌNG') || u.includes('TREN P75')) cls = 'bad';
        else if (u.includes('TRUNG TÍNH') || u.includes('THEO DÕI') || u.includes('ĐỊNH GIÁ')) cls = 'warn';
        const span = document.createElement('span');
        span.className = `pine-badge ${{cls}}`;
        span.textContent = txt || 'N/A';
        return span;
      }};
      const fmtNum = (v, suf = '') => (v === null || v === undefined || Number.isNaN(v)) ? '--' : `${{new Intl.NumberFormat('vi-VN', {{ maximumFractionDigits: 2 }}).format(v)}}${{suf}}`;

      function renderSectors(mode) {{
        if (!sectorTbody) return;
        sectorTbody.replaceChildren();
        v7Sectors.filter(s => {{
          if (mode === 'LEAD') return String(s.side || '').includes('DẪN ĐẦU');
          if (mode === 'LAG') return String(s.side || '').includes('TỤT HẬU');
          if (mode === 'NEUTRAL') return String(s.side || '') === 'TRUNG TÍNH';
          return true;
        }}).forEach(s => {{
          const b = bonfMap[s.symbol] || {{}};
          const tr = document.createElement('tr');
          const rr = s.shrink_rr_pct;
          const cells = [
            s.symbol,
            s.name_vi,
            fmtNum(s.last_close),
            fmtNum(s.mean_rr_pct, '%'),
            fmtNum(rr, '%'),
            fmtNum(b.z_stat),
          ];
          cells.forEach((txt, idx) => {{
            const td = document.createElement('td');
            td.textContent = txt;
            if (idx === 0) td.style.fontWeight = '700';
            if ((idx === 3 || idx === 4) && rr !== null && rr !== undefined) td.className = rr >= 0 ? 'num-pos' : 'num-neg';
            tr.appendChild(td);
          }});
          const tdEv = document.createElement('td');
          tdEv.appendChild(badgeHtml(b.evidence || 'N/A'));
          const tdSide = document.createElement('td');
          tdSide.appendChild(badgeHtml(s.side || 'TRUNG TÍNH'));
          tr.append(tdEv, tdSide);
          sectorTbody.appendChild(tr);
        }});
      }}
      pillBtns.forEach(btn => btn.addEventListener('click', () => {{
        pillBtns.forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        renderSectors(btn.dataset.sectorFilter || 'ALL');
      }}));
      renderSectors('ALL');

      // Stock screener table
      const allStocks = pinePayload.equity_screener?.stocks || [];
      const stockTbody = document.querySelector('#pineStockTable tbody');
      const countBadge = document.getElementById('pineStockCount');
      const detailBox = document.getElementById('pineStockDetail');
      const elSearch = document.getElementById('pfSearch');
      const elTag = document.getElementById('pfTag');
      const elSector = document.getElementById('pfSector');
      const elMacro = document.getElementById('pfMacroSide');
      const elBand = document.getElementById('pfBand');
      const elPe = document.getElementById('pfMaxPe');
      const elPb = document.getElementById('pfMaxPb');
      const elRoe = document.getElementById('pfMinRoe');
      const elFcf = document.getElementById('pfFcfPos');
      const elPeer = document.getElementById('pfUnderPeer');
      const elReset = document.getElementById('pfReset');

      let sortKey = 'filter_score';
      let sortAsc = false;

      function showStockDetail(st) {{
        if (!detailBox) return;
        detailBox.hidden = false;
        detailBox.replaceChildren();
        const head = document.createElement('div');
        head.style.cssText = 'display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:10px;';
        const title = document.createElement('strong');
        title.style.fontSize = '15px';
        title.textContent = `${{st.ticker}} — ${{st.company}} (${{st.hose_sector}} · ${{st.hose_sector_vi}})`;
        const closeD = document.createElement('button');
        closeD.type = 'button';
        closeD.className = 'pine-reset-btn';
        closeD.textContent = 'Đóng';
        closeD.onclick = () => {{ detailBox.hidden = true; }};
        head.append(title, closeD);

        const kv = document.createElement('div');
        kv.className = 'pine-kv';
        kv.style.gridTemplateColumns = 'repeat(auto-fit,minmax(175px,1fr))';
        const items = [
          ['Vùng giá 5Y (P25/P50/P75)', `${{fmtNum(st.price_p25)}} / ${{fmtNum(st.price_p50)}} / ${{fmtNum(st.price_p75)}}`],
          ['Giá ngụ ý TB (PE/PB/PS ngành)', `${{fmtNum(st.implied_core_avg)}} (${{st.val_consensus}})`],
          ['P/E vs TB ngành', `${{fmtNum(st.pe)}} vs ${{fmtNum(st.sector_med_pe)}}`],
          ['P/B vs TB ngành', `${{fmtNum(st.pb)}} vs ${{fmtNum(st.sector_med_pb)}}`],
          ['ROA / ROIC', `${{fmtNum(st.roa_pct, '%')}} / ${{fmtNum(st.roic_pct, '%')}}`],
          ['Biên gộp / Biên ròng', `${{fmtNum(st.gross_margin_pct, '%')}} / ${{fmtNum(st.net_margin_pct, '%')}}`],
          ['FCF TTM (tỷ VND) / CR', `${{fmtNum(st.fcf_ttm_b_vnd)}} / ${{fmtNum(st.current_ratio)}}`],
          ['Tăng trưởng DT / EPS YoY', `${{fmtNum(st.rev_growth_yoy_pct, '%')}} / ${{fmtNum(st.eps_growth_yoy_pct, '%')}}`],
        ];
        items.forEach(([lbl, val]) => {{
          const box = document.createElement('div');
          const sp = document.createElement('span');
          sp.textContent = lbl;
          const sg = document.createElement('strong');
          sg.textContent = val;
          box.append(sp, sg);
          kv.appendChild(box);
        }});
        detailBox.append(head, kv);
      }}

      function renderStocks() {{
        if (!stockTbody) return;
        const q = (elSearch?.value || '').trim().toLowerCase();
        const tag = elTag?.value || 'ALL';
        const sec = elSector?.value || 'ALL';
        const mac = elMacro?.value || 'ALL';
        const band = elBand?.value || 'ALL';
        const maxPe = elPe?.value ? Number(elPe.value) : null;
        const maxPb = elPb?.value ? Number(elPb.value) : null;
        const minRoe = elRoe?.value ? Number(elRoe.value) : null;
        const onlyFcf = Boolean(elFcf?.checked);
        const onlyPeer = Boolean(elPeer?.checked);

        const filtered = allStocks.filter(st => {{
          if (q && !(`${{st.ticker}} ${{st.company}}`).toLowerCase().includes(q)) return false;
          if (tag !== 'ALL' && !String(st.filter_tag || '').includes(tag)) return false;
          if (sec !== 'ALL' && st.hose_sector !== sec) return false;
          if (mac === 'LEAD' && !String(st.sector_macro_side || '').includes('DẪN ĐẦU')) return false;
          if (mac === 'LAG' && !String(st.sector_macro_side || '').includes('TỤT HẬU')) return false;
          if (band !== 'ALL' && st.band_pos !== band) return false;
          if (maxPe !== null && (st.pe === null || st.pe > maxPe)) return false;
          if (maxPb !== null && (st.pb === null || st.pb > maxPb)) return false;
          if (minRoe !== null && (st.roe_pct === null || st.roe_pct < minRoe)) return false;
          if (onlyFcf && (st.fcf_ttm_b_vnd === null || st.fcf_ttm_b_vnd <= 0)) return false;
          if (onlyPeer && (st.pe === null || st.sector_med_pe === null || st.pe > st.sector_med_pe)) return false;
          return true;
        }}).sort((a, b) => {{
          const va = a[sortKey], vb = b[sortKey];
          if (va === null || va === undefined) return 1;
          if (vb === null || vb === undefined) return -1;
          if (typeof va === 'number' && typeof vb === 'number') return sortAsc ? va - vb : vb - va;
          return sortAsc ? String(va).localeCompare(String(vb)) : String(vb).localeCompare(String(va));
        }});

        if (countBadge) countBadge.textContent = `${{filtered.length}} / ${{allStocks.length}} mã`;
        stockTbody.replaceChildren();
        filtered.forEach(st => {{
          const tr = document.createElement('tr');
          tr.onclick = () => showStockDetail(st);
          const tdTk = document.createElement('td');
          tdTk.textContent = st.ticker;
          tdTk.style.fontWeight = '700';
          const tdSec = document.createElement('td');
          tdSec.textContent = st.hose_sector_vi;
          const tdMac = document.createElement('td');
          tdMac.appendChild(badgeHtml(st.sector_macro_side));
          const tdClose = document.createElement('td');
          tdClose.textContent = fmtNum(st.close);
          const td1m = document.createElement('td');
          td1m.textContent = fmtNum(st.perf_1m_pct, '%');
          if (st.perf_1m_pct !== null) td1m.className = st.perf_1m_pct >= 0 ? 'num-pos' : 'num-neg';
          const tdPe = document.createElement('td');
          tdPe.textContent = fmtNum(st.pe);
          const tdPb = document.createElement('td');
          tdPb.textContent = fmtNum(st.pb);
          const tdRoe = document.createElement('td');
          tdRoe.textContent = fmtNum(st.roe_pct, '%');
          const tdDe = document.createElement('td');
          tdDe.textContent = fmtNum(st.debt_to_equity);
          const tdBand = document.createElement('td');
          tdBand.appendChild(badgeHtml(st.band_pos));
          const tdScore = document.createElement('td');
          tdScore.textContent = fmtNum(st.filter_score);
          tdScore.style.fontWeight = '700';
          const tdTag = document.createElement('td');
          tdTag.appendChild(badgeHtml(st.filter_tag));
          tr.append(tdTk, tdSec, tdMac, tdClose, td1m, tdPe, tdPb, tdRoe, tdDe, tdBand, tdScore, tdTag);
          stockTbody.appendChild(tr);
        }});
      }}

      [elSearch, elTag, elSector, elMacro, elBand, elPe, elPb, elRoe, elFcf, elPeer].forEach(el => {{
        if (el) el.addEventListener('input', renderStocks);
        if (el) el.addEventListener('change', renderStocks);
      }});
      if (elReset) elReset.addEventListener('click', () => {{
        if (elSearch) elSearch.value = '';
        if (elTag) elTag.value = 'ALL';
        if (elSector) elSector.value = 'ALL';
        if (elMacro) elMacro.value = 'ALL';
        if (elBand) elBand.value = 'ALL';
        if (elPe) elPe.value = '';
        if (elPb) elPb.value = '';
        if (elRoe) elRoe.value = '';
        if (elFcf) elFcf.checked = false;
        if (elPeer) elPeer.checked = false;
        renderStocks();
      }});
      document.querySelectorAll('#pineStockTable th[data-sort]').forEach(th => {{
        th.addEventListener('click', () => {{
          const k = th.dataset.sort;
          if (sortKey === k) sortAsc = !sortAsc;
          else {{ sortKey = k; sortAsc = ['ticker', 'hose_sector_vi'].includes(k); }}
          renderStocks();
        }});
      }});
      renderStocks();
    }})();
    """
    return tab_btn, section_html, script_js
