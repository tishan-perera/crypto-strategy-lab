/* Crypto Strategy Lab: the page logic. Served from /static/app.js (the CSP allows no inline
   script). Every figure on the page comes from /api/paper or /api/research; a missing value
   shows as a dash or "Not available yet", never as an invented number.

   Payloads: `snap` is the latest /api/paper body, `research` the /api/research body. Either
   may be missing any field (no snapshot yet, a section that has no source file), so every
   read through them uses optional chaining and goes through num()/text helpers. */
"use strict";

(function () {
  const VIEWS = ["paper", "overview", "strategies", "verdict", "data", "risk", "readiness"];
  const DEFAULT_VIEW = "paper";
  const VIEW_KEY = "csl-view";
  const POLL_MS = 5000;
  const CONFIRM = { flatten: "FLATTEN", stop: "STOP" };
  const NA = "Not available yet";
  const DASH = "—";

  const $ = (id) => document.getElementById(id);
  const keyMeta = document.querySelector('meta[name="dashboard-key"]');
  const KEY = keyMeta ? keyMeta.getAttribute("content") || "" : "";

  let snap = null;      // latest /api/paper payload
  let research = null;  // /api/research payload, fetched once
  let researchFailed = false;

  // ---------- formatting ----------
  function num(x) {
    return typeof x === "number" && Number.isFinite(x) ? x : null;
  }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function txt(x) {
    return x === null || x === undefined || x === "" ? DASH : esc(x);
  }
  function minus(s) {
    return s.replace(/^-/, "−");
  }
  function usd(x, d) {
    const v = num(x);
    if (v === null) return DASH;
    const dd = d === undefined ? (Math.abs(v) >= 1000 ? 0 : 2) : d;
    const s = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: dd, maximumFractionDigits: dd });
    return (v < 0 ? "−" : "") + "$" + s;
  }
  function usdSigned(x, d) {
    const v = num(x);
    if (v === null) return DASH;
    return (v > 0 ? "+" : "") + usd(v, d);
  }
  function pct(x, d) {  // signed: +4.3%
    const v = num(x);
    if (v === null) return DASH;
    const dd = d === undefined ? 1 : d;
    return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(dd) + "%";
  }
  function pctU(x, d) {  // unsigned: 2.1%
    const v = num(x);
    if (v === null) return DASH;
    return minus((v * 100).toFixed(d === undefined ? 1 : d)) + "%";
  }
  function fx(x, d) {
    const v = num(x);
    if (v === null) return DASH;
    return minus(v.toFixed(d === undefined ? 2 : d));
  }
  function times(x) {
    const v = num(x);
    return v === null ? DASH : v.toFixed(2) + "×";
  }
  function bps(x) {
    const v = num(x);
    return v === null ? DASH : fx(v, 2) + " bps";
  }
  function parseTime(s) {
    if (typeof s !== "string") return null;
    const t = new Date(s);
    return Number.isNaN(t.getTime()) ? null : t;
  }
  function hhmm(s) {
    const t = parseTime(s);
    return t ? t.toISOString().slice(11, 16) : DASH;
  }
  function mdhm(s) {
    const t = parseTime(s);
    return t ? t.toISOString().slice(5, 10) + " " + t.toISOString().slice(11, 16) : DASH;
  }
  function ymd(s) {
    const t = parseTime(s);
    return t ? t.toISOString().slice(0, 10) : null;
  }
  function until(s) {
    const t = parseTime(s);
    if (!t) return "";
    const mins = Math.max(0, Math.round((t.getTime() - Date.now()) / 60000));
    const h = Math.floor(mins / 60), m = mins % 60;
    return "in " + (h ? h + "h " : "") + m + "m";
  }
  function coin(sym) {
    return String(sym).replace(/USDT$/, "");
  }
  function signedInt(n) {
    const v = num(n);
    if (v === null) return DASH;
    return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v);
  }
  function chip(label, cls) {
    return '<span class="chip' + (cls ? " " + cls : "") + '">' + esc(label) + "</span>";
  }
  function naCard(title) {
    return '<section class="card"><div class="card-h"><h2>' + esc(title) + '</h2></div><p class="na-t">' + NA + "</p></section>";
  }
  function isObj(x) {
    return x !== null && typeof x === "object" && !Array.isArray(x);
  }
  function arr(x) {
    return Array.isArray(x) ? x : [];
  }
  function humanize(k) {
    const s = String(k).replace(/_/g, " ");
    return s.charAt(0).toLocaleUpperCase("en-US") + s.slice(1);
  }
  // a metric value by its key name: returns and drawdowns are fractions, Sharpe is a ratio
  function metric(k, v) {
    if (typeof v === "boolean") return v ? "yes" : "no";
    if (num(v) === null) return v === null || v === undefined ? DASH : esc(v);
    if (/drawdown/.test(k)) return pctU(v);
    if (/return|diff/.test(k)) return pct(v);
    if (/sharpe|corr/.test(k)) return fx(v, 2);
    if (/fees|funding|capital/.test(k)) return usd(v);
    return fx(v, 2);
  }
  function params(p) {
    if (!isObj(p)) return DASH;
    const parts = Object.keys(p).map((k) => esc(k) + "=" + txt(p[k]));
    return parts.length ? parts.join(" · ") : "defaults";
  }

  // ---------- status ----------
  // Keyed off status and bot_alive together: stopped wins, then not responding.
  function statusOf(s) {
    const st = s?.status;
    if (st === "stopped") return { label: "Stopped", cls: "down", key: "stopped" };
    if (s?.bot_alive === false) return { label: "Not responding", cls: "down", key: "not_responding" };
    if (st === "paused") return { label: "Paused", cls: "", key: "paused" };
    if (st === "running") return { label: "Running", cls: "ok", key: "running" };
    return { label: "Unknown", cls: "", key: "unknown" };
  }

  // ---------- chart (ported from the reference design's lineChart) ----------
  function ticksFor(mn, mx, n) {
    const step = (mx - mn) / (n || 4);
    if (!(step > 0)) return [mn];
    const p = Math.pow(10, Math.floor(Math.log10(step)));
    const nice = [1, 2, 2.5, 5, 10].map((m) => m * p).find((m) => m >= step);
    const t = [];
    for (let v = Math.ceil(mn / nice) * nice; v <= mx + 1e-9; v += nice) t.push(+v.toFixed(6));
    return t;
  }
  function usdAxis(v) {
    return Math.abs(v) >= 1000 ? minus("$" + (v / 1000).toFixed(Math.abs(v) >= 10000 ? 0 : 2) + "k").replace("$-", "−$") : usd(v, 0);
  }
  function cleanSeries(list) {
    return arr(list)
      .filter((p) => isObj(p) && typeof p.date === "string" && num(p.equity) !== null)
      .map((p) => ({ date: p.date.slice(0, 10), v: p.equity }));
  }
  // Bands come from the snapshot's full downtime record (downtime_periods); older snapshots
  // without it fall back to the downtime events among the last 50.
  function downtimeBands(periods, events) {
    const src = Array.isArray(periods) ? periods : arr(events).filter((e) => isObj(e) && e.kind === "downtime");
    return src
      .filter(isObj)
      .map((e) => {
        const a = parseTime(e.from), b = parseTime(e.to);
        if (!a || !b) return null;
        // the missed bars are [from, to): the last missed bar starts 15 minutes before `to`
        const last = new Date(Math.max(a.getTime(), b.getTime() - 15 * 60000));
        return { from: a.toISOString().slice(0, 10), to: last.toISOString().slice(0, 10) };
      })
      .filter(Boolean);
  }
  function equityChart(paper, replay, bands) {
    if (!paper.length && !replay.length) {
      return '<div class="empty">No closed paper days yet. The chart starts after the first full UTC day.</div>';
    }
    const dates = Array.from(new Set(paper.concat(replay).map((p) => p.date))).sort();
    const at = new Map(dates.map((d, i) => [d, i]));
    const W = 680, h = 230, L = 56, R = 64, T = 12, B = 26, iw = W - L - R, ih = h - T - B;
    const n = dates.length - 1;
    const step = n > 0 ? iw / n : iw;
    const sx = (i) => (n > 0 ? L + (i / n) * iw : L + iw / 2);
    const vals = paper.concat(replay).map((p) => p.v);
    let mn = Math.min.apply(null, vals), mx = Math.max.apply(null, vals);
    const pad = (mx - mn) * 0.08 || Math.max(1, Math.abs(mx) * 0.01);
    mn -= pad; mx += pad;
    const sy = (v) => T + ih - ((v - mn) / (mx - mn)) * ih;
    let g = "";
    // downtime bands (grey) behind everything
    bands.forEach((b) => {
      const inside = dates.map((d, i) => (d >= b.from && d <= b.to ? i : -1)).filter((i) => i >= 0);
      if (!inside.length) return;
      const x0 = Math.max(L, sx(inside[0]) - step / 2), x1 = Math.min(L + iw, sx(inside[inside.length - 1]) + step / 2);
      g += '<rect x="' + x0.toFixed(1) + '" y="' + T + '" width="' + Math.max(2, x1 - x0).toFixed(1) + '" height="' + ih + '" fill="var(--tint-2)"/>';
    });
    ticksFor(mn, mx, 4).forEach((v) => {
      g += '<line x1="' + L + '" x2="' + (L + iw) + '" y1="' + sy(v).toFixed(1) + '" y2="' + sy(v).toFixed(1) + '" stroke="var(--border)"/>' +
        '<text class="ax" x="' + (L - 8) + '" y="' + (sy(v) + 3).toFixed(1) + '" text-anchor="end">' + esc(usdAxis(v)) + "</text>";
    });
    const xl = n > 0 ? [0, Math.round(n / 2), n].filter((v, i, a) => a.indexOf(v) === i) : [0];
    xl.forEach((i, k) => {
      const anchor = xl.length === 1 ? "middle" : k === 0 ? "start" : k === xl.length - 1 ? "end" : "middle";
      g += '<text class="ax" x="' + sx(i).toFixed(1) + '" y="' + (h - 6) + '" text-anchor="' + anchor + '">' + esc(dates[i]) + "</text>";
    });
    const ends = [];
    function path(series, stroke, width, dash, label) {
      if (!series.length) return "";
      const pts = series.map((p) => [sx(at.get(p.date)), sy(p.v)]);
      const d = pts.map((q, i) => (i ? "L" : "M") + q[0].toFixed(1) + " " + q[1].toFixed(1)).join("");
      const last = pts[pts.length - 1];
      ends.push({ y: last[1], label: label });
      return '<path d="' + d + '" fill="none" stroke="' + stroke + '" stroke-width="' + width + '"' + (dash ? ' stroke-dasharray="6 4"' : "") + "/>" +
        '<circle cx="' + last[0].toFixed(1) + '" cy="' + last[1].toFixed(1) + '" r="3" fill="' + stroke + '"/>';
    }
    // replay first (dashed navy tint) so paper (solid teal) sits on top
    const lines = path(replay, "var(--text-3)", 1.5, true, "Replay") + path(paper, "var(--teal)", 2, false, "Paper");
    ends.sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
    const labs = ends.map((e) => '<text class="lbl" x="' + (L + iw + 8) + '" y="' + (e.y + 4).toFixed(1) + '">' + e.label + "</text>").join("");
    return '<svg viewBox="0 0 ' + W + " " + h + '" role="img" aria-label="Paper equity against the replay of the same days">' + g + lines + labs + "</svg>";
  }

  // ---------- Paper trading view ----------
  function renderStrip(s, st) {
    const parts = [chip(st.key === "running" ? "Bot running · paper mode" : st.key === "paused" ? "Bot paused · paper mode" : st.label, st.cls)];
    if (s?.last_check) parts.push(chip("Last check " + hhmm(s?.last_check) + " UTC"));
    if (s?.next_check && st.key !== "stopped") parts.push(chip("Next check " + hhmm(s?.next_check) + " UTC"));
    if (s?.next_rebalance && st.key !== "stopped") parts.push(chip("Next rebalance " + hhmm(s?.next_rebalance) + " UTC · " + until(s?.next_rebalance)));
    const pr = isObj(s?.protocol) ? s.protocol : null;
    if (pr && num(pr.day_n) !== null && num(pr.length_days) !== null) parts.push(chip("Day " + pr.day_n + " of " + pr.length_days + " · paper test"));
    else if (num(s?.day_n) !== null) parts.push(chip("Day " + s?.day_n + " of paper period"));
    $("strip").innerHTML = parts.join("");
  }

  function renderNeeds(s) {
    const items = arr(s?.needs_you).filter(isObj);
    const card = $("needs");
    card.hidden = items.length === 0;
    $("needs-count").textContent = items.length + " open";
    $("needs-list").innerHTML = items
      .map((x) => '<div class="qi"><span class="mark"></span><div><div class="ttl">' + txt(x.text) + '</div><div class="why">' + txt(x.kind) + "</div></div></div>")
      .join("");
    const count = $("nav-count");
    count.hidden = items.length === 0;
    count.textContent = String(items.length);
  }

  function renderKpis(s) {
    const stats = s?.stats;
    const today = num(s?.today_return), limit = num(s?.loss_limit);
    let meter = "";
    if (today !== null && limit !== null && limit > 0) {
      const used = Math.min(1, Math.max(0, -today) / limit);
      meter = '<div class="meter" role="img" aria-label="Share of the daily loss limit used"><i style="width:' + (used * 100).toFixed(1) + '%"></i></div>';
    }
    const pos = isObj(s?.positions) ? s?.positions : null;
    const posText = pos && Object.keys(pos).length
      ? Object.keys(pos).map((k) => esc(coin(k)) + " " + signedInt(pos[k])).join(" · ")
      : DASH;
    const cap = num(research?.costs_risk?.gross_cap);
    const tgt = num(s?.target_exposure);
    const expSub = [tgt !== null ? "target " + times(tgt) : null, cap !== null ? "cap " + fx(cap, 0) + "×" : null].filter(Boolean).join(" · ");
    $("kpis").innerHTML =
      '<div class="card kpi"><span class="lab">Paper equity</span><span class="val">' + usd(s?.equity, 0) + '</span><span class="sub">' +
        (num(stats?.return) !== null ? pct(stats?.return) + " since start" : DASH) + (num(s?.start_capital) !== null ? " · from " + usd(s?.start_capital, 0) : "") + "</span></div>" +
      '<div class="card kpi"><span class="lab">Today vs ' + (limit !== null ? pctU(limit, 0) : DASH) + ' limit</span><span class="val">' + pct(today) + "</span>" + meter + "</div>" +
      '<div class="card kpi"><span class="lab">Position</span><span class="val sm">' + posText + '</span><span class="sub">nano contracts</span></div>' +
      '<div class="card kpi"><span class="lab">Exposure</span><span class="val">' + times(s?.exposure) + '</span><span class="sub">' + (expSub || DASH) + "</span></div>";
  }

  function renderChart(s) {
    const cmp = s?.comparison;
    const paper = cleanSeries(s?.equity_series);
    const replay = cleanSeries(cmp?.replay_equity);
    $("chart").innerHTML = equityChart(paper, replay, downtimeBands(s?.downtime_periods, s?.events));
  }

  function describe(e) {
    const k = e.kind;
    if (k === "fill") {
      const n = num(e.contracts);
      const side = n === null ? "filled" : n > 0 ? "bought" : "sold";
      const qty = n === null ? DASH : Math.abs(n);
      return "Fill · " + side + " " + qty + " " + esc(coin(e.symbol || "")) + " contract" + (qty === 1 ? "" : "s") + " at " + usd(e.price, 2) + " · fee " + usd(e.fee, 2);
    }
    if (k === "target") {
      const w = isObj(e.weights) ? e.weights : {};
      const parts = Object.keys(w).map((s) => esc(coin(s)) + " " + (num(w[s]) === null ? DASH : minus((w[s] >= 0 ? "+" : "") + w[s].toFixed(2))));
      return "New target · " + (parts.join(" · ") || DASH) + " of equity";
    }
    if (k === "downtime") return "Downtime · " + txt(e.missed) + " checks missed (" + hhmm(e.from) + " to " + hhmm(e.to) + " UTC). Not replayed.";
    if (k === "stale") return "Data stale · latest candle " + txt(e.age_bars) + " bars old. No new orders.";
    if (k === "loss_limit") return "Daily loss limit hit · equity " + usd(e.equity, 2) + ". Flat until the next target.";
    if (k === "command") {
      let t = "Command · " + txt(e.cmd);
      if (e.deferred) t += " (applies after the flatten)";
      if (e.applied_after_flatten) t += " (applied after the flatten)";
      return t;
    }
    if (k === "check") return e.error ? "Check problem · " + txt(e.error) : "Check";
    if (k === "start") return e.first ? "Paper period started" : "Bot started from saved state";
    if (k === "stop") return "Bot stopped";
    return txt(k);
  }

  function renderEvents(s) {
    const evs = arr(s?.events).filter(isObj).slice(-10).reverse();
    $("events").innerHTML = evs.length
      ? evs.map((e) => '<div class="fe"><time title="' + txt(e.ts) + '">' + mdhm(e.ts) + "</time><div>" + describe(e) + "</div></div>").join("")
      : '<p class="na-t">No events yet.</p>';
  }

  function checkValue(c) {
    const v = c.value;
    if (c.unit === "flag") return v ? "open" : "none";
    if (num(v) === null) return DASH;
    if (c.unit === "corr") return fx(v, 2) + " (need ≥ " + fx(c.threshold, 2) + ")";
    if (c.unit === "pct") return pctU(v, 1) + " (limit " + pctU(c.threshold, 0) + ")";
    if (c.unit === "pct100") return fx(v, 1) + "% (need ≥ " + fx(c.threshold, 0) + "%)";
    return txt(v);
  }

  function renderProtocol(s) {
    const pr = isObj(s?.protocol) ? s.protocol : null;
    const card = $("ptest");
    card.hidden = !pr;
    if (!pr) return;
    const end = typeof pr.end === "string" ? pr.end.slice(0, 10) : DASH;
    $("ptest-sub").textContent = (pr.complete ? "Ended " : "Ends ") + end + " · rules fixed " + (pr.decided_on || DASH);
    const label = { pass: ["pass", "ok"], pending: ["pending", ""], fail: ["fail", "down"] };
    $("ptest-checks").innerHTML = arr(pr.checks).filter(isObj).map((c) => {
      const l = label[c.status] || [txt(c.status), ""];
      return "<dt>" + esc(c.label || c.id) + "<small>" + checkValue(c) + "</small></dt><dd>" + chip(l[0], l[1]) + "</dd>";
    }).join("");
  }

  function renderPositions(s) {
    const rows = arr(s?.positions_detail).filter(isObj);
    $("positions").innerHTML = rows.length
      ? '<div class="tbl-wrap"><table><thead><tr><th>Coin</th><th class="r">Target</th><th class="r">Ideal</th><th class="r">Held</th><th class="r">Entry</th><th class="r">Mark</th><th class="r">Unrealised</th><th class="r">Last funding</th></tr></thead><tbody>' +
        rows.map((r) => "<tr><td>" + esc(coin(r.symbol || "")) + '</td><td class="r num">' + pct(r.target_weight) +
          '</td><td class="r num">' + (num(r.ideal_contracts) === null ? DASH : minus(fx(r.ideal_contracts, 2))) +
          '</td><td class="r num">' + signedInt(r.contracts) +
          '</td><td class="r num">' + (r.contracts ? usd(r.entry, 2) : DASH) +
          '</td><td class="r num">' + usd(r.mark, 2) +
          '</td><td class="r num">' + (r.contracts ? usdSigned(r.unrealized_usd, 2) : DASH) +
          '</td><td class="r num">' + (num(r.last_funding_rate) === null ? DASH : minus(fx(r.last_funding_rate * 100, 4)) + "%") + "</td></tr>").join("") +
        "</tbody></table></div>"
      : '<p class="na-t">No positions yet.</p>';
  }

  function renderSummary(s) {
    const stats = s?.stats;
    const cmp = s?.comparison;
    const uptime = num(stats?.uptime_pct);
    const rows = [
      ["Return", pct(stats?.return)],
      ["Worst drawdown", pctU(stats?.max_drawdown)],
      ["Fees paid", usd(stats?.fees_paid, 2)],
      ["Funding paid", usd(stats?.funding_paid, 2)],
      ["Loss-limit days", txt(num(stats?.loss_limit_days))],
      ["Uptime", uptime === null ? DASH : uptime.toFixed(0) + "%"],
    ];
    if (isObj(cmp)) {
      rows.push(
        ["Matches replay", num(cmp?.corr) === null ? DASH : fx(cmp?.corr, 2) + " corr"],
        ["Gap vs replay", num(cmp?.gap_usd) === null ? DASH : usdSigned(cmp?.gap_usd, 2) + " · " + pct(cmp?.gap_pct, 2)],
        ["Days compared", txt(num(cmp?.days))],
        ["Days with downtime or manual action", txt(num(cmp?.days_with_downtime_or_manual))]);
    } else {
      rows.push(["Replay comparison", NA]);
    }
    $("summary").innerHTML = rows.map((r) => "<dt>" + r[0] + "</dt><dd>" + r[1] + "</dd>").join("");
  }

  function renderControls(st, s) {
    const stopped = st.key === "stopped";
    // Pause/Resume need a known paused state; with no snapshot there is none to act on.
    const known = s?.status === "running" || s?.status === "paused";
    const paused = s?.paused === true || s?.status === "paused";
    const pause = $("btn-pause"), resume = $("btn-resume");
    pause.hidden = paused;
    resume.hidden = !paused;
    // after a sent pause/resume, hold both until the snapshot shows the change (or 15 s)
    if (pending && (Date.now() > pending.until || paused !== pending.wasPaused)) pending = null;
    pause.disabled = stopped || !known || busy || pending !== null;
    resume.disabled = stopped || !known || busy || pending !== null;
    syncConfirm("flatten");
    syncConfirm("stop");
  }

  function renderPaper() {
    const s = snap;
    const st = statusOf(s);
    renderStrip(s, st);
    renderNeeds(s);
    renderKpis(s);
    renderChart(s);
    renderEvents(s);
    renderSummary(s);
    renderProtocol(s);
    renderPositions(s);
    renderControls(st, s);
    const ll = num(s?.loss_limit);
    $("ll-pct").textContent = ll === null ? "3%" : pctU(ll, 0);
    const g = $("guard-bot");
    g.textContent = st.label.toLocaleLowerCase("en-US");
    g.className = "chip" + (st.cls ? " " + st.cls : "");
    const cap = num(s?.start_capital);
    $("brand-sub").textContent = "cryptobt · paper trading" + (cap !== null ? " · " + usd(cap, 0) : "");
  }

  // ---------- controls ----------
  let busy = false;
  let pending = null;  // {wasPaused, until} after a 202 for pause or resume
  const PENDING_MS = 15000;
  function currentStatus() {
    return statusOf(snap);
  }
  function syncConfirm(cmd) {
    const input = $("in-" + cmd), btn = $("btn-" + cmd);
    const want = CONFIRM[cmd];
    btn.disabled = !(input.value === want) || busy || currentStatus().key === "stopped";
  }
  function showResult(msg) {
    $("ctl-result").textContent = msg;
  }
  async function send(cmd) {
    if (busy) return;
    const body = { cmd: cmd };
    if (CONFIRM[cmd]) {
      const input = $("in-" + cmd);
      if (input.value !== CONFIRM[cmd]) return;
      body.confirm = CONFIRM[cmd];
    }
    busy = true;
    renderControls(currentStatus(), snap);
    showResult("Sending " + cmd + "…");
    try {
      const r = await fetch("/api/command", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Dashboard-Key": KEY },
        body: JSON.stringify(body),
      });
      if (r.status === 202) {
        if (cmd === "pause" || cmd === "resume") {
          pending = { wasPaused: snap?.paused === true || snap?.status === "paused", until: Date.now() + PENDING_MS };
          setTimeout(() => renderControls(currentStatus(), snap), PENDING_MS + 50);
        }
        showResult("Sent. The bot will act within a few seconds (" + cmd + ").");
      } else {
        let detail = "";
        try { detail = await r.text(); } catch (e) { detail = ""; }
        showResult("Not sent (" + r.status + "): " + (detail || r.statusText || "request refused"));
      }
    } catch (e) {
      showResult("Not sent: the dashboard server could not be reached.");
    } finally {
      if (CONFIRM[cmd]) $("in-" + cmd).value = "";
      busy = false;
      renderControls(currentStatus(), snap);
    }
  }
  function wireControls() {
    $("btn-pause").addEventListener("click", () => send("pause"));
    $("btn-resume").addEventListener("click", () => send("resume"));
    ["flatten", "stop"].forEach((cmd) => {
      $("in-" + cmd).addEventListener("input", () => syncConfirm(cmd));
      $("btn-" + cmd).addEventListener("click", () => send(cmd));
    });
  }

  // ---------- research views ----------
  function viewHead(title, sub) {
    return '<div class="head"><div><h1>' + esc(title) + "</h1><p>" + esc(sub) + "</p></div></div>";
  }
  function failedNote() {
    return researchFailed ? '<p class="note">Research results could not be loaded. Reload the page to try again.</p>' : "";
  }

  function vOverview() {
    const ov = research?.overview;
    let h = viewHead("Overview", "Where the research pipeline stands, from the variant search to the Coinbase basis check.") + failedNote();
    const stages = arr(ov?.stages).filter(isObj);
    if (stages.length) {
      h += '<section class="card"><div class="card-h"><h2>Pipeline</h2><p>A stage is done when its result file exists</p></div><div class="pipe" style="--n:' + stages.length + '">' +
        stages.map((s) => '<div class="step ' + (s.status === "done" ? "done" : "") + '"><div class="row"><span class="node">' + (s.status === "done" ? "✓" : "") +
          '</span><span class="line"></span></div><div class="t">' + txt(s.label) + '</div><div class="d">' + (s.status === "done" ? "done" : "not yet") + "</div></div>").join("") +
        "</div></section>";
    } else {
      h += naCard("Pipeline");
    }
    const head = ov?.headline;
    const cards = [["s1_hp_trend", "S1 HP trend · holdout"], ["combination", "Combination · holdout"]].map(([k, title]) => {
      const v = isObj(head) ? head[k] : null;
      if (!isObj(v)) return naCard(title);
      const vals = isObj(v.values) ? v.values : {};
      const badge = v.passed === true ? chip(v.label || "pass", "ok") : v.passed === false ? chip(v.label || "fail", "off") : chip(v.label || DASH);
      return '<section class="card"><div class="card-h"><h2>' + esc(title) + "</h2>" + badge + '</div><dl class="kv">' +
        (Object.keys(vals).map((m) => "<dt>" + esc(humanize(m)) + "</dt><dd>" + metric(m, vals[m]) + "</dd>").join("") || "<dt>Values</dt><dd>" + DASH + "</dd>") + "</dl></section>";
    });
    h += '<div class="grid g-2">' + cards.join("") + "</div>";
    const fz = ov?.freeze;
    h += isObj(fz)
      ? '<section class="card"><div class="card-h"><h2>Freeze</h2>' + chip("frozen", "ok") + '</div><dl class="kv"><dt>Frozen at</dt><dd>' + txt(fz.frozen_at) +
        "</dd><dt>Commit</dt><dd>" + txt(fz.commit) + "</dd><dt>SHA-256</dt><dd>" + (typeof fz.sha256 === "string" ? esc(fz.sha256.slice(0, 16)) + "…" : DASH) + "</dd></dl></section>"
      : naCard("Freeze");
    return h;
  }

  function vStrategies() {
    const st = research?.strategies;
    let h = viewHead("Strategies", "Each strategy's chosen variant and its validation result, from selected.json and the variant log.") + failedNote();
    const rows = arr(st?.rows).filter(isObj);
    if (!rows.length) return h + naCard("Strategies");
    h += '<section class="card"><div class="card-h"><h2>Validation</h2><p>Development and validation only</p></div><div class="tbl-wrap"><table><thead><tr>' +
      '<th>Strategy</th><th>Status</th><th class="r">Return</th><th class="r">Worst DD</th><th>Checks</th><th class="r">Variants logged</th><th class="r">Chosen</th><th>Params</th></tr></thead><tbody>' +
      rows.map((r) => {
        const val = isObj(r.validation) ? r.validation : {};
        const vals = isObj(val.values) ? val.values : {};
        const checks = isObj(val.checks) ? val.checks : {};
        const ck = Object.keys(checks).map((c) => '<span class="cell ' + (checks[c] === true ? "p" : checks[c] === false ? "f" : "l") + '" title="' + esc(humanize(c)) + '">' + (checks[c] === true ? "✓" : checks[c] === false ? "–" : "·") + "</span>").join(" ");
        const status = typeof r.status === "string" ? r.status : null;
        const badge = status === null ? DASH : /^validated|selected|frozen/.test(status) ? chip(status.replace(/_/g, " "), "ok") : /killed/.test(status) ? chip(status.replace(/_/g, " "), "off") : chip(status.replace(/_/g, " "));
        return "<tr><td class=\"sname\"><b>" + txt(r.name) + "</b></td><td>" + badge + '</td><td class="r num">' + pct(vals.total_return) + '</td><td class="r num">' + pctU(vals.max_drawdown) +
          "</td><td>" + (ck || DASH) + '</td><td class="r num">' + txt(num(r.n_variants)) + '</td><td class="r num">' + (num(r.variant_id) === null ? DASH : "v" + r.variant_id) + '</td><td class="idc">' + params(r.params) + "</td></tr>";
      }).join("") + "</tbody></table></div></section>";
    const c = st?.combination;
    if (isObj(c)) {
      const w = isObj(c.weights) ? c.weights : {};
      const keys = Object.keys(w);
      h += '<section class="card"><div class="card-h"><h2>Combination weights</h2>' + chip(String(c.status || DASH).replace(/_/g, " "), c.status === "fitted" ? "ok" : "") + "</div>" +
        '<p class="note" style="margin-bottom:12px">Fit on ' + txt(c.fit_period) + "</p>" +
        (keys.length ? '<dl class="kv">' + keys.map((k) => "<dt>" + esc(k) + "</dt><dd>" + pctU(w[k], 0) + "</dd>").join("") + "</dl>" : '<p class="na-t">' + NA + "</p>") + "</section>";
    } else {
      h += naCard("Combination weights");
    }
    return h;
  }

  const CHECK_LABELS = {
    holdout_profitable: "Holdout profit", beats_buyhold_sharpe: "Beats BTC hold", beats_ma_sharpe: "Beats MA trend",
    drawdown_ok: "Drawdown OK", ex_best_month_profitable: "No lucky month", regimes_ok: "2 of 3 regimes", survives_2x: "2× costs",
  };
  function vVerdict() {
    const vd = research?.verdict;
    let h = viewHead("Verdict", "Every pass-bar test for each strategy on the holdout, from holdout_verdicts.json.") + failedNote();
    const rows = arr(vd?.rows).filter(isObj);
    if (!rows.length) return h + naCard("Pass-bar matrix");
    const cols = [];
    Object.keys(CHECK_LABELS).forEach((k) => { if (rows.some((r) => isObj(r.checks) && k in r.checks)) cols.push(k); });
    rows.forEach((r) => { if (isObj(r.checks)) Object.keys(r.checks).forEach((k) => { if (cols.indexOf(k) < 0) cols.push(k); }); });
    h += '<section class="card"><div class="card-h"><h2>Pass-bar matrix</h2><div class="legend"><span><span class="cell p">✓</span>passes</span><span><span class="cell f">–</span>fails</span><span><span class="cell l">·</span>not tested</span></div></div>' +
      '<div class="tbl-wrap"><table><thead><tr><th>Strategy</th>' + cols.map((c) => '<th class="c">' + esc(CHECK_LABELS[c] || humanize(c)) + "</th>").join("") +
      '<th class="r">Sharpe</th><th class="r">Return</th><th class="r">Worst DD</th><th>Verdict</th></tr></thead><tbody>' +
      rows.map((r) => {
        const checks = isObj(r.checks) ? r.checks : {};
        const v = isObj(r.values) ? r.values : {};
        const sh = "holdout_sharpe" in v ? v.holdout_sharpe : v.sharpe;
        const ret = "holdout_total_return" in v ? v.holdout_total_return : v.total_return;
        const dd = "holdout_max_drawdown" in v ? v.holdout_max_drawdown : v.max_drawdown;
        const badge = r.passed === true ? chip(r.label || "pass", "ok") : r.passed === false ? chip(r.label || "fail", "off") : chip(r.label || DASH);
        return '<tr class="' + (r.passed === true || r.passed === false ? "" : "ref") + '"><td class="sname"><b>' + txt(r.name) + "</b>" +
          (isObj(r.weights) ? "<span>" + Object.keys(r.weights).map((k) => esc(k) + " " + pctU(r.weights[k], 0)).join(" · ") + "</span>" : "") + "</td>" +
          cols.map((c) => { const x = checks[c]; const k = x === true ? "p" : x === false ? "f" : "l"; return '<td class="c"><span class="cell ' + k + '">' + (k === "p" ? "✓" : k === "f" ? "–" : "·") + "</span></td>"; }).join("") +
          '<td class="r num">' + fx(sh, 2) + '</td><td class="r num">' + pct(ret) + '</td><td class="r num">' + pctU(dd) + "</td><td>" + badge + "</td></tr>";
      }).join("") + "</tbody></table></div></section>";
    arr(vd?.evidence).filter(isObj).forEach((e) => { h += evidenceCard(e); });
    return h;
  }

  // How strong the case for a passed strategy is, from numbers already recorded. Facts only.
  function evidenceCard(e) {
    const val = isObj(e.validation) ? e.validation : {};
    const reg = isObj(e.regimes) ? e.regimes : {};
    const rows = [
      ["Holdout return · Sharpe", pct(e.holdout_total_return) + " · " + fx(e.holdout_sharpe, 2) + (num(e.buyhold_sharpe) !== null ? "<small>BTC buy and hold Sharpe " + fx(e.buyhold_sharpe, 2) + "</small>" : "")],
      ["Deflated Sharpe (as reported)", fx(e.deflated_sharpe, 2) + "<small>over " + txt(num(e.n_trials)) + " variants of this strategy</small>"],
      ["Variants tried across all strategies", txt(num(e.n_variants_total)) + (num(e.combination_deflated_sharpe) !== null ? "<small>the combination, judged over " + txt(num(e.combination_n_trials)) + ", had a deflated Sharpe of " + fx(e.combination_deflated_sharpe, 2) + "</small>" : "")],
      ["2024 validation", pct(val.total_return) + " · worst drawdown " + pctU(val.max_drawdown)],
    ].concat(Object.keys(reg).map((k) => ["Regime · " + esc(k), pct(reg[k])]));
    return '<section class="card"><div class="card-h"><h2>Evidence · ' + txt(e.strategy) + "</h2><p>Recorded numbers only; nothing here is recomputed</p></div>" +
      '<dl class="kv">' + rows.map((r) => "<dt>" + r[0] + "</dt><dd>" + r[1] + "</dd>").join("") + "</dl></section>";
  }

  function monthsBetween(a, b) {
    const out = [];
    let y = +a.slice(0, 4), m = +a.slice(5, 7);
    const ye = +b.slice(0, 4), me = +b.slice(5, 7);
    while ((y < ye || (y === ye && m <= me)) && out.length < 600) {
      out.push(y + "-" + String(m).padStart(2, "0"));
      m += 1; if (m > 12) { m = 1; y += 1; }
    }
    return out;
  }
  function vData() {
    const d = research?.data;
    let h = viewHead("Data", "15-minute candles in the local data cache, and how far Binance prices sit from Coinbase.") + failedNote();
    const syms = isObj(d?.symbols) ? d?.symbols : null;
    if (syms && Object.keys(syms).length) {
      const names = Object.keys(syms).sort();
      const firsts = names.map((s) => syms[s]?.first).filter((x) => typeof x === "string").sort();
      const lasts = names.map((s) => syms[s]?.last).filter((x) => typeof x === "string").sort();
      const ms = firsts.length && lasts.length ? monthsBetween(firsts[0], lasts[lasts.length - 1]) : [];
      h += '<div class="grid g-3">' +
        '<div class="card kpi"><span class="lab">Symbols cached</span><span class="val">' + names.length + '</span><span class="sub">' + names.map(esc).join(" · ") + "</span></div>" +
        '<div class="card kpi"><span class="lab">First month</span><span class="val">' + txt(firsts[0]) + '</span><span class="sub">earliest symbol</span></div>' +
        '<div class="card kpi"><span class="lab">Latest month</span><span class="val">' + txt(lasts[lasts.length - 1]) + '</span><span class="sub">latest file in the cache</span></div></div>';
      if (ms.length) {
        const rows = names.map((s) => {
          const have = new Set(arr(syms[s]?.months));
          return '<span class="sym">' + esc(s) + '</span><div class="cells" style="--n:' + ms.length + '">' + ms.map((m) => '<i class="' + (have.has(m) ? "" : "na") + '" title="' + esc(s + " " + m) + '"></i>').join("") + "</div>";
        }).join("");
        const axis = ms.map((m) => "<span>" + (m.endsWith("-01") || ms.length <= 12 ? esc(m.endsWith("-01") ? m.slice(0, 4) : m.slice(5)) : "") + "</span>").join("");
        h += '<section class="card"><div class="card-h"><h2>Coverage by month</h2><p>Each cell is one month file of 15-minute candles</p></div><div class="cov">' + rows +
          '<span></span><div class="covx" style="--n:' + ms.length + '">' + axis + "</div></div>" +
          '<div class="keys"><span><i></i>file present</span><span><i class="na"></i>missing</span></div></section>';
      }
    } else {
      h += naCard("Coverage by month");
    }
    const b = d?.basis;
    if (isObj(b)) {
      const bs = isObj(b.symbols) ? b.symbols : {};
      h += '<section class="card"><div class="card-h"><h2>Binance vs Coinbase basis</h2>' + chip(String(b.status || DASH), b.status === "ok" ? "ok" : "") + "</div>" +
        '<p class="note" style="margin-bottom:12px">Daily price gap since ' + txt(b.since) + ", in basis points</p>" +
        '<div class="tbl-wrap"><table><thead><tr><th>Coin</th><th>Coinbase product</th><th class="r">Mean |gap|</th><th class="r">95th pct |gap|</th><th class="r">Days</th></tr></thead><tbody>' +
        (Object.keys(bs).map((k) => { const r = isObj(bs[k]) ? bs[k] : {}; return "<tr><td>" + esc(k) + '</td><td class="idc">' + txt(r.product_id) + '</td><td class="r num">' + bps(r.mean_abs_bps) + '</td><td class="r num">' + bps(r.p95_abs_bps) + '</td><td class="r num">' + txt(num(r.n_days)) + "</td></tr>"; }).join("") ||
          '<tr><td colspan="5" class="na-t">' + NA + "</td></tr>") + "</tbody></table></div></section>";
    } else {
      h += naCard("Binance vs Coinbase basis");
    }
    return h;
  }

  function vRisk() {
    const c = research?.costs_risk;
    let h = viewHead("Costs & risk", "The cost model and risk rules the paper bot and every backtest share, read from config.py.") + failedNote();
    if (!isObj(c)) return h + naCard("Cost model") + naCard("Risk rules");
    const fees = isObj(c.taker_fee_bps) ? c.taker_fee_bps : {};
    h += '<div class="grid g-2"><section class="card"><div class="card-h"><h2>Cost model</h2></div><dl class="kv">' +
      Object.keys(fees).map((k) => "<dt>Taker fee · " + esc(coin(k)) + "<small>per fill, all-in</small></dt><dd>" + bps(fees[k]) + "</dd>").join("") +
      "<dt>Commission<small>minimum " + usd(c.commission_min_usd, 2) + " per contract</small></dt><dd>" + bps(c.commission_bps) + "</dd>" +
      "<dt>Exchange fee<small>per contract</small></dt><dd>" + usd(c.exchange_fee_usd, 2) + "</dd>" +
      "<dt>Slippage</dt><dd>" + bps(c.slippage_bps) + "</dd>" +
      "<dt>Stress multiplier</dt><dd>" + (num(c.cost_stress_multiplier) === null ? DASH : fx(c.cost_stress_multiplier, 1) + "×") + "</dd></dl></section>" +
      '<section class="card"><div class="card-h"><h2>Risk rules</h2>' + chip("enforced in engine", "ok") + '</div><dl class="kv">' +
      "<dt>Volatility target<small>per year, equal risk per coin</small></dt><dd>" + pctU(c.target_vol, 0) + "</dd>" +
      "<dt>Gross leverage cap</dt><dd>" + (num(c.gross_cap) === null ? DASH : fx(c.gross_cap, 1) + "×") + "</dd>" +
      "<dt>Daily loss limit<small>flat for the rest of the UTC day</small></dt><dd>" + pctU(c.daily_loss_limit, 0) + "</dd>" +
      "<dt>Worst drawdown allowed</dt><dd>" + pctU(c.max_drawdown_limit, 0) + "</dd>" +
      "<dt>Paper capital</dt><dd>" + usd(c.paper_capital, 0) + "</dd></dl></section></div>";
    return h;
  }

  function vReadiness() {
    const r = research?.readiness;
    let h = viewHead("Go-live readiness", "What has to be true before anything trades live. Real order placement is not built in this project.") + failedNote();
    if (!isObj(r)) return h + naCard("Stage 3 replay") + naCard("Checklist to live trading");
    const yes = (x) => (x === true ? chip("yes", "ok") : x === false ? chip("no", "off") : DASH);
    h += '<div class="grid g-main"><section class="card"><div class="card-h"><h2>Checklist to live trading</h2><p>Nothing here is marked done by the dashboard</p></div><div class="checks">' +
      (arr(r.checklist).filter(isObj).map((c) => '<div class="ck"><span class="ic"></span><div>' + txt(c.text) + "</div>" + chip(c.status === "todo" ? "to do" : String(c.status || DASH)) + "</div>").join("") || '<p class="na-t">' + NA + "</p>") +
      "</div></section>" +
      '<section class="card"><div class="card-h"><h2>Stage 3 replay</h2></div><dl class="kv">' +
      "<dt>Strategy</dt><dd>" + txt(r.strategy) + "</dd>" +
      "<dt>Params</dt><dd>" + params(r.params) + "</dd>" +
      "<dt>Minimum capital<small>whole contracts</small></dt><dd>" + usd(r.min_capital, 0) + "</dd>" +
      "<dt>Drawdown within limit at $500</dt><dd>" + yes(r.drawdown_500_ok) + "</dd>" +
      "<dt>Replay tracks the harness</dt><dd>" + yes(r.reference_tracks) + "</dd>" +
      "<dt>Drawdown limit</dt><dd>" + pctU(r.max_drawdown_limit, 0) + "</dd>" +
      "<dt>Capital grid</dt><dd>" + (arr(r.capital_grid).map((x) => usd(x, 0)).join(" · ") || DASH) + "</dd>" +
      "<dt>Generated</dt><dd>" + txt(r.generated_at) + "</dd></dl></section></div>";
    const runs = arr(r.runs).filter(isObj);
    h += runs.length
      ? '<section class="card"><div class="card-h"><h2>Replay runs</h2><p>Reference rows use the research capital</p></div><div class="tbl-wrap"><table><thead><tr>' +
        '<th>Period</th><th class="r">Capital</th><th class="r">Return</th><th class="r">Worst DD</th><th class="r">Daily Sharpe</th><th class="r">Fees</th><th class="r">Funding</th><th class="r">Loss-limit days</th><th class="r">Tracking corr</th><th>Tracks</th></tr></thead><tbody>' +
        runs.map((x) => {
          const t = isObj(x.tracking) ? x.tracking : {};
          return '<tr class="' + (x.reference ? "ref" : "") + '"><td>' + txt(x.period) + (x.reference ? ' <span class="note">reference</span>' : "") + '</td><td class="r num">' + usd(x.capital, 0) +
            '</td><td class="r num">' + pct(x.total_return) + '</td><td class="r num">' + pctU(x.max_drawdown) + '</td><td class="r num">' + fx(x.daily_sharpe, 2) +
            '</td><td class="r num">' + usd(x.fees_paid, 2) + '</td><td class="r num">' + usd(x.funding_paid, 2) + '</td><td class="r num">' + txt(num(x.loss_limit_days)) +
            '</td><td class="r num">' + fx(t.corr, 2) + "</td><td>" + yes(t.tracks) + "</td></tr>";
        }).join("") + "</tbody></table></div></section>"
      : naCard("Replay runs");
    return h;
  }

  const RENDER = { overview: vOverview, strategies: vStrategies, verdict: vVerdict, data: vData, risk: vRisk, readiness: vReadiness };
  function renderResearch() {
    Object.keys(RENDER).forEach((v) => {
      const el = document.querySelector('[data-view="' + v + '"]');
      try {
        el.innerHTML = RENDER[v]();
      } catch (e) {
        el.innerHTML = viewHead(v, "") + naCard("This view");
      }
    });
  }

  // ---------- routing ----------
  function show(view) {
    const v = VIEWS.indexOf(view) >= 0 ? view : DEFAULT_VIEW;
    document.querySelectorAll("[data-view]").forEach((el) => { el.hidden = el.getAttribute("data-view") !== v; });
    document.querySelectorAll("[data-nav]").forEach((a) => {
      if (a.getAttribute("data-nav") === v) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
    try { localStorage.setItem(VIEW_KEY, v); } catch (e) { /* storage blocked: fine */ }
  }
  function route() {
    const h = location.hash.slice(1);
    show(VIEWS.indexOf(h) >= 0 ? h : DEFAULT_VIEW);
  }

  // ---------- fetching ----------
  function note(msg) {
    const el = $("fetch-note");
    el.hidden = !msg;
    el.textContent = msg || "";
  }
  async function getJSON(url) {
    const r = await fetch(url, { credentials: "same-origin", cache: "no-store" });
    if (r.status === 403) throw new Error("key");
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  }
  async function pollPaper() {
    try {
      snap = await getJSON("/api/paper");
      note("");
      $("updated").textContent = "updated " + new Date().toISOString().slice(11, 19) + " UTC";
    } catch (e) {
      note(e.message === "key"
        ? "The dashboard key cookie is missing or out of date. Open the URL printed by python -m cryptobt paper dashboard again."
        : "Couldn't refresh paper data (" + e.message + "). Showing the last data received; retrying every 5 seconds.");
    }
    try { renderPaper(); } catch (e) { note("Couldn't draw the paper view: " + e.message); }
    setTimeout(pollPaper, POLL_MS);
  }
  async function loadResearch() {
    try {
      research = await getJSON("/api/research");
      researchFailed = false;
    } catch (e) {
      research = null;
      researchFailed = true;
    }
    renderResearch();
    try { renderPaper(); } catch (e) { /* the next poll redraws */ }
  }

  function init() {
    wireControls();
    let start = location.hash.slice(1);
    if (VIEWS.indexOf(start) < 0) {
      try { start = localStorage.getItem(VIEW_KEY) || DEFAULT_VIEW; } catch (e) { start = DEFAULT_VIEW; }
    }
    window.addEventListener("hashchange", route);
    if (VIEWS.indexOf(start) < 0) start = DEFAULT_VIEW;
    if (location.hash.slice(1) !== start) history.replaceState(null, "", "#" + start);
    show(start);
    renderResearch();
    renderPaper();
    loadResearch();
    pollPaper();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
