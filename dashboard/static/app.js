(function () {
  let ws = null;
  let paused = false;

  const $ = (id) => document.getElementById(id);

  function fmt(v, digits = 2) {
    return v === null || v === undefined ? "—" : Number(v).toFixed(digits);
  }

  function renderLadder(tableId, rows) {
    const tbody = $(tableId).querySelector("tbody");
    if (!rows || rows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="3" style="text-align:center;color:#64748b">Empty</td></tr>';
      return;
    }
    tbody.innerHTML = rows
      .slice(0, 6)
      .map((r) => `<tr><td>${fmt(r.price, 2)}</td><td>${fmt(r.size, 1)}</td><td>${fmt(r.cum_size, 1)}</td></tr>`)
      .join("");
  }

  function renderState(data) {
    const meta = data.meta || {};
    const frame = data.frame || {};
    const cum = data.cumulative_funnel || {};

    // Top badges
    const bSrc = $("badge-source");
    bSrc.textContent = meta.data_source_badge || "REPLAY DEMO";
    bSrc.className = "badge badge-source" + (meta.mode === "live" ? " live" : "");

    const bEnv = $("badge-env");
    bEnv.textContent = "KALSHI: " + (meta.kalshi_env_badge || "PRODUCTION");
    bEnv.className = "badge badge-env" + ((meta.kalshi_env_badge || "").includes("SANDBOX") ? " sandbox" : "");

    // Demo playback controls visibility
    const demoBox = $("demo-controls");
    demoBox.style.display = meta.mode === "demo" ? "flex" : "none";
    if (meta.demo_playback) {
      paused = !!meta.demo_playback.paused;
      $("btn-pause").textContent = paused ? "Resume" : "Pause";
      $("demo-progress").textContent = `Frame ${meta.demo_playback.frame_index} / ${meta.demo_playback.total_frames}`;
    }

    // Active scenario banner
    const sc = frame.scenario || {};
    $("active-scenario-label").textContent =
      `q=${sc.size_q}, tau_fresh=${sc.tau_fresh_s}s, tau_skew=${sc.tau_skew_s}s, E_min=${sc.min_edge_cents}¢ | ${sc.fee_scenario_label || sc.fee_scenario}`;
    $("frame-ts").textContent = frame.frame_ts_utc || "—";

    // Pair selector
    const sel = $("pair-selector");
    const pairIds = frame.pair_ids || [];
    if (sel.options.length !== pairIds.length && pairIds.length > 0) {
      sel.innerHTML = pairIds.map((p) => `<option value="${p}">${p}</option>`).join("");
    }
    if (frame.selected_pair_id) sel.value = frame.selected_pair_id;

    // Panel 1: Pair Inspector
    const insp = frame.inspector;
    if (insp) {
      $("k-ticker").textContent = insp.kalshi_ticker || "—";
      $("p-ticker").textContent = (insp.polymarket_condition_id || "").slice(0, 14) + "...";
      const d1 = insp.eval_k_yes_p_no;
      const d2 = insp.eval_p_yes_k_no;
      $("spread-summary").innerHTML = `
        <div class="spread-box ${d1.classification === 'EXECUTABLE_CANDIDATE' ? 'good' : ''}">
          <strong>Kalshi YES + Poly NO:</strong> Sum = <code>${fmt(insp.sum_k_yes_p_no, 2)}¢</code> |
          Raw = <code>${fmt(d1.raw_edge, 2)}¢</code> | Net VWAP = <code>${fmt(d1.net_edge_vwap, 2)}¢</code> |
          <strong>${d1.classification}</strong> ${d1.primary_reject ? `(${d1.primary_reject})` : ""}
        </div>
        <div class="spread-box ${d2.classification === 'EXECUTABLE_CANDIDATE' ? 'good' : ''}">
          <strong>Poly YES + Kalshi NO:</strong> Sum = <code>${fmt(insp.sum_p_yes_k_no, 2)}¢</code> |
          Raw = <code>${fmt(d2.raw_edge, 2)}¢</code> | Net VWAP = <code>${fmt(d2.net_edge_vwap, 2)}¢</code> |
          <strong>${d2.classification}</strong> ${d2.primary_reject ? `(${d2.primary_reject})` : ""}
        </div>`;
      renderLadder("tbl-k-ya", insp.kalshi_book.yes_ask);
      renderLadder("tbl-k-na", insp.kalshi_book.no_ask);
      renderLadder("tbl-p-ya", insp.polymarket_book.yes_ask);
      renderLadder("tbl-p-na", insp.polymarket_book.no_ask);
    }

    // Panel 2: Opportunity Funnel
    const tot = Math.max(1, cum.total_evaluations || (frame.funnel && frame.funnel.total_evaluations) || 1);
    const fRows = [
      ["Total Evaluations", cum.total_evaluations || 0],
      ["Raw Opportunities", cum.raw_opportunities || 0],
      ["Fee-Adjusted", cum.fee_adjusted_opportunities || 0],
      ["Executable Candidates", cum.executable_candidates || 0],
    ];
    $("funnel-bars").innerHTML = fRows
      .map(([lbl, cnt]) => {
        const pct = Math.min(100, (cnt / tot) * 100);
        return `<div class="f-row"><span>${lbl}</span><div class="f-track"><div class="f-fill" style="width:${pct}%"></div></div><span class="mono-sm" style="text-align:right">${cnt.toLocaleString()}</span></div>`;
      })
      .join("");
    const rejEntries = Object.entries(cum.reject_reasons || {}).sort((a, b) => b[1] - a[1]);
    $("tbl-rejects").querySelector("tbody").innerHTML = rejEntries.length
      ? rejEntries.map(([r, c]) => `<tr><td>${r}</td><td>${c.toLocaleString()}</td></tr>`).join("")
      : '<tr><td colspan="2" style="color:#64748b">No rejections yet</td></tr>';

    // Panel 3: Paper Trading
    const pt = data.paper_trading || {};
    $("paper-kpis").innerHTML = `
      <div class="kpi"><div class="label">Kalshi Cash</div><div class="val">$${fmt(pt.kalshi_cash_usd, 2)}</div></div>
      <div class="kpi"><div class="label">Poly USDC</div><div class="val">$${fmt(pt.polymarket_cash_usd, 2)}</div></div>
      <div class="kpi"><div class="label">Locked Capital</div><div class="val">$${fmt(pt.total_locked_usd, 2)}</div></div>
      <div class="kpi"><div class="label">Unhedged Exp</div><div class="val">$${fmt(pt.unhedged_exposure_usd, 2)}</div></div>
      <div class="kpi"><div class="label">Hedged PnL (Sim)</div><div class="val">$${fmt(pt.hedged_net_pnl_usd, 2)}</div></div>
      <div class="kpi"><div class="label">Exit-Delay PnL</div><div class="val">$${fmt(pt.exit_delay_total_pnl_usd, 2)}</div></div>`;
    const ks = $("kill-switch-banner");
    if (pt.kill_switch_active) {
      ks.className = "ks-banner ks-tripped";
      ks.textContent = `Kill Switch: TRIPPED (${pt.consecutive_leg_failures} consecutive leg failures)`;
    } else {
      ks.className = "ks-banner ks-ok";
      ks.textContent = `Kill Switch: ARMED (${pt.consecutive_leg_failures || 0} consecutive leg failures | ${pt.positions_count || 0} simulated positions)`;
    }
    $("paper-rejects").textContent = "Risk Gate Rejects: " + JSON.stringify(pt.gate_reject_counts || {});

    // Panel 4: Freshness & Skew
    const frRows = frame.freshness || [];
    $("tbl-freshness").querySelector("tbody").innerHTML = frRows
      .map((r) => {
        const cls = r.fresh_ok && r.skew_ok ? "pill-ok" : "pill-warn";
        const st = r.fresh_ok && r.skew_ok ? "OK" : (!r.fresh_ok ? "STALE" : "SKEW");
        return `<tr><td>${r.pair_id}</td><td>${fmt(r.kalshi_age_s, 1)}</td><td>${fmt(r.polymarket_age_s, 1)}</td><td>${fmt(r.quote_skew_s, 1)}</td><td class="${cls}">${st}</td></tr>`;
      })
      .join("");

    // Panel 5: Episode Tracker
    const eps = [...((data.episodes && data.episodes.active) || []), ...((data.episodes && data.episodes.recent) || [])];
    $("tbl-episodes").querySelector("tbody").innerHTML = eps.length
      ? eps.slice(0, 20).map((e) => `<tr><td>${e.pair_id}<br/><span class="mono-sm">${e.direction}</span></td><td>${e.status}</td><td>${fmt(e.duration_s, 1)}</td><td>${fmt(e.peak_edge_cents, 2)}</td><td>${e.survived_5s ? "YES" : "NO"}</td></tr>`).join("")
      : '<tr><td colspan="5" style="text-align:center;color:#64748b">No executable episodes detected under current thresholds</td></tr>';

    // Panel 6: Data Health + All Pairs
    const h = data.health || {};
    $("health-grid").innerHTML = ["kalshi", "polymarket"]
      .map((plat) => {
        const x = h[plat] || {};
        return `<div class="kpi"><div class="label">${plat.toUpperCase()} FEED</div><div class="val">${x.status || "IDLE"}</div><div class="mono-sm">OK: ${x.ok_fetches || 0} | Err: ${x.error_count || 0} | Uptime: ${fmt(meta.uptime_seconds, 0)}s</div></div>`;
      })
      .join("");
    $("tbl-all-pairs").querySelector("tbody").innerHTML = (frame.pairs_overview || [])
      .map((p) => `<tr><td>${p.pair_id}</td><td>${fmt(p.sum_k_yes_p_no, 2)}</td><td>${fmt(p.sum_p_yes_k_no, 2)}</td><td>${fmt(p.best_raw_edge, 2)}</td><td>${p.classification}</td></tr>`)
      .join("");
  }

  async function postJson(url, payload) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (r.ok) renderState(await r.json());
  }

  $("btn-apply").addEventListener("click", () => {
    postJson("/api/params", {
      size_q: parseInt($("ctrl-size").value, 10),
      tau_fresh_s: parseFloat($("ctrl-fresh").value),
      tau_skew_s: parseFloat($("ctrl-skew").value),
      min_edge_cents: parseFloat($("ctrl-emin").value),
      fee_scenario: $("ctrl-fee").value,
      allow_observed_ts_fallback: $("ctrl-fallback").checked,
    });
  });

  $("pair-selector").addEventListener("change", (e) => {
    postJson("/api/select-pair", { pair_id: e.target.value });
  });

  $("btn-pause").addEventListener("click", () => postJson("/api/demo/control", { action: paused ? "resume" : "pause" }));
  $("btn-step").addEventListener("click", () => postJson("/api/demo/control", { action: "step" }));
  $("btn-reset").addEventListener("click", () => postJson("/api/demo/control", { action: "reset" }));
  $("ctrl-speed").addEventListener("change", (e) => postJson("/api/demo/control", { action: "speed", speed: e.target.value }));

  function connectWs() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.onmessage = (evt) => renderState(JSON.parse(evt.data));
    ws.onclose = () => setTimeout(connectWs, 2000);
  }

  fetch("/api/state").then((r) => r.json()).then(renderState);
  connectWs();
})();

