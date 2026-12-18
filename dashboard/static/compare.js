/* The Compare page: at one metrics version, one table per scenario version, one row per machine x config version x
   stream profile version. Its rules (which passes count, what the means are) are gamekit/views.py's. */
import {get} from "./api.js";
import {$, card, passLink} from "./dom.js";
import {ap, esc, fmt, mver, plural, ver} from "./format.js";
import {nextSort, table} from "./table.js";

let versions = null, picked = null, data = null, sort = {key: "avg", dir: -1}, currentOnly = false;

const mean = k => r => r.mean[k];
const COLS = [
  {key: "machine", label: "Machine", value: r => r.machine, cell: r => esc(r.machine ?? "–")},
  {key: "config", label: "Config", value: r => r.config,
   cell: r => `${esc(r.config)} <span class="muted" title="${esc(r.config_version)}">@${esc(ver(r.config_version))}</span>`
     + (r.config_current ? ' <span class="tag good" title="the version in configs/ now">current</span>' : "")},
  {key: "stream", label: "Stream", value: r => r.stream,
   cell: r => `${esc(r.stream)} <span class="muted" title="${esc(r.stream_version)}">@${esc(ver(r.stream_version))}</span>`},
  {key: "n", label: "Passes", num: true, tip: "measured passes in the means: played, not a warm-up, not invalid",
   value: r => r.n, cell: r => fmt(r.n)},
  {key: "avg", label: "Avg fps", num: true, value: mean("avg"),
   cell: r => `<b>${fmt(r.mean.avg, 1)}</b>` + (r.avg_range && r.n > 1 ? ` <span class="muted">${fmt(r.avg_range[0], 1)}–${fmt(r.avg_range[1], 1)}</span>` : "")},
  {key: "low1", label: "1% low", num: true, value: mean("low1"), cell: r => fmt(r.mean.low1, 1)},
  {key: "low01", label: "0.1% low", num: true, value: mean("low01"), cell: r => fmt(r.mean.low01, 1)},
  {key: "worst4s", label: "Worst 4 s", num: true, tip: "the slowest 4-second window, in fps", value: mean("worst4s"), cell: r => fmt(r.mean.worst4s, 1)},
  {key: "over33", label: ">33 ms", num: true, tip: "frames over 33.4 ms per pass", value: mean("over33"), cell: r => fmt(r.mean.over33, 1)},
  {key: "stutter", label: "Stutter", num: true, tip: "frames over twice the pass's median (and 12 ms), per pass", value: mean("stutter"), cell: r => fmt(r.mean.stutter, 1)},
  {key: "max_ms", label: "Max ms", num: true, tip: "the slowest frame of all its passes", value: r => r.max_ms, cell: r => fmt(r.max_ms, 1)},
  {key: "ap", label: "Access point", value: r => r.access_points.join(" "), cell: r => r.access_points.map(ap).join("<br>")},
  {key: "aside", label: "Not counted", tip: "invalid, failed, or without a metric row at this version",
   value: r => r.invalid.length + r.errors + r.no_metric, cell: notCounted},
  {key: "passes", label: "", cell: r => r.passes.map(id => passLink(id, String(id))).join(" ")},
];

function notCounted(r) {
  const parts = [];
  if (r.invalid.length) parts.push(`<span class="warn" title="${esc(r.invalid.map(i => `pass ${i.pass}: ${i.reason}`).join("\n"))}">${r.invalid.length} invalid</span>`);
  if (r.errors) parts.push(`<span class="bad">${r.errors} failed</span>`);
  if (r.no_metric) parts.push(`<span class="muted" title="no metric row at this version: too few frames, or not recomputed">${r.no_metric} no metric</span>`);
  return parts.join("<br>") || "";
}

function apNote(t) {
  const notes = [];
  if (t.stream_access_points.length > 1) {
    notes.push(`Its stream runs come from ${t.stream_access_points.length} access points (${t.stream_access_points.map(ap).join(", ")}): ` +
      "compare stream rows on the same access point only; a weak one measures the Wi-Fi.");
  }
  if (t.platform_profiles.length > 1) {
    notes.push(`Its rows ran under ${t.platform_profiles.length} platform profiles (${t.platform_profiles.join(", ")}): ` +
      "compare rows under the same profile only; a laptop's profile moves its power limits.");
  }
  if (t.stream_access_point_unknown) notes.push(`${plural(t.stream_access_point_unknown, "stream row")} include runs with no recorded access point.`);
  return notes.map(n => `<p class="note warn">${esc(n)}</p>`).join("");
}

function render() {
  const tables = data.tables.filter(t => !currentOnly || t.current)
    .map(t => ({...t, rows: t.rows.filter(r => !currentOnly || r.config_current)})).filter(t => t.rows.length);
  const options = versions.versions.map(v => `<option value="${esc(v.version)}"${v.version === picked ? " selected" : ""}>` +
    `${esc(v.version)} (${v.passes} passes${v.current ? ", this code's" : ""})</option>`).join("");
  $("#compare-body").innerHTML = `<div class="bar-top">
      <label>Metrics version <select id="cmp-metrics">${options || `<option>${mver(versions.code)}</option>`}</select></label>
      <label><input type="checkbox" id="cmp-current"${currentOnly ? " checked" : ""}> Current versions only</label>
      <span class="muted">Every number on this page is at ${mver(data.metrics_version)}${data.metrics_version === versions.code ? ", this code's version" : `; this code's is ${mver(versions.code)}`}.</span></div>` +
    (tables.length ? tables.map((t, i) => card(
      `${esc(t.scenario)} <span class="muted" title="${esc(t.scenario_version)}">@${esc(ver(t.scenario_version))}</span>` +
        (t.current ? ' <span class="tag good">current</span>' : ""),
      apNote(t) + table(`cmp${i}`, COLS, t.rows, sort, r => r.n ? "" : "dim"))).join("")
      : card("", `<p class="muted">No measured passes at this version${currentOnly ? " with current versions" : ""}.</p>`));
}

async function fetchData() {
  data = await get(`/api/compare?metrics=${encodeURIComponent(picked)}`);
  render();
}

export async function loadCompare() {
  versions = await get("/api/metrics-versions");
  picked ??= versions.default;
  await fetchData();
}

export function initCompare(onError) {
  const root = $("#compare-body");
  root.addEventListener("click", e => {
    const b = e.target.closest("button.sort");
    if (b && b.dataset.table.startsWith("cmp")) { sort = nextSort(sort, b.dataset.sort, COLS); render(); }
  });
  root.addEventListener("change", e => {
    if (e.target.id === "cmp-current") { currentOnly = e.target.checked; render(); }
    if (e.target.id === "cmp-metrics") { picked = e.target.value; fetchData().catch(onError); }
  });
}
