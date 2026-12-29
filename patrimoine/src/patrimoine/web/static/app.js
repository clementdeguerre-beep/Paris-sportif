/* Patrimoine — interface. Aucune bibliothèque externe : rendu HTML + graphiques SVG faits main.
   Tout texte venant des relevés (libellés…) passe par esc() ou textContent. */
"use strict";

// ====================================================================== outils
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

const NF0 = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 0 });
const NF1 = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 1 });
const NF2 = new Intl.NumberFormat("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const PCT = new Intl.NumberFormat("fr-FR", { style: "percent", maximumFractionDigits: 0 });
const PCT1 = new Intl.NumberFormat("fr-FR", { style: "percent", maximumFractionDigits: 1 });
const MINUS = "\u2212";
const NBSP = "\u00a0";

function eur(v, { cents = "auto", sign = false } = {}) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  v = Number(v);
  const a = Math.abs(v);
  const useCents = cents === true || (cents === "auto" && a < 100 && Math.round(a * 100) % 100 !== 0);
  const shown = useCents ? Math.round(a * 100) / 100 : Math.round(a);
  const neg = v < 0 && shown > 0;
  return (neg ? MINUS : sign && shown > 0 ? "+" : "") + (useCents ? NF2 : NF0).format(shown) + NBSP + "€";
}
function compactEur(v) {
  const a = Math.abs(v), s = v < 0 ? MINUS : "";
  if (a >= 1e6) return s + NF1.format(a / 1e6) + NBSP + "M€";
  if (a >= 1e4) return s + NF0.format(Math.round(a / 1e3)) + NBSP + "k€";
  return s + NF0.format(a) + NBSP + "€";
}
const pct = (x, digits = 0) => (x === null || x === undefined ? "—" : (digits ? PCT1 : PCT).format(x));
const signedPct = (x) => (x === null || x === undefined ? "—" : (x > 0 ? "+" : x < 0 ? MINUS : "") + PCT.format(Math.abs(x)));
const num = (v, d = 2) => (v === null || v === undefined ? "—" : new Intl.NumberFormat("fr-FR", { maximumFractionDigits: d }).format(v));

const DAY = 86400000;
function parseISO(s) { const [y, m, d] = String(s).slice(0, 10).split("-").map(Number); return new Date(y, (m || 1) - 1, d || 1); }
function isoToday() { const t = new Date(); return new Date(t.getTime() - t.getTimezoneOffset() * 60000).toISOString().slice(0, 10); }
function relDay(s) {
  const d = parseISO(s), t = new Date(); t.setHours(0, 0, 0, 0);
  const diff = Math.round((t - d) / DAY);
  if (diff === 0) return "Aujourd'hui";
  if (diff === 1) return "Hier";
  if (diff > 1 && diff < 7) return cap(d.toLocaleDateString("fr-FR", { weekday: "long" }));
  return d.toLocaleDateString("fr-FR", { day: "numeric", month: "short", ...(d.getFullYear() !== t.getFullYear() ? { year: "numeric" } : {}) });
}
const shortDate = (s) => (s ? parseISO(s).toLocaleDateString("fr-FR", { day: "numeric", month: "short", year: "numeric" }) : "—");
const monthLabel = (m) => parseISO(m + "-01").toLocaleDateString("fr-FR", { month: "long", year: "numeric" });
function relTime(iso) {
  if (!iso) return null;
  const diff = (Date.now() - new Date(iso).getTime()) / 60000;
  if (diff < 1) return "à l'instant";
  if (diff < 60) return `il y a ${Math.round(diff)} min`;
  if (diff < 1440) return `il y a ${Math.round(diff / 60)} h`;
  if (diff < 10080) return `il y a ${Math.round(diff / 1440)} j`;
  return `le ${shortDate(iso)}`;
}
function greeting() {
  const h = new Date().getHours();
  const word = h >= 5 && h < 18 ? "Bonjour" : "Bonsoir";
  const name = state.meta?.settings?.prenom?.trim();
  return name ? `${word} ${esc(name)}.` : `${word}.`;
}
function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
const toNumber = (v) => { if (v === "" || v === null || v === undefined) return null; const n = Number(String(v).replace(/\s/g, "").replace(",", ".")); return Number.isFinite(n) ? n : null; };

async function api(path, { method = "GET", body } = {}, retried = false) {
  const opts = { method, headers: { ...Verrou.authHeader() }, cache: "no-store" };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch { /* réponse vide */ }
  if (res.status === 401 && data && data.locked) {       // session expirée ou fermée : écran de verrouillage
    Verrou.expired();
    const err = new Error("Patrimoine est verrouillé.");
    err.silent = true;
    throw err;
  }
  if (res.status === 403 && data && data.confirm && !retried) {   // action sensible : PIN retapé, puis on recommence
    if (await askConfirmation()) return api(path, { method, body }, true);
    const err = new Error("Action annulée : code PIN non confirmé.");
    err.silent = true;
    throw err;
  }
  if (!res.ok) throw new Error((data && (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))) || `Erreur ${res.status}`);
  return data;
}

let toastTimer;
function toast(msg, kind = "") {
  const el = $("#toast");
  el.textContent = msg;
  el.className = `toast show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.className = "toast"), kind === "error" ? 6000 : 3500);
}
const fail = (err) => { if (!err || !err.silent) toast((err && err.message) || String(err), "error"); };

// ====================================================================== icônes (tracés maison, 24×24)
const ICONS = {
  grid: '<rect x="3.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.5"/>',
  receipt: '<path d="M6 3h12v18l-3-2-3 2-3-2-3 2z"/><path d="M9 8h6M9 12h6M9 16h3"/>',
  trending: '<path d="M3 17l6-6 4 4 8-8"/><path d="M14 7h7v7"/>',
  target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
  wallet: '<path d="M4 7h15a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h11"/><path d="M16 13.5h2"/>',
  sliders: '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
  upload: '<path d="M12 15V4M7 9l5-5 5 5"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
  download: '<path d="M12 4v11M7 10l5 5 5-5"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  sparkle: '<path d="M12 3l1.9 5.8L20 10l-6.1 1.2L12 17l-1.9-5.8L4 10l6.1-1.2z"/>',
  "chevron-left": '<path d="M15 6l-6 6 6 6"/>',
  "chevron-right": '<path d="M9 6l6 6-6 6"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17v.01"/>',
  check: '<path d="M5 12l5 5L20 7"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.01"/>',
  lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  "arrow-up": '<path d="M12 19V5M6 11l6-6 6 6"/>',
  "arrow-down": '<path d="M12 5v14M6 13l6 6 6-6"/>',
  file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>',
  briefcase: '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2M3 13h18"/>',
  "arrow-down-left": '<path d="M17 7L7 17M7 9v8h8"/>',
  home: '<path d="M4 11l8-7 8 7v9a1 1 0 0 1-1 1h-5v-6h-4v6H5a1 1 0 0 1-1-1z"/>',
  bolt: '<path d="M13 3L5 14h6l-1 7 8-11h-6z"/>',
  cart: '<path d="M3 4h2l2.4 11h10.2L20 8H6.2"/><circle cx="9" cy="19.5" r="1.5"/><circle cx="17" cy="19.5" r="1.5"/>',
  fork: '<path d="M7 3v8M5 3v4a2 2 0 0 0 4 0V3M7 11v10M17 3c-2.5 2-2.5 6 0 8v10"/>',
  train: '<rect x="5" y="3" width="14" height="14" rx="3"/><path d="M5 11h14M8 21l2-4M16 21l-2-4M9 14h.01M15 14h.01"/>',
  bag: '<path d="M5 8h14l-1 12H6z"/><path d="M9 8V6a3 3 0 0 1 6 0v2"/>',
  repeat: '<path d="M17 3l3 3-3 3"/><path d="M4 11V9a3 3 0 0 1 3-3h13"/><path d="M7 21l-3-3 3-3"/><path d="M20 13v2a3 3 0 0 1-3 3H4"/>',
  ticket: '<path d="M4 7a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v2a3 3 0 0 0 0 6v2a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-2a3 3 0 0 0 0-6z"/><path d="M13 5v14"/>',
  heart: '<path d="M12 20s-7-4.5-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.5-7 10-7 10z"/>',
  shield: '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/>',
  plane: '<path d="M3 13l18-7-5 15-3.5-5.5z"/><path d="M12.5 15.5L21 6"/>',
  dice: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8.5 8.5h.01M15.5 15.5h.01M15.5 8.5h.01M8.5 15.5h.01M12 12h.01"/>',
  landmark: '<path d="M3 10h18M12 3l9 5H3z"/><path d="M5 10v8M9.5 10v8M14.5 10v8M19 10v8M3 21h18"/>',
  bank: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 10h18M7 15h4"/>',
  cash: '<rect x="3" y="6" width="18" height="12" rx="2"/><circle cx="12" cy="12" r="2.5"/><path d="M6 9v.01M18 15v.01"/>',
  dots: '<path d="M6 12h.01M12 12h.01M18 12h.01"/>',
  piggy: '<path d="M5 11a6 5 0 0 1 11-3h2l1 2h1v4h-2l-1.5 2.5V19h-3v-1.5h-4V19h-3v-2.5A5 5 0 0 1 5 11z"/><path d="M14 10h.01"/>',
  swap: '<path d="M7 4L4 7l3 3M4 7h13M17 20l3-3-3-3M20 17H7"/>',
};
function icon(name, size = 18) {
  return `<svg class="icon" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ICONS.dots}</svg>`;
}

// ====================================================================== état et navigation
const state = {
  meta: null,
  month: null,
  page: "apercu",
  tx: { q: "", category: "", account: "", kind: "", allMonths: false, limit: 25 },
  txIndex: new Map(),
};
const PAGES = [
  { id: "apercu", label: "Vue d'ensemble", icon: "grid", render: renderOverview },
  { id: "depenses", label: "Dépenses", icon: "receipt", render: renderSpending },
  { id: "investissements", label: "Investissements", icon: "trending", render: renderInvestments },
  { id: "objectifs", label: "Objectifs", icon: "target", render: renderGoals },
  { id: "comptes", label: "Comptes", icon: "wallet", render: renderAccounts },
  { id: "reglages", label: "Réglages", icon: "sliders", render: renderSettings },
];
const main = () => $("#main");
const catById = (id) => state.meta?.categories.find((c) => c.id === id);
const catIcon = (id) => catById(id)?.icon || "dots";

function renderNav() {
  $("#nav").innerHTML = PAGES.map((p) => `<a href="#/${p.id}" title="${p.label}" aria-label="${p.label}" ${p.id === state.page ? 'aria-current="page"' : ""}>${icon(p.icon)}<span class="label">${p.label}</span></a>`).join("")
    + `<button type="button" class="nav-lock" data-action="lock" title="Verrouiller" aria-label="Verrouiller Patrimoine">${icon("lock")}<span class="label">Verrouiller</span></button>`;
  const m = state.meta;
  const last = relTime(m?.last_import);
  const bank = m?.bank;
  $("#sync-card").innerHTML = bank?.links ? `
    <div class="sync-line"><span class="dot"></span>${bank.links} banque${bank.links > 1 ? "s" : ""} connectée${bank.links > 1 ? "s" : ""}</div>
    <small>${bank.last_sync ? `Synchronisé ${esc(relTime(bank.last_sync))}` : "Pas encore synchronisé"} · ${NF0.format(m.counts.transactions)} opérations</small>
    <button class="btn small" data-action="bank-sync">${icon("repeat", 16)} Synchroniser</button>` : `
    <div class="sync-line"><span class="dot off"></span>Aucune banque connectée</div>
    <small>${m ? `${m.counts.accounts} compte${m.counts.accounts > 1 ? "s" : ""} · ${NF0.format(m.counts.transactions)} opérations${last ? ` · dernier import ${esc(last)}` : ""}` : ""}</small>
    <button class="btn small primary" data-action="connect">${icon("link", 16)} Connecter une banque</button>`;
  $("#privacy").innerHTML = `${icon("lock", 16)}<span>Données stockées sur cet ordinateur uniquement.</span>`;
}

async function loadMeta() { state.meta = await api("/api/meta"); renderNav(); }

async function route() {
  if (!Verrou.isUnlocked()) return;
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
  const [page] = path.split("/");
  state.page = PAGES.some((p) => p.id === page) ? page : "apercu";
  state.params = new URLSearchParams(query || "");
  renderNav();
  tip.hide();
  await renderPage(true);
}
async function renderPage(fresh = false) {
  const el = main();
  if (fresh) el.innerHTML = '<div class="loading">Chargement…</div>';
  else el.classList.add("refreshing");
  chartConfigs.clear();
  resizeObs.disconnect();
  try {
    await PAGES.find((p) => p.id === state.page).render();
  } catch (err) {
    el.innerHTML = `<div class="card"><div class="note error">${icon("alert")}<span>${esc(err.message)}</span></div></div>`;
  } finally {
    el.classList.remove("refreshing");
  }
  if (fresh) el.focus({ preventScroll: true });
}
async function refresh() { await loadMeta(); await renderPage(false); }

// ====================================================================== info-bulle
const tip = {
  show(title, rows, x, y) {
    const el = $("#tooltip");
    el.replaceChildren();
    if (title) { const t = document.createElement("div"); t.className = "t-title"; t.textContent = title; el.append(t); }
    for (const r of rows) {
      const row = document.createElement("div"); row.className = "t-row";
      const key = document.createElement("span"); key.className = "t-key";
      if (r.color) { const i = document.createElement("i"); i.style.background = r.color; key.append(i); }
      key.append(document.createTextNode(r.name || ""));
      const val = document.createElement("span"); val.className = "t-val"; val.textContent = r.value;
      row.append(key, val); el.append(row);
    }
    el.hidden = false;
    const w = el.offsetWidth, h = el.offsetHeight;
    let left = x + 14, top = y - h - 12;
    if (left + w > innerWidth - 8) left = x - w - 14;
    if (top < 8) top = y + 16;
    el.style.left = `${clamp(left, 8, innerWidth - w - 8)}px`;
    el.style.top = `${clamp(top, 8, innerHeight - h - 8)}px`;
  },
  hide() { $("#tooltip").hidden = true; },
};
// petites info-bulles HTML (segments, barres) : data-tip-title / data-tip-value
function tipFromEl(el) {
  const r = el.getBoundingClientRect();
  tip.show(el.dataset.tipTitle, [{ name: el.dataset.tipName || "", value: el.dataset.tipValue || "", color: el.dataset.tipColor }], r.left + r.width / 2, r.top);
}
document.addEventListener("pointerover", (e) => { const el = e.target.closest("[data-tip-title]"); if (el) tipFromEl(el); });
document.addEventListener("pointerout", (e) => { if (e.target.closest("[data-tip-title]")) tip.hide(); });
document.addEventListener("focusin", (e) => { const el = e.target.closest("[data-tip-title]"); if (el) tipFromEl(el); });
document.addEventListener("focusout", (e) => { if (e.target.closest("[data-tip-title]")) tip.hide(); });
window.addEventListener("scroll", () => tip.hide(), { passive: true });

// ====================================================================== graphiques
const chartConfigs = new Map();
let chartSeq = 0;
function chartSlot(cfg) {
  const id = `c${++chartSeq}`;
  chartConfigs.set(id, cfg);
  return `<div class="chart" data-chart="${id}"></div>`;
}
const resizeObs = new ResizeObserver(debounce((entries) => {
  for (const e of entries) { const id = e.target.dataset.chart; if (chartConfigs.has(id) && e.target.isConnected) drawChart(e.target, chartConfigs.get(id)); }
}, 120));
function mountCharts(root = document) {
  for (const el of $$("[data-chart]", root)) {
    const cfg = chartConfigs.get(el.dataset.chart);
    if (!cfg || el.dataset.mounted) continue;
    el.dataset.mounted = "1";
    drawChart(el, cfg);
    resizeObs.observe(el);
  }
}
function drawChart(el, cfg) {
  if (cfg.type === "area") areaChart(el, cfg);
  else if (cfg.type === "bars") barChart(el, cfg);
  else if (cfg.type === "spark") sparkBars(el, cfg);
}
function niceStep(range, target) {
  const raw = range / target, p = 10 ** Math.floor(Math.log10(raw)), n = raw / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * p;
}
function niceDomain(min, max, target = 4) {
  if (min === max) { const pad = Math.abs(min) * 0.1 || 1; min -= pad; max += pad; }
  const step = niceStep(max - min, target);
  const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v * 100) / 100);
  return { lo, hi, ticks };
}
function axisFormatter(ticks) {
  const big = Math.max(...ticks.map(Math.abs)) >= 10000;
  return big ? compactEur : (v) => NF0.format(v) + NBSP + "€";
}
function tableView(caption, headers, rows) {
  return `<details class="table-view"><summary>Voir les données</summary><div class="table-wrap"><table class="table">
    <caption class="sr-only">${esc(caption)}</caption><thead><tr>${headers.map((h, i) => `<th class="${i ? "r" : ""}">${esc(h)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((r) => `<tr>${r.map((c, i) => `<td class="${i ? "r" : ""}">${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
}

function areaChart(el, cfg) {
  const pts = cfg.points;
  if (!pts.length) { el.innerHTML = '<p class="muted">Pas encore de données.</p>'; return; }
  const color = cssVar(cfg.color || "--series-1"), surface = cssVar("--card"), grid = cssVar("--grid"), muted = cssVar("--muted");
  const W = Math.max(el.clientWidth, 240), H = cfg.height || 240;
  const values = pts.map((p) => p.value);
  let min = Math.min(...values), max = Math.max(...values);
  if (cfg.target) { min = Math.min(min, cfg.target.value); max = Math.max(max, cfg.target.value); }
  const span = max - min || Math.abs(max) || 1;
  const dom = cfg.zero ? niceDomain(Math.min(0, min), max + span * 0.04) : niceDomain(min - span * 0.08, max + span * 0.05);
  const fmt = axisFormatter(dom.ticks);
  const padL = Math.max(...dom.ticks.map((t) => fmt(t).length)) * 6.4 + 16, padR = 12, padT = 12, padB = 30;
  const iw = W - padL - padR, ih = H - padT - padB;
  const x = (i) => padL + (pts.length === 1 ? iw / 2 : (i * iw) / (pts.length - 1));
  const y = (v) => padT + ih - ((v - dom.lo) / (dom.hi - dom.lo)) * ih;
  let svg = "";
  for (const t of dom.ticks) {
    svg += `<line x1="${padL}" x2="${W - padR}" y1="${y(t)}" y2="${y(t)}" stroke="${grid}" stroke-width="1"/>`;
    svg += `<text class="axis-label" x="${padL - 10}" y="${y(t) + 4}" text-anchor="end">${esc(fmt(t))}</text>`;
  }
  const every = Math.ceil(pts.length / Math.max(2, Math.floor(iw / 74)));
  pts.forEach((p, i) => {
    if ((pts.length - 1 - i) % every === 0) svg += `<text class="axis-label" x="${x(i)}" y="${H - 8}" text-anchor="${i === 0 && pts.length > 1 ? "start" : i === pts.length - 1 && pts.length > 1 ? "end" : "middle"}">${esc(p.label)}</text>`;
  });
  if (cfg.target) {
    const ty = y(cfg.target.value);
    svg += `<line x1="${padL}" x2="${W - padR}" y1="${ty}" y2="${ty}" stroke="${cssVar("--muted-2")}" stroke-width="1"/>`;
    svg += `<text class="axis-label strong" x="${padL + 8}" y="${ty - 7}" text-anchor="start">${esc(cfg.target.label)}</text>`;
  }
  const line = "M" + pts.map((p, i) => `${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join("L");
  const base = padT + ih;
  const gid = `grad${Math.random().toString(36).slice(2, 8)}`;
  const last = pts.length - 1;
  el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" tabindex="0" aria-label="${esc(cfg.aria || "")}">
    <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity="0.2"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
    ${svg}
    <path d="${line}L${x(last).toFixed(1)},${base}L${x(0).toFixed(1)},${base}Z" fill="url(#${gid})"/>
    <path d="${line}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
    <circle cx="${x(last)}" cy="${y(pts[last].value)}" r="4.5" fill="${color}" stroke="${surface}" stroke-width="2"/>
    <g class="hover" visibility="hidden"><line class="cross" y1="${padT}" y2="${base}" stroke="${muted}" stroke-width="1"/><circle class="hdot" r="5" fill="${color}" stroke="${surface}" stroke-width="2"/></g>
    <rect class="hit" x="${padL - 6}" y="0" width="${iw + 12}" height="${H}" fill="transparent"/>
  </svg>${cfg.table ? tableView(cfg.aria || "", ["Mois", cfg.name || "Valeur"], pts.map((p) => [p.tip || p.label, (cfg.format || eur)(p.value)])) : ""}`;
  const s = $("svg", el), hover = $(".hover", s), cross = $(".cross", s), dot = $(".hdot", s);
  let idx = last;
  const show = (i) => {
    idx = clamp(i, 0, last);
    const px = x(idx), py = y(pts[idx].value);
    cross.setAttribute("x1", px); cross.setAttribute("x2", px);
    dot.setAttribute("cx", px); dot.setAttribute("cy", py);
    hover.setAttribute("visibility", "visible");
    const r = s.getBoundingClientRect();
    const rows = [{ name: cfg.name || "", value: (cfg.format || eur)(pts[idx].value), color }];
    if (cfg.target) rows.push({ name: cfg.target.name || "Objectif", value: (cfg.format || eur)(cfg.target.value), color: cssVar("--muted-2") });
    tip.show(pts[idx].tip || pts[idx].label, rows, r.left + px, r.top + py);
  };
  const hide = () => { hover.setAttribute("visibility", "hidden"); tip.hide(); };
  const hit = $(".hit", s);
  hit.addEventListener("pointermove", (e) => { const r = s.getBoundingClientRect(); show(Math.round(((e.clientX - r.left - padL) / iw) * last)); });
  hit.addEventListener("pointerleave", hide);
  s.addEventListener("focus", () => show(idx));
  s.addEventListener("blur", hide);
  s.addEventListener("keydown", (e) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); show(idx + (e.key === "ArrowLeft" ? -1 : 1)); }
    if (e.key === "Escape") hide();
  });
}

function barPath(x, y0, y1, w, r = 4) {
  const h = y0 - y1;
  if (h <= 0.5) return "";
  r = Math.min(r, h, w / 2);
  return `M${x},${y0}V${y1 + r}Q${x},${y1} ${x + r},${y1}H${x + w - r}Q${x + w},${y1} ${x + w},${y1 + r}V${y0}Z`;
}
function barChart(el, cfg) {
  const groups = cfg.groups, series = cfg.series;
  const colors = series.map((s) => cssVar(s.color)), grid = cssVar("--grid"), axis = cssVar("--axis");
  const W = Math.max(el.clientWidth, 260), H = cfg.height || 250;
  const max = Math.max(1, ...groups.flatMap((g) => g.values.map((v) => Math.max(v || 0, 0))));
  const dom = niceDomain(0, max * 1.04);
  const fmt = axisFormatter(dom.ticks);
  const padL = Math.max(...dom.ticks.map((t) => fmt(t).length)) * 6.4 + 16, padR = 8, padT = 10, padB = 30;
  const iw = W - padL - padR, ih = H - padT - padB, base = padT + ih;
  const y = (v) => padT + ih - ((v - dom.lo) / (dom.hi - dom.lo)) * ih;
  const band = iw / groups.length, n = series.length;
  const bw = Math.max(3, Math.min(22, (band * 0.72 - (n - 1) * 2) / n));
  const gw = n * bw + (n - 1) * 2;
  let svg = "";
  for (const t of dom.ticks) {
    svg += `<line x1="${padL}" x2="${W - padR}" y1="${y(t)}" y2="${y(t)}" stroke="${t === 0 ? axis : grid}" stroke-width="1"/>`;
    svg += `<text class="axis-label" x="${padL - 10}" y="${y(t) + 4}" text-anchor="end">${esc(fmt(t))}</text>`;
  }
  const labelEvery = Math.ceil(groups.length / Math.max(2, Math.floor(iw / 44)));
  groups.forEach((g, i) => {
    const gx = padL + i * band;
    svg += `<rect class="band" data-i="${i}" x="${gx + 1}" y="${padT}" width="${band - 2}" height="${ih}" rx="8" fill="${cssVar("--nav-active")}" opacity="0"/>`;
    g.values.forEach((v, k) => {
      const bx = gx + (band - gw) / 2 + k * (bw + 2);
      svg += `<path d="${barPath(bx, base, y(Math.max(v || 0, 0)), bw)}" fill="${colors[k]}"/>`;
    });
    if ((groups.length - 1 - i) % labelEvery === 0) svg += `<text class="axis-label ${g.strong ? "strong" : ""}" x="${gx + band / 2}" y="${H - 8}" text-anchor="middle">${esc(g.label)}</text>`;
  });
  groups.forEach((g, i) => { svg += `<rect class="hit" data-i="${i}" x="${padL + i * band}" y="0" width="${band}" height="${H}" fill="transparent" ${cfg.onClick ? 'style="cursor:pointer"' : ""}/>`; });
  el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" tabindex="0" aria-label="${esc(cfg.aria || "")}">${svg}</svg>
    ${tableView(cfg.aria || "", ["Mois", ...series.map((s) => s.name)], groups.map((g) => [g.tip || g.label, ...g.values.map((v) => eur(v))]))}`;
  const s = $("svg", el);
  let idx = groups.length - 1;
  const show = (i) => {
    idx = clamp(i, 0, groups.length - 1);
    $$(".band", s).forEach((b) => b.setAttribute("opacity", b.dataset.i == idx ? "1" : "0"));
    const r = s.getBoundingClientRect();
    tip.show(groups[idx].tip || groups[idx].label, series.map((se, k) => ({ name: se.name, value: eur(groups[idx].values[k]), color: colors[k] })),
      r.left + padL + idx * band + band / 2, r.top + y(Math.max(...groups[idx].values.map((v) => v || 0))));
  };
  const hide = () => { $$(".band", s).forEach((b) => b.setAttribute("opacity", "0")); tip.hide(); };
  $$(".hit", s).forEach((h) => {
    h.addEventListener("pointermove", () => show(Number(h.dataset.i)));
    h.addEventListener("pointerleave", hide);
    if (cfg.onClick) h.addEventListener("click", () => cfg.onClick(Number(h.dataset.i)));
  });
  s.addEventListener("focus", () => show(idx));
  s.addEventListener("blur", hide);
  s.addEventListener("keydown", (e) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); show(idx + (e.key === "ArrowLeft" ? -1 : 1)); }
    if ((e.key === "Enter" || e.key === " ") && cfg.onClick) { e.preventDefault(); cfg.onClick(idx); }
  });
}

function sparkBars(el, cfg) {
  const pts = cfg.points, W = Math.max(el.clientWidth, 120), H = cfg.height || 34;
  const accent = cssVar("--series-1"), de = cssVar("--deemph"), axis = cssVar("--axis");
  const max = Math.max(1, ...pts.map((p) => Math.abs(p.value)));
  const hasNeg = pts.some((p) => p.value < 0);
  const zero = hasNeg ? H / 2 : H - 1;
  const scale = (hasNeg ? H / 2 - 2 : H - 3) / max;
  const band = W / pts.length, bw = Math.min(16, band * 0.6);
  let svg = `<line x1="0" x2="${W}" y1="${zero}" y2="${zero}" stroke="${axis}" stroke-width="1"/>`;
  pts.forEach((p, i) => {
    const bx = i * band + (band - bw) / 2, h = Math.abs(p.value) * scale;
    const d = p.value >= 0 ? barPath(bx, zero, zero - h, bw, 3) : `M${bx},${zero}V${zero + h - 3}Q${bx},${zero + h} ${bx + 3},${zero + h}H${bx + bw - 3}Q${bx + bw},${zero + h} ${bx + bw},${zero + h - 3}V${zero}Z`;
    svg += `<path d="${d}" fill="${i === pts.length - 1 ? accent : de}"/>`;
    svg += `<rect x="${i * band}" y="0" width="${band}" height="${H}" fill="transparent" data-tip-title="${esc(p.tip || p.label)}" data-tip-value="${esc(eur(p.value, { sign: true }))}" data-tip-name="${esc(cfg.name || "")}"/>`;
  });
  el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(cfg.aria || "")}">${svg}</svg>`;
}

const SERIES = ["--series-1", "--series-2", "--series-3", "--series-4", "--series-5", "--series-6"];
const CLASS_COLORS = { actions: "--series-1", obligations: "--series-2", epargne: "--series-3", crypto: "--series-4", immobilier: "--series-5", liquidites: "--series-6", autres: "--series-other" };
function segBar(parts) {
  const total = parts.reduce((s, p) => s + p.value, 0) || 1;
  return `<div class="segbar" role="img" aria-label="${esc(parts.map((p) => `${p.label} ${pct(p.value / total)}`).join(", "))}">${parts
    .map((p) => `<i tabindex="0" style="flex:${p.value / total} 1 0;background:var(${CLASS_COLORS[p.id] || "--series-other"})" data-tip-title="${esc(p.label)}" data-tip-value="${esc(eur(p.value))} · ${esc(pct(p.value / total))}" data-tip-color="${cssVar(CLASS_COLORS[p.id] || "--series-other")}"></i>`).join("")}</div>`;
}

// ====================================================================== morceaux d'interface
function monthSwitch(m) {
  const months = m.available.includes(m.id) ? m.available : [m.id, ...m.available];
  return `<div class="month-switch" role="group" aria-label="Mois affiché">
    <button type="button" data-action="month" data-month="${m.prev || ""}" ${m.prev ? "" : "disabled"} aria-label="Mois précédent">${icon("chevron-left")}</button>
    <select data-change="month" aria-label="Choisir le mois">${months.map((x) => `<option value="${esc(x)}" ${x === m.id ? "selected" : ""}>${esc(cap(monthLabel(x)))}${x === m.current ? " (en cours)" : ""}</option>`).join("")}</select>
    <button type="button" data-action="month" data-month="${m.next || ""}" ${m.next ? "" : "disabled"} aria-label="Mois suivant">${icon("chevron-right")}</button>
  </div>`;
}
function deltaPill(v, label, upIsGood = true) {
  if (v === null || v === undefined) return "";
  const good = upIsGood ? v >= 0 : v <= 0;
  return `<span class="pill ${v === 0 ? "" : good ? "good" : "bad"}">${icon(v >= 0 ? "arrow-up" : "arrow-down", 14)}${esc(eur(v, { sign: true }))} <span class="muted">${esc(label)}</span></span>`;
}
function heroValue(v) {
  const s = eur(v).replace(NBSP + "€", "");
  return `${esc(s)}<span class="cur">€</span>`;
}
function price(v) { return eur(v, { cents: Math.abs(v) < 1000 }); }
function deltaClass(c) {
  if (c.delta === null) return "muted";
  if (c.delta_pct !== null && Math.abs(c.delta_pct) < 0.01) return "muted";
  return c.delta > 0 ? "bad" : c.delta < 0 ? "good" : "muted";
}
function deltaText(c) {
  if (c.delta === null) return "";
  if (c.delta_pct === null) return c.delta ? esc(eur(c.delta, { sign: true })) : "";
  if (Math.abs(c.delta_pct) < 0.01) return "stable";
  return `${icon(c.delta > 0 ? "arrow-up" : "arrow-down", 12)}${esc(signedPct(c.delta_pct))}`;
}
function bankButton(label = "Connecter une banque") {
  return state.meta?.bank?.links
    ? `<button class="btn primary" data-action="bank-sync">${icon("repeat")} Synchroniser</button>`
    : `<button class="btn primary" data-action="connect">${icon("link")} ${label}</button>`;
}
function demoBanner() {
  const o = state.meta?.origin;
  if (!o?.demo || o.real) return "";
  return `<div class="note warn">${icon("info")}<span>Tu regardes des <b>données de démonstration</b>. Efface-les avant de connecter tes vrais comptes, pour ne pas les mélanger. <button class="link-btn" data-action="demo-clear">Effacer la démo</button></span></div>`;
}
function amountCell(v) { return `<span class="${v > 0 ? "amount-pos" : ""}">${esc(eur(v, { sign: v > 0, cents: true }))}</span>`; }
function txRow(t) {
  return `<div class="list-row">
    <div class="avatar" aria-hidden="true">${icon(catIcon(t.category), 18)}</div>
    <div class="grow"><div class="title" title="${esc(t.label)}">${esc(t.pretty)}</div><div class="meta">${esc(t.category_label)} · ${esc(relDay(t.date))}</div></div>
    <div class="amount">${amountCell(t.amount)}</div></div>`;
}
function budgetRows(rows, limit = 99) {
  if (!rows.length) return `<p class="muted">Aucun budget défini.</p><button class="btn small" data-action="goto" data-href="#/reglages">${icon("plus", 16)} Définir des budgets</button>`;
  return rows.slice(0, limit).map((b) => `
    <div class="budget-row">
      <div class="top"><span class="name">${icon(b.icon, 16)}<span>${esc(b.label)}</span></span>
        <span class="figs"><b>${esc(eur(b.spent))}</b> <span class="muted">/ ${esc(eur(b.budget))}</span></span></div>
      <div class="meter lg" role="img" aria-label="${esc(`${b.label} : ${eur(b.spent)} sur ${eur(b.budget)}`)}"><i class="${b.state === "ok" ? "" : esc(b.state)}" style="width:${clamp(b.pct * 100, 0, 100)}%"></i></div>
      ${b.state === "over" ? `<div class="status bad">${icon("alert", 13)} Dépassé de ${esc(eur(-b.remaining))}</div>` : b.state === "warning" ? `<div class="status warn">${icon("alert", 13)} Plus que ${esc(eur(b.remaining))} disponibles</div>` : ""}
    </div>`).join("");
}
function emptyCard(title, text, actions) {
  return `<div class="card empty">${icon("sparkle", 30)}<h2>${title}</h2><p>${text}</p><div class="actions">${actions}</div></div>`;
}
function selectOptions(items, selected, { empty } = {}) {
  return (empty !== undefined ? `<option value="">${esc(empty)}</option>` : "") + items.map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(selected ?? "") ? "selected" : ""}>${esc(l)}</option>`).join("");
}
function categoryOptions(selected) {
  const groups = [["depense", "Dépenses"], ["revenu", "Revenus"], ["epargne", "Épargne"], ["transfert", "Virements"]];
  return groups.map(([k, lbl]) => `<optgroup label="${lbl}">${state.meta.categories.filter((c) => c.kind === k).map((c) => `<option value="${esc(c.id)}" ${c.id === selected ? "selected" : ""}>${esc(c.label)}</option>`).join("")}</optgroup>`).join("");
}

// ====================================================================== page : vue d'ensemble
async function renderOverview() {
  const d = await api(`/api/overview${state.month ? `?month=${state.month}` : ""}`);
  state.month = d.month.id;
  if (d.empty) { main().innerHTML = welcome(); return; }
  const h = d.hero, k = d.kpis;
  const hist = d.history.map((p) => ({ label: p.label, tip: monthLabel(p.month), value: p.value }));
  const alloc = d.allocation;
  const allocTotal = alloc.reduce((s, a) => s + a.value, 0);
  const ins = d.insights;
  main().innerHTML = `
  <header class="page-head">
    <div><div class="kicker">${esc(cap(new Date().toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long", year: "numeric" })))}</div><h1>${greeting()}</h1></div>
    <div class="actions">${monthSwitch(d.month)}${bankButton()}</div>
  </header>
  ${demoBanner()}
  ${d.accounts.unknown_balance.length ? `<div class="note warn">${icon("alert")}<span>Solde à renseigner pour ${esc(d.accounts.unknown_balance.join(", "))} : sans lui, le patrimoine est faux. <button class="link-btn" data-action="goto" data-href="#/comptes">Renseigner</button></span></div>` : ""}
  <section class="row">
    <div class="card wide">
      <div class="hero-top">
        <div><div class="hero-label">Patrimoine net</div><div class="hero-value">${heroValue(h.value)}</div></div>
        <div class="pills">${deltaPill(h.delta_month, "ce mois-ci")}${h.delta_year_pct !== null ? `<span class="pill sec">${icon(h.delta_year_pct >= 0 ? "arrow-up" : "arrow-down", 14)}${esc(signedPct(h.delta_year_pct))} <span class="muted">sur 12 mois</span></span>` : ""}</div>
      </div>
      ${chartSlot({ type: "area", points: hist, name: "Patrimoine net", aria: `Patrimoine net mois par mois, ${hist.length} mois, de ${eur(hist[0]?.value)} à ${eur(h.value)}`, table: true, height: 320 })}
    </div>
    <div class="card narrow">
      <div class="card-head"><h2>Répartition</h2><span class="muted">${alloc.length} classe${alloc.length > 1 ? "s" : ""} d'actifs</span></div>
      ${alloc.length ? segBar(alloc) : ""}
      <div class="alloc-list">${alloc.map((a) => `<div class="alloc-row"><span class="swatch" style="background:var(${CLASS_COLORS[a.id]})"></span><span>${esc(a.label)}</span><span class="v">${esc(eur(a.value))}</span><span class="p">${esc(pct(a.share))}</span></div>`).join("") || '<p class="muted">Ajoute tes comptes pour voir la répartition.</p>'}</div>
      ${d.accounts.top.length ? `<div class="eyebrow" style="margin-top:6px">Principaux comptes</div><div class="list">${d.accounts.top.map((a) => `<div class="list-row" style="padding:7px 0"><div class="grow"><div class="title">${esc(a.name)}</div><div class="meta">${esc(a.institution || a.type_label)}</div></div><div class="amount">${esc(eur(a.value))}</div></div>`).join("")}</div>` : ""}
      <div class="spacer"></div>
      <div class="hint">Total des avoirs : ${esc(eur(allocTotal))}${h.debts < 0 ? ` · dettes : ${esc(eur(h.debts))}` : ""}</div>
      <a href="#/investissements" class="link-btn">Comparer à ta cible →</a>
    </div>
  </section>

  <section class="grid cols-kpi" aria-label="Indicateurs de ${esc(monthLabel(d.month.id))}">
    <div class="card kpi">
      <div class="label">Taux d'épargne</div>
      <div class="value">${k.savings_rate === null ? "—" : esc(pct(k.savings_rate))}</div>
      <div class="meter" role="img" aria-label="Taux d'épargne ${esc(pct(k.savings_rate))}, objectif ${esc(pct(k.savings_target))}"><i class="${k.savings_rate !== null && k.savings_rate >= k.savings_target ? "good" : ""}" style="width:${clamp((k.savings_rate || 0) * 100, 0, 100)}%"></i><span class="mark" style="left:${clamp(k.savings_target * 100, 0, 100)}%"></span></div>
      <div class="sub">${k.savings_rate === null ? (k.in_progress ? "Revenus du mois pas encore reçus" : "Pas de revenus ce mois-ci") : `Objectif ${esc(pct(k.savings_target))}${k.savings_rate >= k.savings_target ? ` · <span class="good">${icon("check", 14)} atteint</span>` : ""}`}</div>
    </div>
    <div class="card kpi">
      <div class="label">Dépenses ${k.in_progress ? "du mois" : `de ${esc(monthLabel(d.month.id).split(" ")[0])}`}</div>
      <div class="value">${esc(eur(k.expenses))}</div>
      ${k.budget_total ? `<div class="meter" role="img" aria-label="${esc(eur(k.expenses))} dépensés sur un budget de ${esc(eur(k.budget_total))}"><i class="${k.budget_left < 0 ? "over" : ""}" style="width:${clamp((k.expenses / k.budget_total) * 100, 0, 100)}%"></i></div>
        <div class="sub">${k.budget_left >= 0 ? `${esc(eur(k.budget_left))} restants sur ${esc(eur(k.budget_total))}` : `<span class="bad">${icon("alert", 14)} Budget dépassé de ${esc(eur(-k.budget_left))}</span>`}</div>`
        : `<div class="sub">Pas de budget défini · <button class="link-btn" data-action="goto" data-href="#/reglages">en définir</button></div>`}
    </div>
    <div class="card kpi">
      <div class="label">Solde du mois</div>
      <div class="value">${esc(eur(k.cashflow, { sign: true }))}</div>
      ${chartSlot({ type: "spark", points: k.cashflow_series.map((p) => ({ label: p.label, tip: monthLabel(p.month), value: p.value })), name: "Revenus \u2212 dépenses", aria: "Solde des 6 derniers mois", height: 30 })}
      <div class="sub">Revenus ${esc(eur(k.income))} · dépenses ${esc(eur(k.expenses))}</div>
    </div>
    <div class="card kpi">
      <div class="label">Fonds d'urgence</div>
      <div class="value">${k.emergency_months === null ? "—" : `${esc(NF1.format(k.emergency_months))} mois`}</div>
      <div class="meter" role="img" aria-label="Fonds d'urgence ${esc(NF1.format(k.emergency_months || 0))} mois sur ${esc(k.emergency_target)}"><i class="${(k.emergency_months || 0) >= k.emergency_target ? "good" : ""}" style="width:${clamp(((k.emergency_months || 0) / k.emergency_target) * 100, 0, 100)}%"></i></div>
      <div class="sub">Cible ${esc(NF0.format(k.emergency_target))} mois · ${esc(eur(k.liquid))} disponibles</div>
    </div>
  </section>

  <section class="grid cols-3 top-aligned">
    <div class="card">
      <div class="card-head"><h2>Budgets <span class="sub">${esc(monthLabel(d.month.id))}</span></h2><a href="#/reglages" class="link-btn">Modifier</a></div>
      ${budgetRows(d.budgets, 7)}
    </div>
    <div class="card">
      <div class="card-head"><h2>Dernières opérations</h2><a href="#/depenses" class="link-btn">Tout voir</a></div>
      <div class="list">${d.recent.map(txRow).join("") || '<p class="muted">Aucune opération.</p>'}</div>
    </div>
    <div class="stack">
      <div class="card insight">
        <div class="insight-head">${icon("sparkle", 16)} Analyse du mois</div>
        ${ins.length ? `<p class="insight-main"><b>${esc(ins[0].title)}.</b> ${esc(ins[0].text)}</p>
          ${ins.length > 1 ? `<ul class="insight-list">${ins.slice(1, 4).map((i) => `<li><span class="tone-${esc(i.tone)}">${icon(i.tone === "alerte" ? "alert" : i.tone === "bonne" ? "check" : "info", 16)}</span><span><b>${esc(i.title)}</b> — ${esc(i.text)}</span></li>`).join("")}</ul>` : ""}`
          : '<p class="insight-main">Importe quelques mois de relevés pour obtenir une analyse.</p>'}
        <a href="#/depenses" class="link-btn">Voir le détail des dépenses →</a>
      </div>
      ${d.betting.count ? `<div class="card">
        <div class="card-head"><h2>Paris sportifs <span class="sub">12 mois</span></h2>${d.betting.net < 0 ? `<span class="badge warning">${icon("alert", 13)} À surveiller</span>` : `<span class="badge good">${icon("check", 13)} Bilan positif</span>`}</div>
        <div class="figures">
          <div><div class="f-label">Misé</div><div class="f-value">${esc(eur(d.betting.stakes))}</div></div>
          <div><div class="f-label">Récupéré</div><div class="f-value">${esc(eur(d.betting.wins))}</div></div>
          <div><div class="f-label">Bilan net</div><div class="f-value ${d.betting.net < 0 ? "bad" : "good"}">${esc(eur(d.betting.net, { sign: true }))}</div></div>
        </div>
        <div class="hint">Jouer comporte des risques : endettement, dépendance. Joueurs Info Service : 09 74 75 13 13 (appel non surtaxé).</div>
      </div>` : ""}
      <div class="card">
        <div class="card-head"><h2>Abonnements et prélèvements</h2><a href="#/depenses" class="link-btn" data-action="goto" data-href="#/depenses" data-anchor="abonnements">Voir tout</a></div>
        ${d.subscriptions.count ? `<div class="muted">${d.subscriptions.count} détectés · <b style="color:var(--text)">${esc(eur(d.subscriptions.monthly))}/mois</b>${d.subscriptions.increases ? ` · ${d.subscriptions.increases} en hausse` : ""}</div>
          <div class="list">${d.subscriptions.items.slice(0, 3).map((s) => `<div class="list-row"><div class="grow"><div class="title">${esc(s.name)}</div><div class="meta">${esc(s.category_label)} · prochain vers le ${esc(relDay(s.next_date).toLowerCase())}</div></div>${s.change > 0 ? `<span class="badge over">${icon("arrow-up", 12)}${esc(eur(s.change, { cents: true }))}</span>` : ""}<div class="amount">${esc(eur(s.amount, { cents: true }))}</div></div>`).join("")}</div>`
          : '<p class="muted">Aucun prélèvement régulier repéré pour l\'instant (il faut au moins 3 mois de relevés).</p>'}
      </div>
    </div>
  </section>`;
  mountCharts();
}

function welcome() {
  return `<header class="page-head"><div><div class="kicker">Bienvenue</div><h1>${greeting()}</h1></div></header>
  ${emptyCard("Ton tableau de bord financier, sur ton ordinateur",
    "Connecte tes banques (La Banque Postale, Crédit Agricole, Revolut…) : les opérations et les soldes arrivent tout seuls, en lecture seule, et sont classés automatiquement (courses, restaurants, abonnements, paris sportifs…). Tout est enregistré sur cet ordinateur.",
    `<button class="btn primary" data-action="connect">${icon("link")} Connecter ma banque</button>
     <button class="btn" data-action="demo">${icon("sparkle")} Découvrir avec des données de démo</button>
     <button class="btn ghost" data-action="import">${icon("upload")} Importer un relevé à la place</button>`)}
  <section class="grid cols-3">
    <div class="card"><div class="eyebrow">1 · Créer l'accès</div><p class="muted">Un compte gratuit chez Enable Banking, l'intermédiaire agréé qui lit tes comptes en lecture seule. Une dizaine de minutes, une seule fois.</p></div>
    <div class="card"><div class="eyebrow">2 · Connecter chaque banque</div><p class="muted">Tu choisis ta banque, tu valides sur son site ou dans son application, et tu choisis où ranger chaque compte.</p></div>
    <div class="card"><div class="eyebrow">3 · Compléter</div><p class="muted">Ajoute PEA, assurance-vie et crypto (valeur ou lignes), puis tes budgets et objectifs. La suite se met à jour toute seule.</p></div>
  </section>`;
}

// ====================================================================== page : dépenses
async function renderSpending() {
  const d = await api(`/api/spending${state.month ? `?month=${state.month}` : ""}`);
  state.month = d.month.id;
  const s = d.summary;
  const maxCat = Math.max(1, ...d.categories.map((c) => Math.max(c.value, c.budget || 0)));
  const subsTotal = d.subscriptions.reduce((a, x) => a + x.amount, 0);
  main().innerHTML = `
  <header class="page-head">
    <div><div class="kicker">${esc(cap(monthLabel(d.month.id)))}${d.month.in_progress ? " · en cours" : ""}</div><h1>Dépenses</h1></div>
    <div class="actions">${monthSwitch(d.month)}<button class="btn" data-action="new-tx">${icon("plus")} Opération</button>${bankButton()}</div>
  </header>
  <section class="grid cols-kpi" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">
    <div class="card kpi"><div class="label">Revenus</div><div class="value">${esc(eur(s.income))}</div></div>
    <div class="card kpi"><div class="label">Dépenses</div><div class="value">${esc(eur(s.expenses))}</div></div>
    <div class="card kpi"><div class="label">Épargne versée</div><div class="value">${esc(eur(s.savings))}</div><div class="sub">Livrets, PEA, assurance-vie…</div></div>
    <div class="card kpi"><div class="label">Solde du mois</div><div class="value">${esc(eur(s.net, { sign: true }))}</div><div class="sub">Revenus \u2212 dépenses</div></div>
    <div class="card kpi"><div class="label">Taux d'épargne</div><div class="value">${esc(pct(s.rate))}</div></div>
  </section>
  <section class="card">
    <div class="card-head"><h2>Revenus et dépenses <span class="sub">12 mois · clique sur un mois pour l'afficher</span></h2>
      <div class="legend"><span class="key"><span class="swatch" style="background:var(--series-2)"></span>Revenus</span><span class="key"><span class="swatch" style="background:var(--series-1)"></span>Dépenses</span></div></div>
    ${chartSlot({ type: "bars", height: 250, aria: "Revenus et dépenses des 12 derniers mois",
      series: [{ name: "Revenus", color: "--series-2" }, { name: "Dépenses", color: "--series-1" }],
      groups: d.series.map((p) => ({ label: p.label, tip: monthLabel(p.month), values: [p.income, p.expenses], strong: p.month === d.month.id, month: p.month })),
      onClick: (i) => { state.month = d.series[i].month; renderPage(false); } })}
  </section>
  <section class="row">
    <div class="card wide">
      <div class="card-head"><h2>Par catégorie <span class="sub">comparé à ta moyenne des 3 mois précédents</span></h2></div>
      <div>${d.categories.map((c) => `
        <button class="hbar-row" data-action="filter-cat" data-cat="${esc(c.category)}" aria-label="${esc(`${c.label} : ${eur(c.value)}, filtrer les opérations`)}">
          <span class="name">${icon(c.icon, 16)}<span>${esc(c.label)}</span></span>
          <span class="hbar-track"><i style="width:${clamp((Math.max(c.value, 0) / maxCat) * 100, 0, 100)}%"></i>${c.budget ? `<span class="mark" style="left:${clamp((c.budget / maxCat) * 100, 0, 100)}%" title="Budget ${esc(eur(c.budget))}"></span>` : ""}</span>
          <span class="val">${esc(eur(c.value))}</span>
          <span class="delta ${deltaClass(c)}">${deltaText(c)}</span>
        </button>`).join("") || '<p class="muted">Aucune dépense ce mois-ci.</p>'}</div>
      <div class="legend"><span class="key"><span class="swatch" style="background:var(--series-1)"></span>Dépensé</span><span class="key"><span style="width:2px;height:12px;background:var(--muted-2);display:inline-block"></span>Budget</span></div>
    </div>
    <div class="card narrow">
      <div class="card-head"><h2>Budgets</h2><a href="#/reglages" class="link-btn">Modifier</a></div>
      ${budgetRows(d.budgets)}
    </div>
  </section>
  <section class="card" id="operations">
    <div class="card-head"><h2>Opérations</h2><span class="muted" id="tx-count"></span></div>
    <div class="filters">
      <label class="search"><span class="sr-only">Rechercher</span>${icon("search", 16)}<input class="input" type="search" placeholder="Rechercher un libellé, une note…" value="${esc(state.tx.q)}" data-input="tx-q"></label>
      <select class="input" data-change="tx-filter" data-key="category" aria-label="Catégorie">${selectOptions(state.meta.categories.map((c) => [c.id, c.label]), state.tx.category, { empty: "Toutes catégories" })}</select>
      <select class="input" data-change="tx-filter" data-key="kind" aria-label="Nature">${selectOptions([["depense", "Dépenses"], ["revenu", "Revenus"], ["epargne", "Épargne"], ["transfert", "Virements internes"]], state.tx.kind, { empty: "Toutes natures" })}</select>
      <select class="input" data-change="tx-filter" data-key="account" aria-label="Compte">${selectOptions(state.meta.accounts.map((a) => [a.id, a.name]), state.tx.account, { empty: "Tous les comptes" })}</select>
      <label class="checkbox"><input type="checkbox" data-change="tx-all" ${state.tx.allMonths ? "checked" : ""}> Tous les mois</label>
    </div>
    <div id="tx-table"><div class="loading">Chargement…</div></div>
  </section>
  <section class="card" id="abonnements">
    <div class="card-head"><h2>Abonnements et prélèvements réguliers</h2><span class="muted">${d.subscriptions.length} · ${esc(eur(subsTotal))}/mois · ${esc(eur(subsTotal * 12))}/an</span></div>
    ${d.subscriptions.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Nom</th><th>Catégorie</th><th class="r">Montant</th><th class="r">Évolution</th><th class="r">Dernier</th><th class="r">Prochain (estimé)</th></tr></thead><tbody>
      ${d.subscriptions.map((x) => `<tr><td><b>${esc(x.name)}</b></td><td class="muted">${esc(x.category_label)}</td><td class="r">${esc(eur(x.amount, { cents: true }))}</td>
        <td class="r">${x.change > 0 ? `<span class="badge over">${icon("arrow-up", 12)}${esc(eur(x.change, { cents: true }))}${x.since ? ` depuis ${esc(x.since)}` : ""}</span>` : x.change < 0 ? `<span class="badge good">${esc(eur(x.change, { cents: true }))}</span>` : '<span class="muted">stable</span>'}</td>
        <td class="r muted">${esc(shortDate(x.last_date))}</td><td class="r">${esc(shortDate(x.next_date))}</td></tr>`).join("")}</tbody></table></div>`
      : '<p class="muted">Il faut au moins 3 mois de relevés pour repérer les prélèvements réguliers.</p>'}
  </section>`;
  mountCharts();
  await loadTxTable();
  if (state.scrollTo) { $(`#${state.scrollTo}`)?.scrollIntoView({ behavior: "smooth" }); state.scrollTo = null; }
}

async function loadTxTable() {
  const box = $("#tx-table");
  if (!box) return;
  const f = state.tx;
  const params = new URLSearchParams({ limit: f.limit });
  if (!f.allMonths && state.month) params.set("month", state.month);
  for (const k of ["q", "category", "kind", "account"]) if (f[k]) params.set(k, f[k]);
  box.classList.add("refreshing");
  const data = await api(`/api/transactions?${params}`);
  box.classList.remove("refreshing");
  for (const t of data.items) state.txIndex.set(t.id, t);
  $("#tx-count").textContent = `${NF0.format(data.total)} opération${data.total > 1 ? "s" : ""} · total ${eur(data.sum, { sign: true })}`;
  if (!data.items.length) { box.innerHTML = '<p class="muted">Aucune opération ne correspond.</p>'; return; }
  box.innerHTML = `<div class="table-wrap"><table class="table"><thead><tr><th>Date</th><th>Libellé</th><th>Catégorie</th><th>Compte</th><th class="r">Montant</th></tr></thead><tbody>
    ${data.items.map((t) => `<tr>
      <td class="num" style="white-space:nowrap">${esc(relDay(t.date))}</td>
      <td><div class="tx-label" title="${esc(t.label)}">${esc(t.pretty)}</div><div class="tx-raw">${esc(t.note ? `Note : ${t.note}` : t.label)}</div></td>
      <td><button class="cat-btn ${t.category_source === "manuel" ? "manual" : ""}" data-action="edit-tx" data-id="${t.id}" title="${t.category_source === "manuel" ? "Corrigée à la main" : t.category_source === "regle" ? "Classée par une de tes règles" : t.category_source === "transfert" ? "Virement entre deux de tes comptes : ni dépense ni revenu" : "Classée automatiquement"}">${icon(catIcon(t.category), 14)}<span>${esc(t.category_label)}</span></button></td>
      <td class="muted" style="white-space:nowrap">${esc(t.account_name)}</td>
      <td class="r"><b>${amountCell(t.amount)}</b></td></tr>`).join("")}</tbody></table></div>
    ${data.total > data.items.length ? `<button class="btn small" data-action="tx-more">Afficher plus (${NF0.format(data.total - data.items.length)} restantes)</button>` : ""}`;
}

// ====================================================================== page : investissements
async function renderInvestments() {
  const d = await api("/api/investments");
  const t = d.totals;
  const hist = d.history.map((p) => ({ label: p.label, tip: monthLabel(p.month), value: p.value }));
  const acts = d.rebalance.filter((r) => r.act).sort((a, b) => Math.abs(b.amount) - Math.abs(a.amount));
  const hasHoldings = d.holdings.length > 0;
  main().innerHTML = `
  <header class="page-head">
    <div><div class="kicker">Placements</div><h1>Investissements</h1></div>
    <div class="actions"><button class="btn" data-action="new-account" data-type="investissement">${icon("plus")} Compte</button><button class="btn primary" data-action="new-holding">${icon("plus")} Ligne de placement</button></div>
  </header>
  <section class="grid cols-kpi">
    <div class="card kpi"><div class="label">Comptes d'investissement</div><div class="value">${esc(eur(t.invest_accounts_value))}</div><div class="sub">PEA, compte-titres, assurance-vie, crypto</div></div>
    <div class="card kpi"><div class="label">Plus-value latente</div><div class="value ${t.gain > 0 ? "good" : t.gain < 0 ? "bad" : ""}">${t.gain === null ? "—" : esc(eur(t.gain, { sign: true }))}</div><div class="sub">${t.invested ? `${esc(signedPct(t.gain / t.invested))} sur ${esc(eur(t.invested))} investis` : "Renseigne le prix de revient de tes lignes"}</div></div>
    <div class="card kpi"><div class="label">Frais annuels estimés</div><div class="value">${esc(eur(t.fees_year))}<span class="muted" style="font-size:16px"> /an</span></div><div class="sub">Frais de gestion des supports et des contrats</div></div>
    <div class="card kpi"><div class="label">Coût des frais sur 20 ans</div><div class="value">${esc(eur(t.cost20))}</div><div class="sub">Rendement manqué, à ${esc(NF1.format(d.rate_pct))} %/an avant frais</div></div>
  </section>
  <section class="row">
    <div class="card wide">
      <div class="card-head"><h2>Évolution des comptes d'investissement</h2><span class="muted">${hist.length} mois</span></div>
      ${chartSlot({ type: "area", points: hist, name: "Comptes d'investissement", aria: "Valeur des comptes d'investissement mois par mois", table: true, height: 300 })}
    </div>
    <div class="card narrow">
      <div class="card-head"><h2>Répartition et cible</h2><a href="#/reglages" class="link-btn">Modifier la cible</a></div>
      ${d.rebalance.length ? `<div class="alloc-list">${d.rebalance.filter((r) => r.current > 0 || r.target > 0).map((r) => `
        <div class="budget-row"><div class="top"><span class="name"><span class="swatch" style="background:var(${CLASS_COLORS[r.id]})"></span><span>${esc(r.label)}</span></span>
          <span class="figs"><b>${esc(pct(r.current))}</b> <span class="muted">/ cible ${esc(pct(r.target))}</span>${r.act ? ` <span class="badge ${r.drift > 0 ? "warning" : "accent"}">${r.drift > 0 ? "+" : MINUS}${esc(NF0.format(Math.abs(r.drift)))} pts</span>` : ""}</span></div>
          <div class="meter lg"><i style="width:${clamp(r.current * 100, 0, 100)}%;background:var(${CLASS_COLORS[r.id]})"></i><span class="mark" style="left:${clamp(r.target * 100, 0, 100)}%"></span></div></div>`).join("")}</div>
        ${acts.length ? `<div class="note">${icon("info")}<span><b>Pour revenir à ta cible :</b> ${acts.map((r) => `${r.amount > 0 ? "renforcer" : "alléger"} ${esc(r.label[0].toLowerCase() + r.label.slice(1))} (${esc(eur(r.amount, { sign: true }))})`).join(" · ")}. Un écart de moins de 3 points est ignoré.</span></div>` : `<div class="note">${icon("check")}<span>Ta répartition est proche de ta cible (écarts de moins de 3 points).</span></div>`}`
        : `<p class="muted">Définis une allocation cible (total 100 %) dans les réglages pour voir les écarts.</p>`}
    </div>
  </section>
  <section class="card">
    <div class="card-head"><h2>Lignes de placement</h2><span class="muted">${d.holdings.length} ligne${d.holdings.length > 1 ? "s" : ""}</span></div>
    ${hasHoldings ? `<div class="table-wrap"><table class="table"><thead><tr><th>Placement</th><th>Compte</th><th>Classe</th><th class="r">Quantité</th><th class="r">PRU</th><th class="r">Cours</th><th class="r">Valeur</th><th class="r">+/\u2212 value</th><th class="r">Frais/an</th><th></th></tr></thead><tbody>
      ${d.holdings.map((h) => `<tr>
        <td><b>${esc(h.name)}</b>${h.code ? ` <span class="muted">${esc(h.code)}</span>` : ""}</td>
        <td class="muted">${esc(h.account_name)}</td>
        <td><span class="key" style="display:inline-flex;align-items:center;gap:6px"><span class="swatch" style="background:var(${CLASS_COLORS[h.asset_class]})"></span>${esc(h.class_label)}</span></td>
        <td class="r">${h.quantity === null ? "—" : esc(num(h.quantity, 6))}</td>
        <td class="r">${h.pru === null ? "—" : esc(price(h.pru))}</td>
        <td class="r">${h.unit_price === null ? "—" : esc(price(h.unit_price))}</td>
        <td class="r"><b>${esc(eur(h.value))}</b></td>
        <td class="r ${h.gain > 0 ? "good" : h.gain < 0 ? "bad" : ""}">${h.gain === null ? "—" : `${esc(eur(h.gain, { sign: true }))}<div class="hint">${esc(signedPct(h.gain_pct))}</div>`}</td>
        <td class="r">${h.fees_pct ? `${esc(num(h.fees_pct, 2))} %<div class="hint">${esc(eur(h.fees_year))}</div>` : "—"}</td>
        <td class="r" style="white-space:nowrap"><button class="btn ghost icon-only" data-action="edit-holding" data-id="${h.id}" aria-label="Modifier ${esc(h.name)}">${icon("edit", 16)}</button><button class="btn ghost icon-only" data-action="delete-holding" data-id="${h.id}" aria-label="Supprimer ${esc(h.name)}">${icon("trash", 16)}</button></td>
      </tr>`).join("")}</tbody></table></div>
      <div class="hint">Les cours se mettent à jour à la main pour l'instant (bouton Modifier). Prochaine étape : cours en direct et connexion aux courtiers.</div>`
      : `<p class="muted">Décris le contenu de ton PEA, compte-titres, assurance-vie ou portefeuille crypto, ligne par ligne (quantité et cours) ou en valeur globale.</p><div><button class="btn primary" data-action="new-holding">${icon("plus")} Ajouter une ligne</button></div>`}
  </section>`;
  state.holdings = new Map(d.holdings.map((h) => [h.id, h]));
  mountCharts();
}

// ====================================================================== page : objectifs
async function renderGoals() {
  const d = await api("/api/goals");
  state.goals = new Map(d.goals.map((g) => [g.id, g]));
  const fi = d.independence;
  const STATUS = { atteint: "good", "en avance": "good", "dans les temps": "accent", "en retard": "over", "sans versement": "warning", "en cours": "" };
  main().innerHTML = `
  <header class="page-head">
    <div><div class="kicker">Projets</div><h1>Objectifs</h1></div>
    <div class="actions"><button class="btn primary" data-action="new-goal">${icon("plus")} Objectif</button></div>
  </header>
  ${d.goals.length ? `<section class="grid cols-3">${d.goals.map((g) => `
    <div class="card goal-card">
      <div class="goal-top"><div><h3>${esc(g.name)}</h3>${g.account_name ? `<div class="hint">Suivi sur : ${esc(g.account_name)}</div>` : ""}</div><span class="badge ${STATUS[g.status] || ""}">${esc(cap(g.status))}</span></div>
      <div class="goal-amounts"><span class="big">${esc(eur(g.saved))}</span><span class="muted">sur ${esc(eur(g.target))}</span></div>
      <div class="meter lg" role="img" aria-label="${esc(`${pct(g.pct)} de l'objectif`)}"><i class="${g.status === "atteint" ? "good" : ""}" style="width:${clamp(g.pct * 100, 0, 100)}%"></i></div>
      <div class="goal-lines">
        <span>${esc(pct(g.pct))} · reste ${esc(eur(g.remaining))}</span>
        ${g.monthly ? `<span>À ${esc(eur(g.monthly))}/mois : ${g.eta_label ? `atteint en ${esc(g.eta_label)}` : "atteint"}</span>` : "<span>Pas de versement mensuel prévu</span>"}
        ${g.deadline_label ? `<span>Date visée : ${esc(g.deadline_label)}${g.needed_monthly ? ` · ${esc(eur(g.needed_monthly))}/mois nécessaires` : ""}</span>` : ""}
      </div>
      <div class="actions"><button class="btn small" data-action="edit-goal" data-id="${g.id}">${icon("edit", 15)} Modifier</button><button class="btn small ghost" data-action="delete-goal" data-id="${g.id}">${icon("trash", 15)} Supprimer</button></div>
    </div>`).join("")}</section>`
    : emptyCard("Aucun objectif pour l'instant", "Apport immobilier, voyage, fonds d'urgence… Fixe un montant, une date et un versement mensuel : l'application calcule quand tu l'atteindras.", `<button class="btn primary" data-action="new-goal">${icon("plus")} Créer un objectif</button>`)}
  <section class="card" id="fi">
    <div class="card-head"><h2>Indépendance financière <span class="sub">simulation : quand ton capital pourrait-il couvrir tes dépenses ?</span></h2></div>
    <div class="form-grid">
      <label class="field"><span>Dépenses annuelles</span><input class="input" type="number" step="100" min="0" data-fi="expenses" value="${Math.round(fi.annual_expenses)}"><small>Moyenne de tes ${fi.months_used || 0} derniers mois × 12</small></label>
      <label class="field"><span>Épargne mensuelle</span><input class="input" type="number" step="50" min="0" data-fi="saving" value="${Math.round(fi.monthly_saving)}"><small>Revenus \u2212 dépenses, 6 derniers mois</small></label>
      <label class="field"><span>Capital de départ</span><input class="input" type="number" step="1000" min="0" data-fi="capital" value="${Math.round(fi.capital)}"><small>Patrimoine hors immobilier</small></label>
      <label class="field"><span>Rendement annuel (%)</span><input class="input" type="number" step="0.5" min="0" max="15" data-fi="rate" value="${fi.return_pct}"><small>Après inflation, c'est plus prudent</small></label>
      <label class="field"><span>Taux de retrait (%)</span><input class="input" type="number" step="0.25" min="1" max="10" data-fi="withdraw" value="${fi.withdrawal_pct}"><small>4 % : règle usuelle</small></label>
    </div>
    <div class="fi-result" id="fi-result"></div>
    <div id="fi-chart"></div>
    <div class="hint">Simulation indicative, à rendement constant : les marchés ne montent pas en ligne droite.</div>
  </section>`;
  updateFi();
}
function simulateFi() {
  const v = (k) => toNumber($(`[data-fi="${k}"]`)?.value) ?? 0;
  const expenses = v("expenses"), saving = v("saving"), capital = v("capital"), rate = v("rate") / 100, withdraw = v("withdraw") / 100;
  const target = withdraw > 0 ? expenses / withdraw : 0;
  const rm = (1 + rate) ** (1 / 12) - 1;
  let c = capital, months = null;
  const yearly = [{ year: 0, value: c }];
  for (let m = 1; m <= 12 * 60; m++) {
    c = c * (1 + rm) + saving;
    if (months === null && target > 0 && c >= target) months = m;
    if (m % 12 === 0) yearly.push({ year: m / 12, value: c });
    if (months !== null && m >= months + 60) break;
  }
  if (capital >= target && target > 0) months = 0;
  return { target, months, yearly };
}
function updateFi() {
  const box = $("#fi-result");
  if (!box) return;
  const r = simulateFi();
  const thisYear = new Date().getFullYear();
  const years = r.months === null ? null : r.months / 12;
  box.innerHTML = `
    <div><div class="f-label">Capital visé</div><div class="f-value">${esc(compactEur(r.target))}</div></div>
    <div><div class="f-label">Atteint</div><div class="f-value">${r.months === null ? "Pas en 60 ans" : r.months === 0 ? "Déjà atteint" : `en ${thisYear + Math.ceil(years)}`}</div></div>
    <div><div class="f-label">Dans</div><div class="f-value">${r.months === null ? "—" : `${esc(NF1.format(years))} ans`}</div></div>
    <div><div class="f-label">Revenu tiré du capital</div><div class="f-value">${esc(eur((r.target * (toNumber($('[data-fi="withdraw"]').value) || 0)) / 100 / 12))}/mois</div></div>`;
  const pts = r.yearly.map((p) => ({ label: String(thisYear + p.year), tip: `${thisYear + p.year} (dans ${p.year} an${p.year > 1 ? "s" : ""})`, value: Math.round(p.value) }));
  const holder = $("#fi-chart");
  holder.innerHTML = chartSlot({ type: "area", points: pts, name: "Capital projeté", target: { value: r.target, label: `Objectif ${compactEur(r.target)}`, name: "Objectif" }, aria: "Capital projeté année par année", height: 230, zero: true, format: (v) => compactEur(v) });
  mountCharts(holder);
}

// ====================================================================== page : comptes
async function renderAccounts() {
  const [d, bank] = await Promise.all([api("/api/accounts"), api("/api/banques")]);
  state.bank = bank;
  state.accounts = new Map(d.accounts.map((a) => [a.id, a]));
  const groups = Object.entries(state.meta.account_types).map(([type, label]) => [label, d.accounts.filter((a) => a.type === type)]).filter(([, list]) => list.length);
  main().innerHTML = `
  <header class="page-head">
    <div><div class="kicker">Patrimoine net ${esc(eur(d.net_worth))}</div><h1>Comptes</h1></div>
    <div class="actions"><button class="btn ghost" data-action="import">${icon("upload")} Importer un relevé</button><button class="btn" data-action="new-account">${icon("plus")} Compte à la main</button><button class="btn primary" data-action="connect">${icon("link")} ${bank.configured ? "Ajouter une banque" : "Connecter une banque"}</button></div>
  </header>
  ${demoBanner()}
  ${bankCard(bank)}
  ${d.accounts.length ? `<section class="card"><div class="table-wrap"><table class="table accounts-table">
    <colgroup><col style="width:30%"><col style="width:14%"><col style="width:20%"><col style="width:18%"><col></colgroup>
    <thead><tr><th>Compte</th><th class="r">Valeur</th><th>Source</th><th>Mise à jour</th><th></th></tr></thead>
    ${groups.map(([label, list]) => `<tbody>
      <tr class="group-row"><td colspan="5"><span>${esc(label)}</span><span class="muted">${esc(eur(list.reduce((s, a) => s + a.value, 0)))}</span></td></tr>
      ${list.map((a) => `<tr>
        <td><b>${esc(a.name)}</b>${a.institution ? `<div class="hint">${esc(a.institution)}</div>` : ""}</td>
        <td class="r"><b>${esc(eur(a.value))}</b>${!a.balance_known ? `<div><span class="badge warning">${icon("alert", 12)} Solde à renseigner</span></div>` : ""}</td>
        <td class="muted">${a.holding_count ? `${a.holding_count} ligne${a.holding_count > 1 ? "s" : ""} de placement` : a.tx_count ? `${NF0.format(a.tx_count)} opérations importées` : "Valeur saisie à la main"}</td>
        <td class="muted">${a.last_import ? `Import ${esc(relTime(a.last_import))}` : `Solde au ${esc(shortDate(a.balance_date))}`}${a.last_tx ? `<div class="hint">Dernière opération : ${esc(shortDate(a.last_tx))}</div>` : ""}</td>
        <td class="r" style="white-space:nowrap">
          ${["courant", "epargne", "credit", "autre"].includes(a.type) ? `<button class="btn small" data-action="import" data-account="${a.id}">${icon("upload", 15)} Importer</button>` : ""}
          ${a.holding_count || ["investissement", "assurance-vie", "crypto"].includes(a.type) ? `<button class="btn small" data-action="new-holding" data-account="${a.id}">${icon("plus", 15)} Ligne</button>` : ""}
          <button class="btn ghost icon-only" data-action="edit-account" data-id="${a.id}" aria-label="Modifier ${esc(a.name)}">${icon("edit", 16)}</button>
          <button class="btn ghost icon-only" data-action="delete-account" data-id="${a.id}" aria-label="Supprimer ${esc(a.name)}">${icon("trash", 16)}</button>
        </td></tr>`).join("")}</tbody>`).join("")}
    </table></div></section>` : emptyCard("Aucun compte pour l'instant", "Ajoute ta première banque : ses comptes apparaîtront ici et se mettront à jour tout seuls. Livret, PEA, assurance-vie, crypto ou bien immobilier sans connexion se saisissent à la main.", `<button class="btn primary" data-action="connect">${icon("link")} ${bank.configured ? "Ajouter une banque" : "Connecter une banque"}</button><button class="btn" data-action="new-account">${icon("plus")} Compte à la main</button><button class="btn ghost" data-action="import">${icon("upload")} Importer un relevé</button>`)}
  ${d.imports.length ? `<section class="card"><div class="card-head"><h2>Derniers imports</h2></div><div class="table-wrap"><table class="table"><thead><tr><th>Fichier</th><th>Compte</th><th>Période</th><th class="r">Ajoutées</th><th class="r">Déjà présentes</th><th class="r">Date</th></tr></thead><tbody>
    ${d.imports.map((i) => `<tr><td>${icon("file", 15)} ${esc(i.filename || "—")}<div class="hint">${esc(i.format)}</div></td><td>${esc(i.account_name)}</td><td class="muted">${esc(shortDate(i.date_min))} → ${esc(shortDate(i.date_max))}</td><td class="r">${NF0.format(i.added)}</td><td class="r muted">${NF0.format(i.duplicates)}</td><td class="r muted">${esc(relTime(i.created_at))}</td></tr>`).join("")}
  </tbody></table></div></section>` : ""}`;
  const back = (state.params || new URLSearchParams()).get("retour");
  if (back) { history.replaceState(null, "", "#/comptes"); state.params = new URLSearchParams(); bankReturned(back); }
}

// départ vers la banque, noté dans ce navigateur : « retour non reconnu » ne s'affiche qu'à quelqu'un qui vient
// vraiment d'y aller (un autre site peut ouvrir l'adresse de retour, pas faire croire à une connexion ratée)
const BANK_TRIP = "patrimoine.banque.depart";
const BANK_TRIP_MAX = 30 * 60 * 1000;
// la banque renvoie elle-même vers Patrimoine : adresse http://localhost:8502/…, ou https://localhost:8502/… quand le
// cadenas est actif (la page en cours est alors en https, donc le navigateur reconnaît le certificat)
const autoReturn = () => state.bank.auto_return
  || (location.protocol === "https:" && String(state.bank.redirect_url || "").startsWith(`${location.origin}/`));
function noteBankTrip() { try { localStorage.setItem(BANK_TRIP, String(Date.now())); } catch { /* stockage indisponible */ } }
function takeBankTrip() {
  let at = 0;
  try { at = Number(localStorage.getItem(BANK_TRIP)) || 0; localStorage.removeItem(BANK_TRIP); } catch { /* stockage indisponible */ }
  return at > 0 && Date.now() - at >= 0 && Date.now() - at < BANK_TRIP_MAX;
}

// retour de la banque : l'adresse ne porte qu'un numéro à usage unique ; le message ou le lien ouvert sont lus
// sur le serveur. Un autre site peut ouvrir l'application, pas y faire afficher un texte ni une fenêtre de son choix.
async function bankReturned(key) {
  const tripped = takeBankTrip();
  if (key === "inconnu") {
    if (tripped) toast("Retour de la banque non reconnu (demande expirée ou déjà utilisée) : recommence depuis « Ajouter une banque » si la connexion n'apparaît pas.", "error");
    return;
  }
  let r;
  try { r = await api(`/api/banques/retour/${encodeURIComponent(key)}`); } catch { return; }   // déjà affiché ou expiré
  if (r.error) toast(r.error, "error"); else await openBankMap(r.link_id);
}

// ---------------------------------------------------------------- connexion automatique (Enable Banking)
function bankCard(b) {
  if (!b.configured) return `<section class="card insight">
    <div class="insight-head">${icon("link", 16)} Connexion automatique aux banques</div>
    <p class="insight-main">Relie La Banque Postale, le Crédit Agricole ou Revolut : les opérations et les soldes arrivent tout seuls, en lecture seule, via Enable Banking (agrégateur agréé DSP2, gratuit pour tes propres comptes). Mise en place : une dizaine de minutes.</p>
    <div class="actions"><button class="btn primary" data-action="bank-setup">${icon("link")} Configurer la connexion</button></div>
  </section>`;
  return `<section class="card">
    <div class="card-head"><h2>Connexion automatique <span class="sub">Enable Banking · lecture seule</span></h2>
      <div class="actions"><button class="btn small" data-action="bank-sync">${icon("repeat", 15)} Synchroniser</button><button class="btn small primary" data-action="bank-add">${icon("plus", 15)} Ajouter une banque</button><button class="btn ghost icon-only" data-action="bank-setup" aria-label="Réglages de la connexion">${icon("sliders", 16)}</button></div></div>
    ${b.links.length ? `<div class="list">${b.links.map(bankLinkRow).join("")}</div>` : '<p class="muted">Aucune banque reliée pour l\'instant : « Ajouter une banque ».</p>'}
    <div class="hint">Synchronisation à l'ouverture de l'application puis toutes les 6 heures tant qu'elle reste ouverte. Accord à renouveler auprès de la banque au plus tous les 180 jours.</div>
  </section>`;
}
function bankLinkRow(l) {
  const status = l.status === "actif" ? `<span class="badge good">${icon("check", 12)} Active${l.valid_until ? ` jusqu'au ${esc(shortDate(l.valid_until))}` : ""}</span>`
    : l.status === "expire" ? `<span class="badge over">${icon("alert", 12)} Accord expiré</span>`
    : l.status === "erreur" ? `<span class="badge over">${icon("alert", 12)} Erreur</span>`
    : `<span class="badge warning">${icon("alert", 12)} Connexion inachevée</span>`;
  const accounts = l.accounts.map((a) => `${esc(a.name)} ${a.iban_masked ? `<span class="muted">${esc(a.iban_masked)}</span>` : ""} → ${a.account_name ? `<b>${esc(a.account_name)}</b>` : '<span class="muted">non suivi</span>'}`).join("<br>");
  return `<div class="list-row" style="align-items:flex-start">
    <div class="avatar">${icon("bank", 18)}</div>
    <div class="grow"><div class="bank-title"><b>${esc(l.bank)}</b>${status}</div>
      <div class="meta" style="white-space:normal;margin-top:4px">${accounts || "Aucun compte"}</div>
      ${l.last_error ? `<div class="hint bad">${esc(l.last_error)}</div>` : ""}
      <div class="hint">${l.last_sync ? `Synchronisée ${esc(relTime(l.last_sync))}` : "Pas encore synchronisée"}</div></div>
    <div class="actions">${l.status !== "actif" ? `<button class="btn small" data-action="bank-reconnect" data-id="${l.id}">${icon("link", 15)} Reconnecter</button>` : ""}
      ${l.accounts.length ? `<button class="btn small ghost" data-action="bank-map" data-id="${l.id}">Comptes suivis</button>` : ""}
      <button class="btn ghost icon-only" data-action="bank-remove" data-id="${l.id}" aria-label="Retirer ${esc(l.bank)}">${icon("trash", 16)}</button></div>
  </div>`;
}
function openBankSetup() {
  const b = state.bank;
  const dlg = openModal({
    title: "Connexion automatique",
    wide: true,
    body: `
      <div class="note">${icon("info")}<span>Enable Banking est un agrégateur agréé (DSP2) : il lit tes comptes <b>en lecture seule</b>, avec ton accord donné sur le site de ta banque. Son mode « restreint » est <b>gratuit pour un usage personnel</b> et ne donne accès qu'aux comptes que tu relies toi-même. Les données passent par Enable Banking puis sont enregistrées sur cet ordinateur.</span></div>
      <ol class="steps">
        <li>Crée un compte sur <a href="${esc(b.control_panel)}" target="_blank" rel="noopener">enablebanking.com</a>, puis une application avec l'environnement <b>Production</b>.</li>
        <li>Remplis le formulaire : nom <code>Patrimoine</code>, description <code>Tableau de bord personnel de mes comptes, usage non commercial</code> <button type="button" class="link-btn" data-copy="Tableau de bord personnel de mes comptes, usage non commercial">Copier</button>, ton adresse e-mail pour la protection des données, et ces deux pages :
          <br>politique de confidentialité <button type="button" class="link-btn" data-copy="${esc(b.privacy_url)}">Copier l'adresse</button> · conditions d'utilisation <button type="button" class="link-btn" data-copy="${esc(b.terms_url)}">Copier l'adresse</button></li>
        <li>Adresse de redirection (« Redirect URL ») : <code>${esc(b.redirect_url)}</code> <button type="button" class="link-btn" data-copy="${esc(b.redirect_url)}">Copier</button>. Si le panneau refuse une adresse en http, mets la même en https : tu colleras alors l'adresse de retour à la main (c'est prévu), sauf si tu actives le cadenas (Réglages, Connexion sécurisée) : le retour se fait alors tout seul.</li>
        <li>Laisse le panneau créer la clé dans le navigateur : un fichier <b>.pem</b> part dans tes Téléchargements. Garde-le, il ne peut pas être récupéré.</li>
        <li>Sur la page de l'application, clique <b>« Activate by linking accounts »</b> et relie <b>chacune</b> de tes banques (La Banque Postale, Crédit Agricole, Revolut) : une banque non reliée ici ne renverra aucun compte.</li>
        <li>Reviens ici et dépose le fichier .pem : l'identifiant se remplit tout seul.</li>
      </ol>
      <div class="form-grid">
        <label class="field"><span>Application ID (entre parenthèses dans le panneau)</span><input class="input" name="app_id" value="${esc(b.app_id)}" required autocomplete="off" spellcheck="false" data-lpignore="true" data-form-type="other" placeholder="ex. 7e670dee-b8f0-4bc8-bf1f-…"><small>Se remplit tout seul avec le fichier .pem</small></label>
        <label class="field"><span>Clé privée (.pem)</span><input class="input" type="file" name="pem" accept=".pem,.key,text/plain"><small>${b.configured ? "Déjà enregistrée : laisse vide pour la garder" : "Le fichier téléchargé à l'étape 4"}</small></label>
        <label class="field"><span>Adresse de retour</span><input class="input" name="redirect_url" value="${esc(b.redirect_url)}"><small>Identique à celle déclarée chez Enable Banking</small></label>
      </div>
      <div class="note">${icon("lock")}<span>La clé reste sur cet ordinateur, chiffrée avec tes données (elle ne s'ouvre qu'avec ton code PIN ou ton code de secours), et n'est jamais affichée. Tu peux ensuite supprimer le fichier .pem de tes Téléchargements.</span></div>`,
    foot: `${b.configured ? `<button type="button" class="btn danger left" data-forget>${icon("trash", 16)} Oublier la configuration</button>` : ""}<button type="submit" class="btn primary">${icon("check")} Enregistrer et tester</button>`,
    onSubmit: async (form, d) => {
      const body = { app_id: form.app_id.value.trim(), redirect_url: form.redirect_url.value.trim() };
      const file = form.pem.files[0];
      if (file) body.private_key = await file.text();
      const r = await api("/api/banques/config", { method: "POST", body });
      d.close();
      await loadMeta();
      state.bank = await api("/api/banques");
      if (!r.ok) { showChecks("Configuration enregistrée, mais le test a échoué", [r.message], false); return; }
      if (r.warnings?.length) { showChecks(`Application « ${r.application?.name || "Enable Banking"} » trouvée, avec un point à vérifier`, r.warnings, true); return; }
      toast(`Connexion prête : application « ${r.application?.name || "Enable Banking"} »${r.adopted_redirect ? ` (adresse de retour reprise : ${r.adopted_redirect})` : ""}`);
      openBankAdd();
    },
  });
  const pem = $('[name="pem"]', dlg), appId = $('[name="app_id"]', dlg);
  pem.addEventListener("change", () => {
    // le panneau nomme le fichier d'après l'identifiant de l'application
    const m = pem.files[0]?.name.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i);
    if (m) appId.value = m[0];          // le nom du fichier fait foi : il vient de la même application
  });
  $("[data-forget]", dlg)?.addEventListener("click", async () => {
    dlg.close();
    if (await confirmBox("Oublier l'identifiant et supprimer la clé privée de cet ordinateur ? Les banques reliées ne se synchroniseront plus.", { ok: "Oublier", danger: true })) {
      await api("/api/banques/config", { method: "DELETE" }).catch(fail); toast("Configuration supprimée"); renderPage(false);
    }
  });
}
const COUNTRIES = [["FR", "France"], ["*", "Tous les pays"], ["LT", "Lituanie (Revolut)"], ["BE", "Belgique"], ["DE", "Allemagne"], ["ES", "Espagne"], ["IT", "Italie"], ["LU", "Luxembourg"], ["NL", "Pays-Bas"], ["PT", "Portugal"], ["IE", "Irlande"]];
function showChecks(title, messages, canContinue) {
  const dlg = openModal({
    title,
    body: messages.map((t) => `<div class="note warn">${icon("alert")}<span>${esc(t)}</span></div>`).join("")
      + '<p class="muted" style="margin:0">Corrige dans le panneau Enable Banking, puis reviens ici.</p>',
    foot: `<button type="button" class="btn" data-again>${icon("sliders", 16)} Revoir la configuration</button>${canContinue ? `<button type="button" class="btn primary" data-go>${icon("link", 16)} Ajouter une banque quand même</button>` : ""}`,
  });
  $("[data-again]", dlg).addEventListener("click", () => { dlg.close(); openBankSetup(); });
  $("[data-go]", dlg)?.addEventListener("click", () => { dlg.close(); openBankAdd(); });
  renderPage(false);
}
function openBankAdd(link = null, paste = null) {
  const dlg = openModal({
    title: link ? `Reconnecter ${link.bank}` : "Ajouter une banque",
    wide: true,
    body: `
      <div class="filters">
        <select class="input" name="country" aria-label="Pays de la banque">${selectOptions(COUNTRIES, link?.country || "FR")}</select>
        <label class="search"><span class="sr-only">Chercher une banque</span>${icon("search", 16)}<input class="input" name="q" value="${esc(link?.bank || "")}" placeholder="La Banque Postale, Crédit Agricole, Revolut…" autocomplete="off"></label>
      </div>
      <div class="hint" id="bank-count"></div>
      <div class="bank-list" id="bank-list"><div class="loading">Chargement des banques…</div></div>
      <div class="note">${icon("info")}<span>Tu vas passer sur le site de ta banque pour donner ton accord (lecture seule), puis revenir ici. Crédit Agricole : choisis ta caisse régionale, la validation se fait dans l'application Ma Banque. Si Revolut n'apparaît pas en France, essaie Lituanie.</span></div>
      <details><summary class="muted" style="cursor:pointer">La banque t'a renvoyé vers une page qui ne s'affiche pas ?</summary>
        <div class="filters" style="margin-top:10px"><input class="input" name="pasted" placeholder="Colle ici l'adresse complète de cette page (…?code=…&state=…)" style="flex:1 1 320px;width:auto"><button type="button" class="btn" data-paste>${icon("check", 15)} Valider</button></div>
      </details>`,
  });
  const listBox = $("#bank-list", dlg), country = $('[name="country"]', dlg), q = $('[name="q"]', dlg);
  let banks = [];
  const norm = (x) => x.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const countryName = () => COUNTRIES.find(([c]) => c === country.value)?.[1] || country.value;
  const draw = () => {
    const needle = norm(q.value.trim());
    const all = country.value === "*";
    const shown = banks.filter((b) => !needle || norm(b.name).includes(needle)).slice(0, 80);
    $("#bank-count", dlg).textContent = `${NF0.format(banks.length)} banque${banks.length > 1 ? "s" : ""} disponible${banks.length > 1 ? "s" : ""} (${countryName()})`;
    listBox.innerHTML = shown.length ? shown.map((b) => `<button type="button" class="bank-item" data-name="${esc(b.name)}" data-country="${esc(b.country)}" data-validity="${esc(b.max_validity || "")}">${icon("bank", 16)}<span>${esc(b.name)}${all ? ` <span class="muted">· ${esc(b.country)}</span>` : ""}</span>${b.beta ? '<span class="badge">bêta</span>' : ""}${b.personal ? "" : '<span class="badge">pro</span>'}</button>`).join("")
      : `<div><p class="muted" style="margin:0 0 10px">Aucune banque ne correspond${q.value.trim() ? ` à « ${esc(q.value.trim())} »` : ""} (${esc(countryName())}).</p>${all ? "" : '<button type="button" class="btn small" data-all>Chercher dans tous les pays</button>'}</div>`;
    $("[data-all]", listBox)?.addEventListener("click", () => { country.value = "*"; load(); });
  };
  const load = async () => {
    listBox.innerHTML = '<div class="loading">Chargement des banques…</div>';
    $("#bank-count", dlg).textContent = "";
    try {
      if (country.value === "*") {
        banks = [];
        for (const [c] of COUNTRIES.filter(([c]) => c !== "*")) {
          try { banks = banks.concat(await api(`/api/banques/aspsps?country=${c}`)); } catch { /* pays indisponible */ }
        }
        banks.sort((a, b) => a.name.localeCompare(b.name, "fr") || a.country.localeCompare(b.country));
      } else {
        banks = await api(`/api/banques/aspsps?country=${country.value}`);
      }
      draw();
    }
    catch (err) {
      listBox.innerHTML = `<div class="note error">${icon("alert")}<span>${esc(err.message)}</span></div>
        <div><button type="button" class="btn small" data-review>${icon("sliders", 15)} Revoir la configuration</button></div>`;
      $("[data-review]", listBox).addEventListener("click", () => { dlg.close(); openBankSetup(); });
    }
  };
  country.addEventListener("change", load);
  q.addEventListener("input", draw);
  listBox.addEventListener("click", async (e) => {
    const btn = e.target.closest(".bank-item");
    if (!btn) return;
    btn.disabled = true;
    try {
      const r = await api("/api/banques/connexion", { method: "POST", body: { name: btn.dataset.name, country: btn.dataset.country, link_id: link?.id || null, max_validity: Number(btn.dataset.validity) || null } });
      if (autoReturn()) { noteBankTrip(); location.href = r.url; return; }
      showPasteStep(btn.dataset.name, r.url);
    } catch (err) { btn.disabled = false; fail(err); }
  });
  // adresse de retour en https (ou ailleurs) : la banque s'ouvre dans un nouvel onglet, on colle l'adresse de retour ici
  const showPasteStep = (bankName, url) => {
    if (!/^https:\/\//.test(String(url))) return;    // adresse de la banque : https seulement (le serveur le vérifie aussi)
    // quitter l'onglet pour la banque verrouille Patrimoine : après déverrouillage, cette étape revient d'elle-même
    Verrou.setResume({ type: "banque-coller", linkId: link ? link.id : null, bank: bankName, url });
    dlg.addEventListener("close", () => { if (Verrou.isUnlocked()) Verrou.setResume(null); });
    $(".modal-body", dlg).innerHTML = `
      <ol class="steps">
        <li><a class="btn primary" href="${esc(url)}" target="_blank" rel="noopener">${icon("link", 16)} Ouvrir ${esc(bankName)}</a> : la page de ta banque s'ouvre dans un nouvel onglet. Donne ton accord (identifiant, puis validation dans l'application de la banque).</li>
        <li>À la fin, ton navigateur affiche une <b>page d'erreur</b> (« Ce site ne peut pas fournir de connexion sécurisée » ou « Impossible d'accéder au site ») : c'est normal.</li>
        <li>Copie l'adresse complète de cette page (clic dans la barre d'adresse, Ctrl+A, Ctrl+C). Elle commence par <code>${esc(state.bank.redirect_url)}?code=</code>. Reviens dans cet onglet et colle-la ici :</li>
      </ol>
      <div class="filters"><input class="input" name="pasted" placeholder="https://localhost:8502/api/banques/retour?code=…&state=…" style="flex:1 1 320px;width:auto" autocomplete="off"><button type="button" class="btn primary" data-paste-now>${icon("check", 15)} Valider</button></div>
      <div class="hint">Fais-le dans les minutes qui suivent : le code de la banque n'est valable que peu de temps. Sinon, recommence avec « Ajouter une banque ».</div>`;
    const go = async () => {
      try {
        const res = await api("/api/banques/retour", { method: "POST", body: { url: $('[name="pasted"]', dlg).value } });
        dlg.close(); await openBankMap(res.link_id);
      } catch (err) { fail(err); }
    };
    $("[data-paste-now]", dlg).addEventListener("click", go);
    $('[name="pasted"]', dlg).addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); go(); } });
  };
  $("[data-paste]", dlg).addEventListener("click", async () => {
    try {
      const r = await api("/api/banques/retour", { method: "POST", body: { url: $('[name="pasted"]', dlg).value } });
      dlg.close(); await openBankMap(r.link_id);
    } catch (err) { fail(err); }
  });
  if (paste) showPasteStep(paste.bank, paste.url);
  else load();
}
async function openBankMap(linkId) {
  state.bank = await api("/api/banques");
  const link = state.bank.links.find((l) => l.id === linkId);
  if (!link) return toast("Connexion introuvable : recommence depuis « Ajouter une banque ».", "error");
  if (!link.accounts.length) return toast(`${link.bank} n'a renvoyé aucun compte : vérifie que le compte est bien relié dans le panneau Enable Banking.`, "error");
  await loadMeta();
  openModal({
    title: `Comptes ${link.bank}`,
    body: `<p class="muted" style="margin:0">Choisis où ranger chaque compte. Pour un compte que tu importais déjà par relevé, choisis-le : les opérations déjà présentes ne seront pas doublées.</p>
      ${link.accounts.map((a) => `<label class="field"><span><b>${esc(a.name)}</b> <span class="muted">${esc(a.iban_masked || "")}</span></span>
        <select class="input" data-uid="${esc(a.uid)}">
          <option value="new" ${a.account_id ? "" : "selected"}>＋ Nouveau compte « ${esc(a.name)} »</option>
          ${state.meta.accounts.map((x) => `<option value="${x.id}" ${x.id === a.account_id ? "selected" : ""}>${esc(x.name)}${x.institution ? ` (${esc(x.institution)})` : ""}</option>`).join("")}
          <option value="none">Ne pas suivre ce compte</option></select></label>`).join("")}`,
    foot: `<button type="submit" class="btn primary">${icon("check")} Enregistrer et synchroniser</button>`,
    onSubmit: async (form, d) => {
      const accounts = $$("select[data-uid]", form).map((sel) => ({ uid: sel.dataset.uid, account_id: sel.value }));
      const r = await api("/api/banques/comptes", { method: "POST", body: { link_id: linkId, accounts } });
      d.close();
      if (r.errors?.length) toast(r.errors[0].error, "error");
      else toast(`${link.bank} synchronisée : ${NF0.format(r.added)} opération${r.added > 1 ? "s" : ""} ajoutée${r.added > 1 ? "s" : ""}`);
      state.month = null; await refresh();
    },
  });
}

// ====================================================================== page : réglages
async function renderSettings() {
  const [settings, rules, lock, passkeys, events, https] = await Promise.all([api("/api/settings"), api("/api/rules"), api("/api/verrou"),
    api("/api/verrou/biometrie"), api("/api/verrou/journal"), api("/api/https")]);
  Verrou.setStatus(lock);
  const m = state.meta;
  const expenseCats = m.categories.filter((c) => c.kind === "depense");
  const target = settings.allocation_cible || {};
  main().innerHTML = `
  <header class="page-head"><div><div class="kicker">Personnalisation</div><h1>Réglages</h1></div></header>
  ${securityCard(lock, passkeys, events)}
  ${httpsCard(https)}
  <section class="grid cols-2">
    <form class="card" data-form="profile">
      <div class="card-head"><h2>Profil et objectifs</h2></div>
      <div class="form-grid">
        <label class="field"><span>Prénom (pour l'accueil)</span><input class="input" name="prenom" value="${esc(settings.prenom)}" maxlength="40"></label>
        <label class="field"><span>Objectif de taux d'épargne (%)</span><input class="input" name="objectif_epargne" type="number" min="0" max="90" step="1" value="${esc(settings.objectif_epargne)}"></label>
        <label class="field"><span>Fonds d'urgence visé (mois de dépenses)</span><input class="input" name="fonds_urgence_mois" type="number" min="1" max="24" step="0.5" value="${esc(settings.fonds_urgence_mois)}"></label>
        <label class="field"><span>Rendement annuel supposé (%)</span><input class="input" name="rendement_annuel" type="number" min="0" max="15" step="0.5" value="${esc(settings.rendement_annuel)}"><small>Projections et coût des frais</small></label>
        <label class="field"><span>Taux de retrait (%)</span><input class="input" name="taux_retrait" type="number" min="1" max="10" step="0.25" value="${esc(settings.taux_retrait)}"><small>Indépendance financière</small></label>
      </div>
      <div><button class="btn primary">Enregistrer</button></div>
    </form>
    <form class="card" data-form="allocation">
      <div class="card-head"><h2>Allocation cible</h2><span class="muted" id="alloc-sum"></span></div>
      <div class="form-grid">${Object.entries(m.asset_classes).map(([id, label]) => `<label class="field"><span><span class="swatch" style="background:var(${CLASS_COLORS[id]});margin-right:6px"></span>${esc(label)} (%)</span><input class="input" type="number" min="0" max="100" step="1" name="${esc(id)}" value="${esc(target[id] ?? 0)}" data-input="alloc-sum"></label>`).join("")}</div>
      <div class="hint">Le total doit faire 100 %. Sert aux suggestions de rééquilibrage (page Investissements).</div>
      <div><button class="btn primary">Enregistrer</button></div>
    </form>
  </section>
  <form class="card" data-form="budgets">
    <div class="card-head"><h2>Budgets mensuels</h2><span class="muted" id="budget-sum"></span></div>
    <div class="form-grid">${expenseCats.map((c) => `<label class="field"><span>${icon(c.icon, 14)} ${esc(c.label)}</span><input class="input" type="number" min="0" step="10" name="${esc(c.id)}" placeholder="—" value="${esc(m.budgets[c.id] ?? "")}" data-input="budget-sum"></label>`).join("")}</div>
    <div class="hint">Laisse vide pour ne pas suivre une catégorie. Les remboursements (crédits) sont déduits des dépenses de leur catégorie.</div>
    <div><button class="btn primary">Enregistrer les budgets</button></div>
  </form>
  <section class="card">
    <div class="card-head"><h2>Règles de classement</h2><span class="muted">${rules.length ? `${rules.length} règle${rules.length > 1 ? "s" : ""} personnelle${rules.length > 1 ? "s" : ""}` : "Aucune règle personnelle"}</span></div>
    <p class="muted" style="margin:0">Une règle classe toute opération dont le libellé contient ces mots (mots entiers ; « * » à la fin pour un début de mot, ex. PHARMA*). Elles passent avant le classement automatique.</p>
    <form class="filters" data-form="rule">
      <input class="input" name="pattern" placeholder="Mots du libellé, ex. SCI LES LILAS" required style="flex:1 1 240px;width:auto">
      <select class="input" name="category" aria-label="Catégorie">${categoryOptions("autres")}</select>
      <button class="btn primary">${icon("plus", 16)} Ajouter</button>
    </form>
    ${rules.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Libellé contient</th><th>Catégorie</th><th class="r"></th></tr></thead><tbody>${rules.map((r) => `<tr><td><code>${esc(r.pattern)}</code></td><td>${icon(catIcon(r.category), 14)} ${esc(r.category_label)}</td><td class="r"><button class="btn ghost icon-only" data-action="delete-rule" data-id="${r.id}" aria-label="Supprimer la règle ${esc(r.pattern)}">${icon("trash", 16)}</button></td></tr>`).join("")}</tbody></table></div>` : ""}
  </section>
  <section class="card">
    <div class="card-head"><h2>Données</h2></div>
    <div class="note">${icon("lock")}<span>Tout est enregistré dans <code>${esc(m.data_dir)}</code>, sur cet ordinateur, chiffré : sans ton code PIN ou ton code de secours, le fichier est illisible. L'application n'écoute que sur l'ordinateur lui-même (127.0.0.1) et n'envoie rien sur internet. Fais une sauvegarde de temps en temps : si tu perdais les deux codes, elle serait le seul moyen de retrouver tes données.</span></div>
    <div class="actions">
      <button class="btn" data-action="export">${icon("download")} Exporter une sauvegarde</button>
      <label class="btn">${icon("upload")} Restaurer une sauvegarde<input type="file" accept=".json,application/json" data-change="restore" hidden></label>
      <button class="btn" data-action="demo">${icon("sparkle")} Charger les données de démo</button>
      <button class="btn danger" data-action="wipe">${icon("trash")} Tout effacer</button>
    </div>
  </section>`;
  updateSums();
}
// ---------------------------------------------------------------- verrouillage (code PIN, biométrie)
function securityCard(lock, passkeys, events = []) {
  const idle = [1, 2, 5, 10, 15, 30].map((m) => [m, `${m} minute${m > 1 ? "s" : ""} sans activité`]);
  const background = [[0, "Verrouiller aussitôt"], [60, "Verrouiller après 1 minute"], [300, "Verrouiller après 5 minutes"]];
  const onLocalhost = location.hostname === "localhost";
  return `<section class="card" id="securite">
    <div class="card-head"><h2>Verrouillage</h2><span class="badge good">${icon("lock", 12)} Code PIN actif</span></div>
    <div class="form-grid">
      <label class="field"><span>Verrouiller après</span><select class="input" data-change="lock-idle">${selectOptions(idle, lock.idle_minutes)}</select></label>
      <label class="field"><span>Quand tu quittes l'onglet</span><select class="input" data-change="lock-bg">${selectOptions(background, lock.background_seconds)}</select></label>
      ${passkeys.length ? `<label class="field"><span>Déverrouiller d'abord avec</span><select class="input" data-change="lock-pref">${selectOptions([["pin", "Le code PIN"], ["biometrie", "La biométrie"]], lock.preferred)}</select></label>` : ""}
    </div>
    ${passkeys.length ? `<div class="list">${passkeys.map((k) => `<div class="list-row"><div class="avatar">${icon("lock", 16)}</div>
      <div class="grow"><div class="name">${esc(k.name)}</div><div class="meta">${k.last_used_at ? `Dernière utilisation ${esc(relTime(k.last_used_at))}` : "Pas encore utilisée"} · ${k.opens_data ? "ouvre aussi tes données après un redémarrage" : "après un redémarrage, le code PIN d'abord"}</div></div>
      <button class="btn ghost icon-only" data-action="bio-remove" data-id="${Number(k.id)}" aria-label="Retirer ${esc(k.name)}">${icon("trash", 16)}</button></div>`).join("")}</div>`
      : '<p class="muted" style="margin:0">Biométrie non activée : seul le code PIN déverrouille Patrimoine.</p>'}
    <div class="actions">
      <button class="btn" data-action="pin-change">${icon("edit", 16)} Modifier le code PIN</button>
      ${onLocalhost ? `<button class="btn" data-action="bio-add">${icon("plus", 16)} ${passkeys.length ? "Ajouter un appareil" : "Activer la biométrie"}</button>` : ""}
      <button class="btn" data-action="recovery-new">${icon("repeat", 16)} Nouveau code de secours</button>
      <button class="btn" data-action="lock">${icon("lock", 16)} Verrouiller maintenant</button>
    </div>
    ${lock.has_recovery ? "" : `<div class="note warn">${icon("alert")}<span>Aucun code de secours valable : sans lui, un code PIN oublié ou bloqué ne se récupère qu'en ligne de commande. Crée-en un.</span></div>`}
    ${events.length ? `<details class="journal"><summary>Journal de sécurité <span class="muted">(${events.length} derniers événements)</span></summary>
      <ul>${events.map((e) => `<li class="${/echec|bloque|desactive/.test(e.event) ? "bad" : ""}"><span class="num muted">${esc(new Date(e.at).toLocaleString("fr-FR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }))}</span> ${esc(e.label)}${e.detail ? ` <span class="muted">· ${esc(e.detail)}</span>` : ""}</li>`).join("")}</ul></details>` : ""}
    <div class="hint">Le code PIN n'est jamais enregistré : il ouvre la clé de tes données, chiffrées sur cet ordinateur (dérivation argon2id). Les actions sensibles (export, restauration, effacement, connexion bancaire, biométrie, verrouillage plus tardif) redemandent le PIN (ou la biométrie) au-delà d'une minute. 5 erreurs : blocage temporaire, de plus en plus long ; 10 erreurs : code de secours obligatoire. La biométrie passe par les clés d'accès de l'appareil (empreinte, visage, téléphone) : Patrimoine ne reçoit aucune donnée biométrique.${onLocalhost ? "" : " Elle fonctionne seulement à l'adresse localhost:8502."}</div>
  </section>`;
}
// ---------------------------------------------------------------- cadenas (https://localhost, facultatif)
const CERT_MANAGER = "chrome://certificate-manager";
function httpsCard(h) {
  const head = (badge) => `<div class="card-head"><h2>Connexion sécurisée</h2>${badge}</div>`;
  const until = h.expires ? new Date(`${h.expires}T12:00:00`).toLocaleDateString("fr-FR", { day: "numeric", month: "long", year: "numeric" }) : "";
  const about = h.active ? `<div class="hint">Certificat « ${esc(h.name)} », valable jusqu'au ${esc(until)}. Il ne vaut que pour localhost : Chrome le refuserait pour tout autre site, et la clé qui l'a signé a été détruite aussitôt (personne ne peut en signer d'autres). Empreinte SHA-256 : <span class="num">${esc(h.fingerprint)}</span></div>` : "";
  if (location.protocol === "https:") {
    return `<section class="card" id="cadenas">${head(`<span class="badge good">${icon("lock", 12)} Cadenas actif</span>`)}
      <p class="muted" style="margin:0">Chrome reconnaît le certificat de Patrimoine : la page est chiffrée (https), avec le cadenas dans la barre d'adresse. L'adresse en http reste valable (lanceur, retour de la banque) et bascule ici d'elle-même.</p>
      ${about}
      <div class="actions"><button class="btn" data-action="https-off">${icon("trash", 16)} Désactiver</button></div>
    </section>`;
  }
  if (!h.active || h.expired) {
    return `<section class="card" id="cadenas">${head(h.expired ? '<span class="badge warning">Certificat expiré</span>' : '<span class="badge">Adresse en http</span>')}
      <p class="muted" style="margin:0">Chrome écrit « connexion non sécurisée » devant toute adresse en http, même locale. Ici, rien ne passe par le réseau : Patrimoine et Chrome se parlent à l'intérieur de cet ordinateur. Pour avoir le cadenas quand même, Patrimoine crée son propre certificat, limité à localhost, que tu importes une fois dans Chrome.</p>
      <div class="actions"><button class="btn primary" data-action="https-on">${icon("lock", 16)} ${h.expired ? "Créer un nouveau certificat" : "Activer le cadenas"}</button></div>
    </section>`;
  }
  return `<section class="card" id="cadenas">${head('<span class="badge accent">À importer dans Chrome</span>')}
    <ol class="steps">
      <li><button type="button" class="btn small" data-action="https-download">${icon("download", 15)} Télécharger le certificat</button> : le fichier <b>Patrimoine-certificat.crt</b> arrive dans tes Téléchargements.</li>
      <li>Ouvre un nouvel onglet et colle l'adresse <code>${CERT_MANAGER}</code> <button type="button" class="link-btn" data-copy="${CERT_MANAGER}">Copier</button> (Chrome ne l'ouvre pas depuis un lien).</li>
      <li>Clique sur <b>Certificats locaux</b>, puis <b>Installé par vous</b>. En face de <b>Certificats approuvés</b>, clique sur <b>Importer</b> et choisis <b>Patrimoine-certificat.crt</b>. <span class="muted">Si ton écran est plus ancien : onglet <b>Autorités</b>, <b>Importer</b>, puis coche « Faire confiance à ce certificat pour identifier les sites Web ».</span></li>
      <li>Reviens ici : <button type="button" class="btn small primary" data-action="https-check">${icon("check", 15)} Vérifier et passer en https</button> Patrimoine se rouvre alors en https : déverrouille-le comme d'habitude.</li>
    </ol>
    ${about}
    <div class="actions"><button class="btn ghost" data-action="https-off">Annuler (supprimer le certificat)</button></div>
  </section>`;
}
async function saveResponse(res, fallback) {
  const blob = await res.blob();
  const name = (res.headers.get("content-disposition") || "").match(/filename="([^"]+)"/)?.[1] || fallback;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
function pinModal({ title, steps, onDone }) {
  // pavé dans une fenêtre : une étape par code (actuel, nouveau, confirmation…)
  const dlg = openModal({ title, body: '<p class="muted" data-step style="margin:0;text-align:center"></p><div data-pad></div>' });
  const stepText = $("[data-step]", dlg);
  let values = [];
  const show = () => { stepText.textContent = steps[values.length].text; };
  const p = Verrou.pad($("[data-pad]", dlg), {
    onComplete: async (pin) => {
      const step = steps[values.length];
      const problem = step.check ? step.check(pin, values) : null;
      if (problem) { if (step.restart !== undefined) { values = values.slice(0, step.restart); show(); } return { error: problem }; }
      values.push(pin);
      if (values.length < steps.length) { p.clear(); p.message(""); show(); return null; }
      try { await onDone(values, dlg); return null; }
      catch (err) { values = []; show(); return { error: err.message }; }
    },
  });
  show();
  return dlg;
}
function openPinChange() {
  pinModal({
    title: "Modifier le code PIN",
    steps: [
      { text: "Tape ton code actuel." },
      { text: "Choisis le nouveau code (6 chiffres).", check: (pin) => Verrou.pinProblem(pin) },
      { text: "Confirme le nouveau code.", restart: 1, check: (pin, v) => (pin === v[1] ? null : "Les deux codes ne correspondent pas. Recommence.") },
    ],
    onDone: async ([current, next, confirmation], dlg) => {
      const r = await api("/api/verrou/changer", { method: "POST", body: { current, new: next, confirmation } });
      Verrou.setStatus(r.status);
      dlg.close();
      toast("Code PIN modifié");
      renderPage(false);
    },
  });
}
function openRecoveryNew() {
  pinModal({
    title: "Nouveau code de secours",
    steps: [{ text: "Tape ton code PIN. L'ancien code de secours ne fonctionnera plus." }],
    onDone: async ([pin], dlg) => {
      const r = await api("/api/verrou/secours/nouveau", { method: "POST", body: { pin } });
      $(".modal-body", dlg).innerHTML = `${Verrou.recoveryHTML(r.recovery_code)}<div class="actions"><button type="button" class="btn primary" data-done disabled>Terminé</button></div>`;
      const box = $('[data-v="noted"]', dlg), done = $("[data-done]", dlg);
      box.addEventListener("change", () => { done.disabled = !box.checked; });
      done.addEventListener("click", () => dlg.close());
    },
  });
}
// confirmation d'une action sensible (export, restauration, effacement, banque, biométrie, verrou affaibli)
let confirming = null;
function askConfirmation() {
  if (confirming) return confirming;
  confirming = new Promise((resolve) => {
    let done = false;
    const dlg = pinModal({
      title: "Confirme que c'est bien toi",
      steps: [{ text: "Action sensible : retape ton code PIN. Il ne sera plus demandé pendant 1 minute." }],
      onDone: async ([pin], d) => {
        try { await Verrou.call("/api/verrou/confirmer", { method: "POST", body: { pin } }); }
        catch (err) { if (err.status === 401 && err.data.locked) { d.close(); Verrou.expired(); return; } throw err; }
        done = true;
        d.close();
      },
    });
    if ((Verrou.status() || {}).passkeys && location.hostname === "localhost") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn";
      btn.innerHTML = `${icon("lock", 16)} Utiliser la biométrie`;
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try { await Verrou.confirmBio(); done = true; dlg.close(); }
        catch (err) { $(".pad-msg", dlg).textContent = err.message; $(".pad-msg", dlg).classList.add("bad"); }
        finally { btn.disabled = false; }
      });
      $(".modal-body", dlg).append(btn);
    }
    dlg.addEventListener("close", () => { confirming = null; resolve(done); });
  });
  return confirming;
}
async function exportBackup(el, retried = false) {
  el.disabled = true;
  try {
    const res = await fetch("/api/export", { headers: Verrou.authHeader(), cache: "no-store" });
    if (res.status === 401) { Verrou.expired(); return; }
    if (res.status === 403 && !retried) {
      if (await askConfirmation()) { el.disabled = false; return exportBackup(el, true); }
      return;
    }
    if (!res.ok) throw new Error(`Erreur ${res.status}`);
    await saveResponse(res, "patrimoine-sauvegarde.json");
    toast("Sauvegarde téléchargée. Elle contient toutes tes données en clair : range-la en lieu sûr.");
  } finally { el.disabled = false; }
}
function clearApp() {
  // verrouillage : plus rien de personnel à l'écran ni en mémoire de la page
  for (const d of $$("#modal-root dialog")) { try { d.close(); } catch { /* déjà fermée */ } d.remove(); }
  tip.hide();
  $("#toast").className = "toast";
  main().innerHTML = "";
  $("#nav").innerHTML = "";
  $("#sync-card").innerHTML = "";
  chartConfigs.clear();
  resizeObs.disconnect();
  Object.assign(state, { meta: null, bank: null, accounts: null, holdings: null, goals: null, txIndex: new Map() });
}

function updateSums() {
  const a = $$('[data-form="allocation"] input').reduce((s, i) => s + (toNumber(i.value) || 0), 0);
  const as = $("#alloc-sum");
  if (as) as.innerHTML = Math.abs(a - 100) < 0.5 ? `<span class="good">${icon("check", 14)} Total 100 %</span>` : `<span class="bad">${icon("alert", 14)} Total ${esc(NF0.format(a))} %</span>`;
  const b = $$('[data-form="budgets"] input').reduce((s, i) => s + (toNumber(i.value) || 0), 0);
  const bs = $("#budget-sum");
  if (bs) bs.textContent = `Total ${eur(b)} par mois`;
}

// ====================================================================== fenêtres
function openModal({ title, body, foot = "", wide = false, onSubmit }) {
  const dlg = document.createElement("dialog");
  dlg.className = `modal${wide ? " wide" : ""}`;
  dlg.innerHTML = `<form class="modal-inner" novalidate>
    <div class="modal-head"><h2>${esc(title)}</h2><button type="button" class="btn ghost icon-only" data-close aria-label="Fermer">${icon("x")}</button></div>
    <div class="modal-body">${body}</div>${foot ? `<div class="modal-foot">${foot}</div>` : ""}</form>`;
  $("#modal-root").append(dlg);
  dlg.addEventListener("close", () => dlg.remove());
  $("[data-close]", dlg).addEventListener("click", () => dlg.close());
  const form = $("form", dlg);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!onSubmit) return;
    const btn = $('button[type="submit"]', form);
    if (btn) btn.disabled = true;
    try { await onSubmit(form, dlg); } catch (err) { fail(err); } finally { if (btn && dlg.open) btn.disabled = false; }
  });
  dlg.showModal();
  return dlg;
}
function confirmBox(text, { title = "Confirmer", ok = "Confirmer", danger = false, typed = null } = {}) {
  return new Promise((resolve) => {
    let done = false;
    const dlg = openModal({
      title,
      body: `<p style="margin:0;line-height:1.6">${text}</p>${typed ? `<label class="field"><span>Tape ${esc(typed)} pour confirmer</span><input class="input" name="typed" autocomplete="off"></label>` : ""}`,
      foot: `<button type="button" class="btn" data-close-cancel>Annuler</button><button type="submit" class="btn ${danger ? "danger" : "primary"}">${esc(ok)}</button>`,
      onSubmit: async (form, d) => {
        if (typed && form.typed.value.trim() !== typed) { toast(`Tape ${typed} pour confirmer.`, "error"); return; }
        done = true; d.close(); resolve(true);
      },
    });
    $("[data-close-cancel]", dlg).addEventListener("click", () => dlg.close());
    dlg.addEventListener("close", () => { if (!done) resolve(false); });
  });
}

// ---------------------------------------------------------------- import de relevé
function openImport(accountId = null) {
  const st = { b64: null, filename: "", preview: null, mapping: null, accountId: accountId ? Number(accountId) : null };
  const dlg = openModal({ title: "Importer un relevé", wide: true, body: '<div id="imp"></div>', foot: '<div id="imp-foot" style="display:contents"></div>', onSubmit: commit });
  const box = $("#imp", dlg), foot = $("#imp-foot", dlg);
  const importable = state.meta.accounts;

  function step1(error = "") {
    box.innerHTML = `
      ${error ? `<div class="note error">${icon("alert")}<span>${esc(error)}</span></div>` : ""}
      <label class="dropzone" id="drop">${icon("upload", 30)}<strong>Dépose ton relevé ici (CSV, Excel ou OFX)</strong><span class="muted">ou clique pour choisir le fichier</span>
        <input type="file" accept=".csv,.tsv,.txt,.xlsx,.ofx,.qfx,text/csv,text/plain" hidden id="imp-file"></label>
      <div class="note">${icon("info")}<span>Formats lus : CSV, TSV, Excel (.xlsx) et OFX. Le format de la banque est reconnu tout seul ; si une colonne est mal lue, tu pourras la corriger. Les opérations déjà importées sont ignorées.</span></div>
      <div class="bank-help">
        <details><summary>Crédit Agricole</summary><p>Menu <b>Documents</b> → « Télécharger l'historique des opérations » → coche le compte → format <b>CSV, Excel ou OFX</b> (les trois sont lus). Selon la caisse régionale, 6 à 12 mois d'historique ; les intitulés peuvent varier d'une caisse à l'autre.</p></details>
        <details><summary>La Banque Postale</summary><p>Page du compte → <b>« Télécharger le détail »</b> → format <b>CSV, TSV ou OFX</b>. Jusqu'à 6 mois d'historique.</p></details>
        <details><summary>Revolut</summary><p>Dans l'application : ton compte → <b>Relevé</b> → format <b>Excel</b> (le fichier obtenu est un CSV) → choisis la période. Les opérations d'épargne et des autres devises sont écartées, avec un message.</p></details>
        <details><summary>Autre banque</summary><p>Liste des opérations du compte → « Exporter » ou « Télécharger » → CSV ou OFX.</p></details>
      </div>
      <div class="note">${icon("lock")}<span>Le fichier est lu par l'application, sur cet ordinateur. Rien n'est envoyé sur internet.</span></div>`;
    foot.innerHTML = '<button type="button" class="btn" data-close-imp>Annuler</button>';
    $("[data-close-imp]", dlg).addEventListener("click", () => dlg.close());
    const drop = $("#drop", box), input = $("#imp-file", box);
    input.addEventListener("change", () => input.files[0] && readFile(input.files[0]));
    drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); const f = e.dataTransfer.files[0]; if (f) readFile(f); });
  }
  async function readFile(file) {
    if (file.size > 15 * 1024 * 1024) return step1("Fichier trop gros (15 Mo au plus).");
    st.filename = file.name;
    st.b64 = toBase64(await file.arrayBuffer());
    st.mapping = null;
    box.innerHTML = '<div class="loading">Lecture du fichier…</div>';
    await preview();
  }
  async function preview() {
    try {
      st.preview = await api("/api/import/preview", { method: "POST", body: { filename: st.filename, content: st.b64, mapping: st.mapping, account_id: st.accountId } });
      st.mapping = st.preview.mapping;
      step2();
    } catch (err) { step1(err.message); }
  }
  function mappingSelect(role, label) {
    const cols = st.preview.columns.map((c, i) => [i, `${i + 1}. ${c}`]);
    return `<label class="field"><span>${esc(label)}</span><select class="input" data-role="${role}">${selectOptions(cols, st.mapping[role], { empty: "— aucune —" })}</select></label>`;
  }
  function step2() {
    const p = st.preview;
    const usesDebitCredit = p.mapping.amount === null && (p.mapping.debit !== null || p.mapping.credit !== null);
    const suggested = p.suggested_account;
    box.innerHTML = `
      <div class="stats-line">
        <span class="pill accent">${icon("file", 14)} ${esc(st.filename)}</span>
        <span class="pill">${esc(p.format)}</span>
        <span class="pill">${NF0.format(p.count)} opérations</span>
        ${p.date_min ? `<span class="pill">${esc(shortDate(p.date_min))} → ${esc(shortDate(p.date_max))}</span>` : ""}
        ${p.count ? `<span class="pill good">${esc(eur(p.credits, { sign: true }))}</span><span class="pill bad">${esc(eur(p.debits))}</span>` : ""}
        ${p.new !== null ? `<span class="pill ${p.new ? "sec" : ""}">${NF0.format(p.new)} nouvelles · ${NF0.format(p.duplicates)} déjà présentes</span>` : ""}
      </div>
      ${p.warnings.map((w) => `<div class="note warn">${icon("alert")}<span>${esc(w)}</span></div>`).join("")}
      ${(p.notes || []).map((n) => `<div class="note">${icon("info")}<span>${esc(n)}</span></div>`).join("")}
      <details ${p.warnings.length ? "open" : ""}><summary class="muted" style="cursor:pointer">Colonnes reconnues (${esc(p.encoding)}, séparateur ${esc(p.delimiter)}${p.skipped ? `, ${p.skipped} ligne${p.skipped > 1 ? "s" : ""} ignorée${p.skipped > 1 ? "s" : ""}` : ""})</summary>
        <div class="mapping" style="margin-top:12px">
          ${mappingSelect("date", "Date")}${mappingSelect("label", "Libellé")}${mappingSelect("label_extra", "Détail du libellé")}
          ${usesDebitCredit ? mappingSelect("debit", "Débit") + mappingSelect("credit", "Crédit") : mappingSelect("amount", "Montant")}
          ${mappingSelect("balance", "Solde (facultatif)")}
        </div>
        <div style="margin-top:10px" class="actions"><button type="button" class="btn small" data-remap>${icon("check", 15)} Relire avec ces colonnes</button>
          <button type="button" class="btn small ghost" data-toggle-dc>${usesDebitCredit ? "Utiliser une colonne Montant" : "Utiliser des colonnes Débit / Crédit"}</button></div>
      </details>
      ${p.sample.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Date</th><th>Libellé</th><th>Catégorie proposée</th><th class="r">Montant</th></tr></thead><tbody>
        ${p.sample.slice(0, 8).map((r) => `<tr><td class="num" style="white-space:nowrap">${esc(shortDate(r.date))}</td><td><div class="tx-label">${esc(r.label)}</div>${r.extra ? `<div class="tx-raw">${esc(r.extra)}</div>` : ""}</td><td>${icon(catIcon(r.category), 14)} ${esc(r.category_label)}</td><td class="r"><b>${amountCell(r.amount)}</b></td></tr>`).join("")}
      </tbody></table></div><div class="hint">Les ${Math.min(8, p.sample.length)} opérations les plus récentes. Tu pourras corriger les catégories ensuite ; une correction peut devenir une règle.</div>` : ""}
      <div class="form-grid">
        <label class="field"><span>Compte</span><select class="input" name="account" id="imp-account">
          <option value="">＋ Nouveau compte</option>
          ${importable.map((a) => `<option value="${a.id}" ${a.id === st.accountId ? "selected" : ""}>${esc(a.name)}${a.institution ? ` (${esc(a.institution)})` : ""}</option>`).join("")}</select></label>
        <label class="field" data-new><span>Nom du nouveau compte</span><input class="input" name="new_name" value="${esc(suggested.name)}"></label>
        <label class="field" data-new><span>Banque</span><input class="input" name="new_institution" value="${esc(suggested.institution)}"></label>
        <label class="field" data-new><span>Type</span><select class="input" name="new_type">${selectOptions(Object.entries(state.meta.account_types), "courant")}</select></label>
        <label class="field"><span>Solde actuel du compte</span><input class="input" name="balance" type="number" step="0.01" placeholder="${p.balance !== null ? "" : "à renseigner"}" value="${p.balance ?? ""}"><small>${p.balance !== null ? `Lu dans le fichier (${esc(p.balance_source)})` : "Absent du fichier : indique-le pour un patrimoine juste"}</small></label>
      </div>`;
    foot.innerHTML = `<button type="button" class="btn left" data-restart>${icon("chevron-left", 16)} Autre fichier</button><button type="button" class="btn" data-close-imp>Annuler</button>
      <button type="submit" class="btn primary" ${p.count && !p.warnings.length ? "" : "disabled"}>${icon("check")} Importer ${p.new !== null ? NF0.format(p.new) : NF0.format(p.count)} opération${(p.new ?? p.count) > 1 ? "s" : ""}</button>`;
    $("[data-close-imp]", dlg).addEventListener("click", () => dlg.close());
    $("[data-restart]", dlg).addEventListener("click", () => step1());
    $("[data-remap]", box).addEventListener("click", () => { $$("[data-role]", box).forEach((s) => (st.mapping[s.dataset.role] = s.value === "" ? null : Number(s.value))); preview(); });
    $("[data-toggle-dc]", box).addEventListener("click", () => {
      if (usesDebitCredit) { st.mapping.amount = st.mapping.debit ?? st.mapping.credit; st.mapping.debit = st.mapping.credit = null; }
      else { st.mapping.debit = st.mapping.amount; st.mapping.credit = null; st.mapping.amount = null; }
      step2();
    });
    const accSel = $("#imp-account", box);
    const toggleNew = () => $$("[data-new]", box).forEach((el) => (el.style.display = accSel.value ? "none" : ""));
    toggleNew();
    accSel.addEventListener("change", () => { st.accountId = accSel.value ? Number(accSel.value) : null; toggleNew(); preview(); });
  }
  async function commit(form) {
    const body = { filename: st.filename, content: st.b64, mapping: st.mapping };
    if (st.accountId) body.account_id = st.accountId;
    else body.new_account = { name: form.new_name.value.trim() || "Compte", institution: form.new_institution.value.trim(), type: form.new_type.value };
    const bal = toNumber(form.balance.value);
    if (bal !== null && bal !== st.preview.balance) body.balance = bal;
    else if (bal !== null && st.preview.balance === null) body.balance = bal;
    const r = await api("/api/import/commit", { method: "POST", body });
    dlg.close();
    toast(`${NF0.format(r.added)} opération${r.added > 1 ? "s" : ""} importée${r.added > 1 ? "s" : ""}${r.duplicates ? ` · ${NF0.format(r.duplicates)} déjà présente${r.duplicates > 1 ? "s" : ""}` : ""}`);
    state.month = null;
    await refresh();
  }
  step1();
}

// ---------------------------------------------------------------- opération
function openTxEdit(id) {
  const t = state.txIndex.get(Number(id));
  if (!t) return;
  openModal({
    title: "Opération",
    body: `
      <div class="list-row" style="border:0;padding:0"><div class="avatar">${icon(catIcon(t.category))}</div><div class="grow"><div class="title">${esc(t.pretty)}</div><div class="meta">${esc(shortDate(t.date))} · ${esc(t.account_name)}</div></div><div class="amount" style="font-size:18px">${amountCell(t.amount)}</div></div>
      <div class="note">${icon("file")}<span>Libellé de la banque : <b>${esc(t.label)}</b>${t.extra ? `<br>${esc(t.extra)}` : ""}</span></div>
      <label class="field"><span>Catégorie</span><select class="input" name="category">${categoryOptions(t.category)}</select></label>
      <label class="checkbox"><input type="checkbox" name="make_rule" ${t.pattern ? "" : "disabled"}> <span>Classer aussi toutes les opérations (passées et futures) dont le libellé contient&nbsp;:</span></label>
      <input class="input" name="pattern" value="${esc(t.pattern)}" aria-label="Mots du libellé pour la règle">
      <label class="field"><span>Note</span><input class="input" name="note" value="${esc(t.note)}" maxlength="500" placeholder="Facultatif"></label>`,
    foot: `<button type="button" class="btn danger left" data-del>${icon("trash", 16)} Supprimer</button><button type="button" class="btn" data-cancel>Annuler</button><button type="submit" class="btn primary">Enregistrer</button>`,
    onSubmit: async (form, dlg) => {
      await api(`/api/transactions/${t.id}`, { method: "PATCH", body: { category: form.category.value, note: form.note.value } });
      let msg = "Opération mise à jour";
      if (form.make_rule.checked && form.pattern.value.trim()) {
        const r = await api("/api/rules", { method: "POST", body: { pattern: form.pattern.value.trim(), category: form.category.value, apply: true } });
        msg = `Règle créée · ${NF0.format(r.updated)} opération${r.updated > 1 ? "s" : ""} reclassée${r.updated > 1 ? "s" : ""}`;
      }
      dlg.close(); toast(msg); await refresh();
    },
  });
  const dlg = $("#modal-root dialog:last-child");
  $("[data-cancel]", dlg).addEventListener("click", () => dlg.close());
  $("[data-del]", dlg).addEventListener("click", async () => {
    dlg.close();
    if (await confirmBox(`Supprimer l'opération « ${esc(t.pretty)} » (${esc(eur(t.amount, { cents: true }))}) ? Elle reviendra si tu réimportes le même relevé.`, { ok: "Supprimer", danger: true })) {
      await api(`/api/transactions/${t.id}`, { method: "DELETE" }).catch(fail); toast("Opération supprimée"); refresh();
    }
  });
}
function openNewTx() {
  if (!state.meta.accounts.length) return toast("Crée d'abord un compte.", "error");
  openModal({
    title: "Nouvelle opération",
    body: `<div class="form-grid">
      <label class="field"><span>Compte</span><select class="input" name="account">${selectOptions(state.meta.accounts.map((a) => [a.id, a.name]), state.meta.accounts[0].id)}</select></label>
      <label class="field"><span>Date</span><input class="input" type="date" name="date" value="${isoToday()}" required></label>
      <label class="field"><span>Sens</span><select class="input" name="sign"><option value="-1">Dépense</option><option value="1">Revenu</option></select></label>
      <label class="field"><span>Montant (€)</span><input class="input" type="number" name="amount" min="0" step="0.01" required></label></div>
      <label class="field"><span>Libellé</span><input class="input" name="label" required placeholder="Ex. Marché du dimanche"></label>
      <label class="field"><span>Catégorie</span><select class="input" name="category"><option value="">Automatique</option>${categoryOptions("")}</select></label>`,
    foot: '<button type="submit" class="btn primary">Ajouter</button>',
    onSubmit: async (form, dlg) => {
      const amount = toNumber(form.amount.value);
      if (!amount || !form.label.value.trim()) throw new Error("Indique un montant et un libellé.");
      await api("/api/transactions", { method: "POST", body: { account_id: Number(form.account.value), date: form.date.value, label: form.label.value, amount: amount * Number(form.sign.value), category: form.category.value || null } });
      dlg.close(); toast("Opération ajoutée"); refresh();
    },
  });
}

// ---------------------------------------------------------------- compte
function openAccount(id = null, defaults = {}) {
  const a = id ? state.accounts?.get(Number(id)) : null;
  const type = a?.type || defaults.type || "courant";
  const balanceLabel = (t) => (t === "credit" ? "Capital restant dû (€)" : ["investissement", "assurance-vie", "crypto", "immobilier"].includes(t) ? "Valeur actuelle (€)" : "Solde actuel (€)");
  const dlg = openModal({
    title: a ? `Modifier « ${a.name} »` : "Nouveau compte",
    body: `<div class="form-grid">
      <label class="field"><span>Nom</span><input class="input" name="name" value="${esc(a?.name || "")}" placeholder="Ex. Livret A" required></label>
      <label class="field"><span>Établissement</span><input class="input" name="institution" value="${esc(a?.institution || "")}" placeholder="Ex. BoursoBank"></label>
      <label class="field"><span>Type</span><select class="input" name="type">${selectOptions(Object.entries(state.meta.account_types), type)}</select></label>
      <label class="field"><span id="bal-label">${balanceLabel(type)}</span><input class="input" name="balance" type="number" step="0.01" value="${a && a.balance_known && !a.holding_count ? Math.abs(a.value) : ""}" ${a?.holding_count ? "disabled" : ""}></label></div>
      ${a?.holding_count ? '<div class="note">' + icon("info") + "<span>La valeur de ce compte est la somme de ses lignes de placement : modifie les lignes (page Investissements).</span></div>" : ""}
      ${a?.uses_transactions ? '<div class="note">' + icon("info") + "<span>Ce compte suit ses opérations importées : le solde indiqué devient le point de départ d'aujourd'hui, les opérations font évoluer l'historique.</span></div>" : ""}`,
    foot: `<button type="submit" class="btn primary">${a ? "Enregistrer" : "Créer le compte"}</button>`,
    onSubmit: async (form, d) => {
      const body = { name: form.name.value.trim(), institution: form.institution.value.trim(), type: form.type.value };
      const bal = toNumber(form.balance.value);
      if (bal !== null && !form.balance.disabled) body.balance = bal;
      if (!body.name) throw new Error("Donne un nom au compte.");
      if (a) await api(`/api/accounts/${a.id}`, { method: "PATCH", body });
      else await api("/api/accounts", { method: "POST", body });
      d.close(); toast(a ? "Compte mis à jour" : "Compte créé"); refresh();
    },
  });
  $('[name="type"]', dlg).addEventListener("change", (e) => ($("#bal-label", dlg).textContent = balanceLabel(e.target.value)));
}

// ---------------------------------------------------------------- ligne de placement
function openHolding(id = null, accountId = null) {
  const h = id ? state.holdings?.get(Number(id)) : null;
  const accounts = state.meta.accounts.filter((a) => !["courant", "credit"].includes(a.type));
  if (!accounts.length) {
    toast("Crée d'abord un compte d'investissement (PEA, assurance-vie, crypto…).");
    return openAccount(null, { type: "investissement" });
  }
  const acc = h?.account_id || Number(accountId) || accounts[0].id;
  const dlg = openModal({
    title: h ? `Modifier « ${h.name} »` : "Nouvelle ligne de placement",
    body: `<div class="form-grid">
      <label class="field"><span>Compte</span><select class="input" name="account_id">${selectOptions(accounts.map((a) => [a.id, a.name]), acc)}</select></label>
      <label class="field"><span>Nom</span><input class="input" name="name" value="${esc(h?.name || "")}" placeholder="Ex. ETF MSCI World" required></label>
      <label class="field"><span>Code (ISIN, ticker)</span><input class="input" name="code" value="${esc(h?.code || "")}" placeholder="Facultatif"></label>
      <label class="field"><span>Classe d'actif</span><select class="input" name="asset_class">${selectOptions(Object.entries(state.meta.asset_classes), h?.asset_class || "")}</select></label></div>
      <div class="eyebrow">Ligne par ligne</div>
      <div class="form-grid">
        <label class="field"><span>Quantité</span><input class="input" name="quantity" type="number" step="any" min="0" value="${h?.quantity ?? ""}"></label>
        <label class="field"><span>Cours actuel (€)</span><input class="input" name="unit_price" type="number" step="any" min="0" value="${h?.unit_price ?? ""}"></label>
        <label class="field"><span>Prix de revient unitaire (€)</span><input class="input" name="pru" type="number" step="any" min="0" value="${h?.pru ?? ""}"></label></div>
      <div class="eyebrow">Ou en valeur globale (fonds euros, SCPI…)</div>
      <div class="form-grid">
        <label class="field"><span>Valeur totale (€)</span><input class="input" name="value" type="number" step="0.01" min="0" value="${h && h.quantity === null ? h.value : ""}"></label>
        <label class="field"><span>Montant investi (€)</span><input class="input" name="invested" type="number" step="0.01" min="0" value="${h && h.quantity === null && h.invested !== null ? h.invested : ""}"></label>
        <label class="field"><span>Frais annuels (%)</span><input class="input" name="fees_pct" type="number" step="0.01" min="0" max="10" value="${h?.fees_pct ?? ""}" placeholder="0,5"><small>Frais de gestion de l'ETF ou du contrat</small></label></div>
      <div class="note" id="h-preview">${icon("info")}<span></span></div>`,
    foot: `<button type="submit" class="btn primary">${h ? "Enregistrer" : "Ajouter"}</button>`,
    onSubmit: async (form, d) => {
      const f = (n) => toNumber(form[n].value);
      const body = { account_id: Number(form.account_id.value), name: form.name.value.trim(), code: form.code.value.trim(), asset_class: form.asset_class.value || null,
        quantity: f("quantity"), unit_price: f("unit_price"), pru: f("pru"), value: f("value"), invested: f("invested"), fees_pct: f("fees_pct") || 0 };
      if (!body.name) throw new Error("Donne un nom à la ligne.");
      if ((body.quantity === null || body.unit_price === null) && body.value === null) throw new Error("Indique une quantité et un cours, ou une valeur totale.");
      if (h) await api(`/api/holdings/${h.id}`, { method: "PATCH", body });
      else await api("/api/holdings", { method: "POST", body });
      d.close(); toast(h ? "Ligne mise à jour" : "Ligne ajoutée"); refresh();
    },
  });
  const upd = () => {
    const q = toNumber($('[name="quantity"]', dlg).value), p = toNumber($('[name="unit_price"]', dlg).value), pru = toNumber($('[name="pru"]', dlg).value), v = toNumber($('[name="value"]', dlg).value);
    const value = q !== null && p !== null ? q * p : v;
    const inv = q !== null && pru !== null ? q * pru : toNumber($('[name="invested"]', dlg).value);
    $("#h-preview span", dlg).textContent = value === null ? "La valeur se calcule avec la quantité et le cours." : `Valeur : ${eur(value)}${inv ? ` · +/\u2212 value : ${eur(value - inv, { sign: true })}` : ""}`;
  };
  $$("input", dlg).forEach((i) => i.addEventListener("input", upd));
  upd();
}

// ---------------------------------------------------------------- objectif
function openGoal(id = null) {
  const g = id ? state.goals?.get(Number(id)) : null;
  const accounts = state.meta.accounts;
  const dlg = openModal({
    title: g ? `Modifier « ${g.name} »` : "Nouvel objectif",
    body: `<div class="form-grid">
      <label class="field"><span>Nom</span><input class="input" name="name" value="${esc(g?.name || "")}" placeholder="Ex. Apport immobilier" required></label>
      <label class="field"><span>Montant visé (€)</span><input class="input" name="target" type="number" min="1" step="100" value="${g?.target ?? ""}" required></label>
      <label class="field"><span>Date visée</span><input class="input" name="deadline" type="month" value="${esc(g?.deadline || "")}"></label>
      <label class="field"><span>Versement mensuel (€)</span><input class="input" name="monthly" type="number" min="0" step="10" value="${g?.monthly ?? ""}"></label></div>
      <div class="form-grid">
        <label class="field"><span>Suivi</span><select class="input" name="account_id"><option value="">Montant saisi à la main</option>${accounts.map((a) => `<option value="${a.id}" ${g?.account_id === a.id ? "selected" : ""}>Solde du compte « ${esc(a.name)} »</option>`).join("")}</select></label>
        <label class="field" id="saved-field"><span>Déjà épargné (€)</span><input class="input" name="saved" type="number" min="0" step="10" value="${g ? g.saved_manual : ""}"></label></div>`,
    foot: `<button type="submit" class="btn primary">${g ? "Enregistrer" : "Créer l'objectif"}</button>`,
    onSubmit: async (form, d) => {
      const body = { name: form.name.value.trim(), target: toNumber(form.target.value), deadline: form.deadline.value || null, monthly: toNumber(form.monthly.value) || 0,
        account_id: form.account_id.value ? Number(form.account_id.value) : null, saved: toNumber(form.saved.value) || 0 };
      if (g) await api(`/api/goals/${g.id}`, { method: "PATCH", body });
      else await api("/api/goals", { method: "POST", body });
      d.close(); toast(g ? "Objectif mis à jour" : "Objectif créé"); refresh();
    },
  });
  const sel = $('[name="account_id"]', dlg);
  const toggle = () => ($("#saved-field", dlg).style.display = sel.value ? "none" : "");
  sel.addEventListener("change", toggle);
  toggle();
}

// ====================================================================== actions
const ACTIONS = {
  goto: (el) => { if (el.dataset.anchor) state.scrollTo = el.dataset.anchor; location.hash = el.dataset.href; },
  month: (el) => { if (el.dataset.month) { state.month = el.dataset.month; renderPage(false); } },
  import: (el) => openImport(el.dataset.account || null),
  "new-account": (el) => openAccount(null, { type: el.dataset.type }),
  "edit-account": (el) => openAccount(el.dataset.id),
  "delete-account": async (el) => {
    const a = state.accounts.get(Number(el.dataset.id));
    if (await confirmBox(`Supprimer le compte « ${esc(a.name)} » et ses ${NF0.format(a.tx_count)} opérations ? C'est définitif (sauf sauvegarde).`, { ok: "Supprimer", danger: true })) {
      await api(`/api/accounts/${a.id}`, { method: "DELETE" }); toast("Compte supprimé"); refresh();
    }
  },
  "edit-tx": (el) => openTxEdit(el.dataset.id),
  "new-tx": () => openNewTx(),
  "tx-more": () => { state.tx.limit += 100; loadTxTable(); },
  "filter-cat": (el) => {
    state.tx.category = state.tx.category === el.dataset.cat ? "" : el.dataset.cat;
    const sel = $('[data-key="category"]'); if (sel) sel.value = state.tx.category;
    loadTxTable(); $("#operations")?.scrollIntoView({ behavior: "smooth", block: "start" });
  },
  "new-holding": (el) => openHolding(null, el.dataset.account),
  "edit-holding": (el) => openHolding(el.dataset.id),
  "delete-holding": async (el) => {
    const h = state.holdings.get(Number(el.dataset.id));
    if (await confirmBox(`Supprimer la ligne « ${esc(h.name)} » (${esc(eur(h.value))}) ?`, { ok: "Supprimer", danger: true })) {
      await api(`/api/holdings/${h.id}`, { method: "DELETE" }); toast("Ligne supprimée"); refresh();
    }
  },
  connect: async () => {
    state.bank = await api("/api/banques");
    if (state.bank.configured) openBankAdd(); else openBankSetup();
  },
  "demo-clear": async () => {
    if (!(await confirmBox("Effacer les données de démonstration (comptes, opérations, placements, objectifs, budgets) ? Ton prénom et la configuration de la connexion bancaire sont gardés.", { title: "Effacer la démo", ok: "Effacer la démo", danger: true }))) return;
    await api("/api/demo/effacer", { method: "POST" });
    toast("Données de démonstration effacées"); state.month = null; await refresh();
  },
  "bank-setup": async () => { state.bank = state.bank || await api("/api/banques"); openBankSetup(); },
  "bank-add": () => openBankAdd(),
  "bank-reconnect": (el) => openBankAdd(state.bank.links.find((l) => l.id === Number(el.dataset.id))),
  "bank-map": (el) => openBankMap(Number(el.dataset.id)),
  "bank-sync": async (el) => {
    el.disabled = true;
    try {
      const r = await api("/api/banques/synchroniser", { method: "POST", body: {} });
      if (r.errors?.length) toast(`${r.errors[0].bank} : ${r.errors[0].error}`, "error");
      else toast(`Synchronisation terminée : ${NF0.format(r.added)} nouvelle${r.added > 1 ? "s" : ""} opération${r.added > 1 ? "s" : ""}`);
    } finally { el.disabled = false; }
    await refresh();
  },
  "bank-remove": async (el) => {
    const l = state.bank.links.find((x) => x.id === Number(el.dataset.id));
    if (await confirmBox(`Retirer la connexion à ${esc(l.bank)} ? Les comptes et opérations déjà importés restent.`, { ok: "Retirer", danger: true })) {
      await api(`/api/banques/liens/${l.id}`, { method: "DELETE" }); toast("Connexion retirée"); refresh();
    }
  },
  lock: () => Verrou.lock("manuel"),
  export: (el) => exportBackup(el),
  "pin-change": () => openPinChange(),
  "recovery-new": () => openRecoveryNew(),
  "https-on": async (el) => {
    el.disabled = true;
    try {
      await api("/api/https", { method: "POST", body: {} });
      toast("Certificat créé : suis les étapes pour l'importer dans Chrome");
      await renderPage(false);
      document.getElementById("cadenas")?.scrollIntoView({ block: "center" });
    } finally { el.disabled = false; }
  },
  "https-download": async (el) => {
    el.disabled = true;
    try {
      const res = await fetch("/api/https/certificat", { headers: Verrou.authHeader(), cache: "no-store" });
      if (res.status === 401) { Verrou.expired(); return; }
      if (!res.ok) { let d = null; try { d = await res.json(); } catch { /* vide */ } throw new Error(d?.detail || `Erreur ${res.status}`); }
      await saveResponse(res, "Patrimoine-certificat.crt");
      toast("Certificat téléchargé : importe-le maintenant (étape 2)");
    } finally { el.disabled = false; }
  },
  "https-check": async (el) => {
    el.disabled = true;
    try {
      if (await Verrou.httpsReady()) { location.replace(Verrou.httpsHere("?cadenas=1")); return; }
      toast("Chrome ne reconnaît pas encore le certificat : vérifie l'import (étape 3), puis réessaie.", "error");
    } finally { el.disabled = false; }
  },
  "https-off": async () => {
    const secure = location.protocol === "https:";
    if (!(await confirmBox(`Désactiver le cadenas ? Patrimoine revient à l'adresse http://${esc(location.host)}${secure ? " et te redemandera ton code" : ""}. Tu pourras aussi retirer « Patrimoine – localhost » des certificats de Chrome (il ne sert alors plus à rien).`, { ok: "Désactiver" }))) return;
    await api("/api/https", { method: "DELETE" });
    if (secure) { location.replace(`http://${location.host}/#/reglages`); return; }
    toast("Certificat supprimé");
    renderPage(false);
  },
  "bio-add": async (el) => {
    el.disabled = true;
    try {
      await Verrou.enroll();
      if (state.page === "reglages") Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body: { preferred: "biometrie" } }));
      toast("Biométrie activée : elle te sera proposée au déverrouillage");
      renderPage(false);
    } finally { el.disabled = false; }
  },
  "bio-remove": async (el) => {
    if (await confirmBox("Retirer cet appareil ? Il ne pourra plus déverrouiller Patrimoine (le code PIN, lui, reste valable).", { ok: "Retirer", danger: true })) {
      const r = await api(`/api/verrou/biometrie/${Number(el.dataset.id)}`, { method: "DELETE" });
      Verrou.setStatus(r.status);
      toast("Appareil retiré");
      renderPage(false);
    }
  },
  "new-goal": () => openGoal(),
  "edit-goal": (el) => openGoal(el.dataset.id),
  "delete-goal": async (el) => {
    const g = state.goals.get(Number(el.dataset.id));
    if (await confirmBox(`Supprimer l'objectif « ${esc(g.name)} » ?`, { ok: "Supprimer", danger: true })) {
      await api(`/api/goals/${g.id}`, { method: "DELETE" }); toast("Objectif supprimé"); refresh();
    }
  },
  "delete-rule": async (el) => { const r = await api(`/api/rules/${el.dataset.id}`, { method: "DELETE" }); toast(`Règle supprimée · ${NF0.format(r.updated)} opération(s) reclassée(s)`); refresh(); },
  demo: async () => {
    const has = state.meta.origin?.real || state.meta.counts.transactions > 0 || state.meta.counts.accounts > 0;
    if (has && !(await confirmBox("Les données de démo <b>remplacent toutes tes données</b> (comptes, opérations, placements, objectifs). Exporte une sauvegarde avant si besoin.", { title: "Charger la démo", ok: "Remplacer par la démo", danger: true, typed: "DEMO" }))) return;
    const r = await api("/api/demo", { method: "POST", body: { confirm: has ? "DEMO" : "" } });
    toast(`Démo chargée : ${NF0.format(r.transactions)} opérations sur ${r.accounts} comptes`);
    state.month = null; location.hash = "#/apercu"; await refresh();
  },
  wipe: async () => {
    if (!(await confirmBox("Effacer <b>toutes</b> les données : comptes, opérations, placements, objectifs, règles et budgets ? C'est définitif. Le prénom et la configuration de la connexion bancaire sont gardés.", { title: "Tout effacer", ok: "Tout effacer", danger: true, typed: "EFFACER" }))) return;
    await api("/api/wipe", { method: "POST", body: { confirm: "EFFACER" } });
    toast("Toutes les données ont été effacées"); state.month = null; location.hash = "#/apercu"; await refresh();
  },
};
const lockSetting = async (body, text) => { Verrou.setStatus(await api("/api/verrou/reglages", { method: "PUT", body })); toast(text); };
const CHANGES = {
  month: (el) => { state.month = el.value; renderPage(false); },
  "lock-idle": (el) => lockSetting({ idle_minutes: Number(el.value) }, "Délai de verrouillage enregistré"),
  "lock-bg": (el) => lockSetting({ background_seconds: Number(el.value) }, "Réglage enregistré"),
  "lock-pref": (el) => lockSetting({ preferred: el.value }, el.value === "biometrie" ? "La biométrie sera proposée en premier" : "Le code PIN sera proposé en premier"),
  "tx-filter": (el) => { state.tx[el.dataset.key] = el.value; state.tx.limit = 25; loadTxTable(); },
  "tx-all": (el) => { state.tx.allMonths = el.checked; state.tx.limit = 25; loadTxTable(); },
  restore: async (el) => {
    const file = el.files[0];
    if (!file) return;
    let data;
    try { data = JSON.parse(await file.text()); } catch { return toast("Ce fichier n'est pas une sauvegarde lisible.", "error"); }
    if (!(await confirmBox("Restaurer cette sauvegarde <b>remplace toutes les données actuelles</b>.", { title: "Restaurer", ok: "Restaurer", danger: true }))) return;
    await api("/api/restore", { method: "POST", body: data }); toast("Sauvegarde restaurée"); state.month = null; refresh();
  },
};
const txSearch = debounce(() => { state.tx.limit = 25; loadTxTable(); }, 250);
const INPUTS = {
  "tx-q": (el) => { state.tx.q = el.value; txSearch(); },
  "alloc-sum": updateSums,
  "budget-sum": updateSums,
};
document.addEventListener("click", (e) => {
  const copy = e.target.closest("[data-copy]");
  if (copy) { navigator.clipboard?.writeText(copy.dataset.copy).then(() => toast("Adresse copiée")).catch(() => {}); return; }
  const el = e.target.closest("[data-action]");
  if (!el || el.disabled) return;
  const fn = ACTIONS[el.dataset.action];
  if (!fn) return;
  e.preventDefault();
  Promise.resolve(fn(el, e)).catch(fail);
});
document.addEventListener("change", (e) => { const el = e.target.closest("[data-change]"); if (el && CHANGES[el.dataset.change]) Promise.resolve(CHANGES[el.dataset.change](el, e)).catch(fail); });
document.addEventListener("input", (e) => {
  if (e.target.matches("[data-fi]")) return updateFi();
  const el = e.target.closest("[data-input]");
  if (el && INPUTS[el.dataset.input]) INPUTS[el.dataset.input](el, e);
});
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("[data-form]");
  if (!form) return;
  e.preventDefault();
  const fd = new FormData(form);
  try {
    if (form.dataset.form === "profile") {
      const body = { prenom: String(fd.get("prenom") || "").trim() };
      for (const k of ["objectif_epargne", "fonds_urgence_mois", "rendement_annuel", "taux_retrait"]) body[k] = toNumber(fd.get(k)) ?? 0;
      await api("/api/settings", { method: "PUT", body }); toast("Réglages enregistrés");
    } else if (form.dataset.form === "allocation") {
      const alloc = {};
      for (const k of Object.keys(state.meta.asset_classes)) alloc[k] = toNumber(fd.get(k)) || 0;
      const sum = Object.values(alloc).reduce((a, b) => a + b, 0);
      if (Math.abs(sum - 100) >= 0.5) throw new Error(`Le total fait ${NF0.format(sum)} % : il doit faire 100 %.`);
      await api("/api/settings", { method: "PUT", body: { allocation_cible: alloc } }); toast("Allocation cible enregistrée");
    } else if (form.dataset.form === "budgets") {
      const body = {};
      for (const c of state.meta.categories.filter((x) => x.kind === "depense")) body[c.id] = toNumber(fd.get(c.id));
      await api("/api/budgets", { method: "PUT", body }); toast("Budgets enregistrés");
    } else if (form.dataset.form === "rule") {
      const r = await api("/api/rules", { method: "POST", body: { pattern: fd.get("pattern"), category: fd.get("category"), apply: true } });
      toast(`Règle ajoutée · ${NF0.format(r.updated)} opération(s) reclassée(s)`);
    }
    await refresh();
  } catch (err) { fail(err); }
});
window.addEventListener("hashchange", route);

// ====================================================================== démarrage
(async function boot() {
  await Verrou.start({
    onUnlock: async (info = {}) => {
      try { await loadMeta(); } catch (err) {
        if (!err.silent) main().innerHTML = `<div class="card"><div class="note error">${icon("alert")}<span>Impossible de joindre l'application : ${esc(err.message)}</span></div></div>`;
        return;
      }
      await route();
      if (info.failedAttempts) {
        toast(`Attention : ${info.failedAttempts} essai${info.failedAttempts > 1 ? "s" : ""} raté${info.failedAttempts > 1 ? "s" : ""} depuis ta dernière ouverture. Détail dans Réglages → Verrouillage.`, "error");
      }
      if (info.removedDevices) {
        const n = info.removedDevices, s = n > 1 ? "s" : "";
        toast(`Par sécurité, ${n} appareil${s} biométrique${s} inscrit${s} avant cette mise à jour (ou ajouté${s} par un autre programme) ${n > 1 ? "ont" : "a"} été retiré${s}. Ajoute ton appareil de nouveau dans Réglages → Verrouillage.`, "error");
      }
    },
    onResume: async (data) => {
      if (data && data.type === "banque-coller" && /^https:\/\//.test(String(data.url || ""))) {
        state.bank = await api("/api/banques");
        const link = state.bank.links.find((l) => l.id === data.linkId) || null;
        openBankAdd(link, { bank: String(data.bank || "ta banque"), url: String(data.url) });
      }
    },
    onLock: clearApp,
  });
})();
