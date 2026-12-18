/* The Runs page: every run, newest first; a click opens the run. */
import {get} from "./api.js";
import {$, pill, runLink} from "./dom.js";
import {ap, esc, fmt, when} from "./format.js";
import {nextSort, onSort, table} from "./table.js";

let data = null, sort = {key: "started", dir: -1}, imported = true;

const COLS = [
  {key: "id", label: "Run", num: true, value: r => r.id, cell: r => runLink(r.id)},
  {key: "started", label: "Started", value: r => r.started, cell: r => when(r.started)},
  {key: "machine", label: "Machine", tip: "[machine] name in site.toml where the run was played",
   value: r => r.machine, cell: r => esc(r.machine ?? "–")},
  {key: "suite", label: "Suite", value: r => r.suite, cell: r => esc(r.suite)},
  {key: "configs", label: "Config", value: r => r.configs.map(c => c.name).join(" "),
   cell: r => r.configs.map(c => esc(c.name)).join("<br>") || "–"},
  {key: "stream", label: "Stream", value: r => r.stream, cell: r => esc(r.stream)},
  {key: "status", label: "Status", value: r => r.status, cell: r => pill(r.status, r.error ?? "")},
  {key: "passes", label: "Passes", num: true, tip: "passes, warm-ups included", value: r => r.passes,
   cell: r => fmt(r.passes) + (r.warmups ? ` <span class="muted">(${r.warmups} warm-up)</span>` : "")},
  {key: "invalid", label: "Invalid", num: true, value: r => r.invalid, cell: r => r.invalid ? `<span class="warn">${r.invalid}</span>` : "0"},
  {key: "errors", label: "Failed", num: true, value: r => r.errors, cell: r => r.errors ? `<span class="bad">${r.errors}</span>` : "0"},
  {key: "driver", label: "Driver", value: r => r.environment.driver, cell: r => esc(r.environment.driver ?? "–")},
  {key: "profile", label: "Profile", tip: "the platform profile (a laptop's balanced, performance, ...)",
   value: r => r.environment.platform_profile, cell: r => esc(r.environment.platform_profile ?? "–")},
  {key: "ap", label: "Access point", tip: "the machine's Wi-Fi access point (BSSID), last three bytes",
   value: r => r.environment.access_point, cell: r => ap(r.environment.access_point)},
  {key: "code", label: "Code", value: r => r.provenance ?? r.git_commit,
   cell: r => r.provenance ? `<span class="muted" title="${esc(r.imported_from)}">${esc(r.provenance)}</span>`
     : esc(r.git_commit ?? "–") + (r.git_dirty ? ` <span class="warn" title="uncommitted changes ${esc(r.git_diff_sha)}">+ changes</span>` : "")},
];

function render() {
  const rows = data.runs.filter(r => imported || !r.provenance);
  const n = data.runs.filter(r => r.provenance).length;
  $("#runs-body").innerHTML = `<div class="bar-top"><label><input type="checkbox" id="runs-imported"${imported ? " checked" : ""}>
    Show imported runs (${n})</label><span class="muted">${rows.length} of ${data.runs.length} runs</span></div>
    <div class="card">${rows.length ? table("runs", COLS, rows, sort) : `<p class="muted">No runs yet.</p>`}</div>`;
}

export async function loadRuns() {
  data = await get("/api/runs");
  render();
}

export function initRuns() {
  const root = $("#runs-body");
  onSort(root, "runs", k => { sort = nextSort(sort, k, COLS); render(); });
  root.addEventListener("change", e => { if (e.target.id === "runs-imported") { imported = e.target.checked; render(); } });
}
