/* One pass (#pass/<id>): its frame times over time, the frames over 33 and 60 ms, its hardware samples, its readout
   results and proof, and its metrics at every version. An invalid pass shows its numbers with its reason. */
import {get} from "./api.js";
import {$, card, details, kpi, pill, pre, runLink} from "./dom.js";
import {esc, fmt, mver, secs, ver, when} from "./format.js";
import {frameChart, lineChart} from "./charts.js";

const HW = [["gpu_w", "GPU power", "W"], ["gpu_temp_c", "GPU temperature", "°C"], ["gpu_util_pct", "GPU use", "%"],
  ["gpu_mhz", "GPU clock", "MHz"], ["vram_mib", "VRAM", "MiB"], ["cpu_pct", "CPU use", "%"]];

function slowList(list, limit) {
  if (!list.length) return `<span class="muted">none</span>`;
  const shown = list.slice(0, limit).map(([t, ms]) => `<span class="chip" title="${fmt(t, 2)} s into the pass">${fmt(ms, 1)} ms <span class="muted">at ${secs(t)}</span></span>`).join(" ");
  return shown + (list.length > limit ? ` <span class="muted">and ${list.length - limit} more</span>` : "");
}

export async function loadPass(id) {
  const p = await get(`/api/pass?id=${encodeURIComponent(id)}`);
  const m = p.metrics.find(x => x.current) ?? p.metrics[p.metrics.length - 1];
  const v = m?.values;
  const state = p.status === "error" ? pill("error") : p.invalid_reason ? pill("invalid") : pill("ok");
  const facts = [
    ["Run", `${runLink(p.run_id)} <span class="muted">${esc(p.suite)}, started ${when(p.run_started)}</span>` + (p.provenance ? ` <span class="muted">${esc(p.provenance)}</span>` : "")],
    ["Scenario", `${esc(p.scenario)} <span class="muted" title="${esc(p.scenario_version)}">@${esc(ver(p.scenario_version))}</span>`],
    ["Config", `${esc(p.config)} <span class="muted" title="${esc(p.config_version)}">@${esc(ver(p.config_version))}</span>`],
    ["Stream", esc(p.stream)],
    ["Rep", `${p.rep}${p.warmup ? " (warm-up: not in comparisons)" : ""}`],
    ["Measured", p.wall_start ? `${fmt(p.wall_end - p.wall_start, 1)} s` : "–"],
    ["State", state + (p.invalid_reason ? ` <span class="warn">${esc(p.invalid_reason)}</span>` : "") + (p.error ? ` <span class="bad">${esc(p.error)}</span>` : "")],
  ];
  const notes = p.notes ?? {};
  const unchecked = notes.readout_unchecked ?? [];
  const readout = (unchecked.length ? `<p class="warn">Readout checks not run: ${unchecked.map(esc).join("; ")}</p>` : `<p class="muted">No readout check was left unrun.</p>`) +
    (notes.active ? `<p>What the game reported as active:</p>${pre(notes.active)}` : "") +
    (notes.game_reports ? details("the game's own report", pre(notes.game_reports)) : "");
  const proof = !p.proof ? `<p class="muted">No proof.</p>`
    : p.proof.type?.startsWith("image/") ? `<img class="proof" src="/api/proof?pass=${Number(p.id)}" alt="the screen that proves the pass ended">`
    : `<a href="/api/proof?pass=${Number(p.id)}">${esc(p.proof.path)}</a>`;
  const hw = p.hardware;
  const hwBody = !hw ? `<p class="muted">No hardware readings.</p>`
    : (hw.summary ? `<dl class="facts cols">${Object.entries(hw.summary).map(([k, x]) => `<dt>${esc(k)}</dt><dd>${esc(typeof x === "number" ? fmt(x, 1) : x)}</dd>`).join("")}</dl>` : "") +
      `<div class="minis">${HW.map(([k, label, unit]) => lineChart(hw.samples.map(s => [s.s, s[k]]), label, unit)).join("")}</div>` +
      (hw.samples.length ? "" : `<p class="muted">No samples kept, only the summary.</p>`) +
      (hw.format ? `<p class="muted">${esc(hw.format)}</p>` : "");
  const slow = p.slow_frames;
  const versions = p.metrics.map(x => `<tr><td>${mver(x.version)}${x.current ? ' <span class="tag good">this code\'s</span>' : ""}</td>
    <td>${when(x.computed)}</td><td class="n">${fmt(x.values.avg, 1)}</td><td class="n">${fmt(x.values.low1, 1)}</td>
    <td class="n">${fmt(x.values.low01, 1)}</td><td class="n">${fmt(x.values.over33)}</td><td class="n">${fmt(x.values.max_ms, 1)}</td></tr>`).join("");

  $("#pass-body").innerHTML = `<h2>Pass ${p.id}</h2>` +
    card("", `<dl class="facts">${facts.map(([k, x]) => `<dt>${k}</dt><dd>${x}</dd>`).join("")}</dl>`) +
    (v ? `<div class="grid g6">${kpi("Avg fps", fmt(v.avg, 1), `median ${fmt(v.median, 1)}`)}${kpi("1% low", fmt(v.low1, 1), "fps")}
      ${kpi("0.1% low", fmt(v.low01, 1), "fps")}${kpi("Worst 4 s", fmt(v.worst4s, 1), "fps")}
      ${kpi("&gt;33 ms", fmt(v.over33), `${fmt(v.over20)} over 20 ms`)}${kpi("Max", fmt(v.max_ms, 1), "ms")}</div>
      <p class="muted small">${fmt(v.frames)} frames over ${fmt(v.secs, 1)} s, metrics ${mver(m.version)}</p>`
      : card("", `<p class="muted">No metric row: ${p.status === "error" ? "the pass failed" : "too few frames, or not recomputed"}.</p>`)) +
    card("Frame times", p.frames_error ? `<p class="err">${esc(p.frames_error)}</p>` : p.frames_ms ? frameChart(p.frames_ms) : `<p class="muted">No frames stored.</p>`) +
    card(`Slow frames`, `<p><b>Over ${fmt(slow.over33_ms, 1)} ms:</b> ${fmt(slow.over33.length)} &nbsp; ${slowList(slow.over33, 40)}</p>
      <p><b>Over ${fmt(slow.over60_ms)} ms:</b> ${fmt(slow.over60.length)} &nbsp; ${slowList(slow.over60, 40)}</p>`) +
    card("Hardware", hwBody) +
    `<div class="grid g2">${card("Readout", readout)}${card("Proof", proof)}</div>` +
    card("Recorded with the pass",
      details("notes", pre(notes)) + (p.stream_report ? details("stream", pre(p.stream_report)) : "") +
      (p.other_load ? details("other load on the GPU", pre(p.other_load)) : "") +
      `<p class="muted small">frames ${esc(p.frames_path ?? "–")} sha256 ${esc((p.frames_sha256 ?? "").slice(0, 12))}</p>`) +
    card("Metrics at every version", `<table><thead><tr><th>Version</th><th>Computed</th><th class="n">Avg fps</th><th class="n">1% low</th>
      <th class="n">0.1% low</th><th class="n">&gt;33 ms</th><th class="n">Max ms</th></tr></thead><tbody>${versions || '<tr><td colspan="7" class="muted">none</td></tr>'}</tbody></table>`);
}
