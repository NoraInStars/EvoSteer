// EvoSteer Crew dashboard UI entry (app.json: ui.entry = dashboard/dist/index.mjs).
// Dependency-free ES module, so no build step is needed: this file is the shipped artifact.
// Page route "/apps/evosteer" matches app.json ui.pages[0]. Requirement 8.4.
//
// Data comes only from GET /evosteer/dashboard?experiment=<name>, which returns:
//   { experiment, generations: [{generation, best_fitness, budget_used}],
//     budget: {used, cap, fraction}, warnings: [string] }
// Any missing value is the string "-" and is never plotted or treated as 0.

export const ROUTE = "/apps/evosteer";
export const DATA_PATH = "/evosteer/dashboard";
const MISSING = "-";
const SVG_NS = "http://www.w3.org/2000/svg";

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) node.append(c);
  return node;
}

function svg(tag, attrs = {}, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (text !== undefined) node.textContent = text;
  return node;
}

/** Line chart of best fitness per generation. Generations with "-" leave a gap. */
export function renderFitnessChart(generations) {
  const W = 560, H = 240, L = 48, R = 16, T = 16, B = 32;
  const chart = svg("svg", {
    viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img",
    "aria-label": "Best fitness per generation",
  });
  const points = (generations || []).filter((g) => isNum(g.generation));
  const known = points.filter((g) => isNum(g.best_fitness));
  if (!known.length) {
    chart.append(svg("text", { x: W / 2, y: H / 2, "text-anchor": "middle", fill: "currentColor" }, "No fitness data yet"));
    return chart;
  }
  const gens = points.map((g) => g.generation);
  const gMin = Math.min(...gens), gMax = Math.max(...gens);
  let fMin = Math.min(...known.map((g) => g.best_fitness));
  let fMax = Math.max(...known.map((g) => g.best_fitness));
  if (fMin === fMax) { fMin -= 0.5; fMax += 0.5; }
  const x = (g) => L + (gMax === gMin ? (W - L - R) / 2 : ((g - gMin) / (gMax - gMin)) * (W - L - R));
  const y = (f) => T + (1 - (f - fMin) / (fMax - fMin)) * (H - T - B);

  chart.append(svg("line", { x1: L, y1: T, x2: L, y2: H - B, stroke: "currentColor", opacity: 0.4 }));
  chart.append(svg("line", { x1: L, y1: H - B, x2: W - R, y2: H - B, stroke: "currentColor", opacity: 0.4 }));
  chart.append(svg("text", { x: L - 6, y: T + 4, "text-anchor": "end", "font-size": 11, fill: "currentColor" }, +fMax.toFixed(3)));
  chart.append(svg("text", { x: L - 6, y: H - B, "text-anchor": "end", "font-size": 11, fill: "currentColor" }, +fMin.toFixed(3)));
  chart.append(svg("text", { x: L, y: H - 12, "text-anchor": "middle", "font-size": 11, fill: "currentColor" }, gMin));
  if (gMax !== gMin) chart.append(svg("text", { x: W - R, y: H - 12, "text-anchor": "middle", "font-size": 11, fill: "currentColor" }, gMax));
  chart.append(svg("text", { x: (L + W - R) / 2, y: H - 2, "text-anchor": "middle", "font-size": 11, fill: "currentColor" }, "generation"));

  // Break the polyline at missing values rather than drawing them as 0.
  let segment = [];
  const flush = () => {
    if (segment.length > 1) chart.append(svg("polyline", { points: segment.join(" "), fill: "none", stroke: "#4f7cff", "stroke-width": 2 }));
    segment = [];
  };
  for (const g of points) {
    if (!isNum(g.best_fitness)) { flush(); continue; }
    segment.push(`${x(g.generation)},${y(g.best_fitness)}`);
  }
  flush();
  for (const g of known) {
    const dot = svg("circle", { cx: x(g.generation), cy: y(g.best_fitness), r: 3.5, fill: "#4f7cff" });
    dot.append(svg("title", {}, `generation ${g.generation}: ${g.best_fitness}`));
    chart.append(dot);
  }
  return chart;
}

/** Horizontal bar showing budget used against the cap. */
export function renderBudgetBar(budget) {
  const b = budget || {};
  const known = isNum(b.fraction);
  const pct = known ? Math.min(100, Math.max(0, b.fraction * 100)) : 0;
  const label = isNum(b.used) && isNum(b.cap)
    ? `${b.used} / ${b.cap}${known ? ` (${(b.fraction * 100).toFixed(1)}%)` : ""}`
    : `${b.used ?? MISSING} / ${b.cap ?? MISSING}`;
  const fill = el("div", { style: `width:${pct}%;height:100%;background:${pct >= 90 ? "#d9534f" : "#4f7cff"}` });
  const track = el("div", {
    role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100",
    "aria-valuenow": known ? String(Math.round(pct)) : "0",
    style: "height:16px;background:rgba(128,128,128,.25);border-radius:8px;overflow:hidden",
  }, fill);
  return el("div", { class: "evosteer-budget" }, el("div", {}, `Budget: ${label}`), track);
}

export function renderPage(data) {
  const root = el("div", { class: "evosteer-page", style: "padding:16px;max-width:640px" });
  root.append(el("h2", {}, `EvoSteer: ${data.experiment ?? MISSING}`));
  root.append(el("h3", {}, "Best fitness per generation"), renderFitnessChart(data.generations));
  root.append(renderBudgetBar(data.budget));
  const warnings = Array.isArray(data.warnings) ? data.warnings : [];
  if (warnings.length) {
    const list = el("ul", { class: "evosteer-warnings" });
    for (const w of warnings) list.append(el("li", {}, String(w)));
    root.append(el("h3", {}, "Warnings"), list);
  }
  return root;
}

async function load(experiment) {
  const url = `${DATA_PATH}?experiment=${encodeURIComponent(experiment)}`;
  try {
    const res = await fetch(url);
    return await res.json();
  } catch (err) {
    return { experiment, generations: [], budget: {}, warnings: [`could not load ${url}: ${err.message}`] };
  }
}

/** Mount the page into `container`. The experiment name is taken from `?experiment=` unless given. */
export async function mount(container, { experiment } = {}) {
  const name = experiment ?? new URLSearchParams(globalThis.location?.search ?? "").get("experiment") ?? "";
  const body = el("div");
  const input = el("input", { type: "text", value: name, placeholder: "experiment name", "aria-label": "experiment" });
  const refresh = async () => body.replaceChildren(renderPage(await load(input.value.trim())));
  const button = el("button", { type: "button", onclick: refresh }, "Load");
  container.replaceChildren(el("div", { style: "padding:16px 16px 0" }, input, button), body);
  await refresh();
}

export const pages = [{ route: ROUTE, label: "EvoSteer", icon: "Dna", mount }];
export default { pages, mount };
