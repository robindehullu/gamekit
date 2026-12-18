/* One run (#run/<id>): what it ran, on what, with which code, and its passes with their metrics. */
import {get} from "./api.js";
import {$, card, details, passLink, pill, pre} from "./dom.js";
import {ap, esc, fmt, mver, ver, when} from "./format.js";

export async function loadRun(id) {
  const r = await get(`/api/run?id=${encodeURIComponent(id)}`);
  const env = r.environment ?? {};
  const code = r.provenance
    ? `${esc(r.provenance)} <span class="muted">from ${esc(r.imported_from)}</span>`
    : `commit ${esc(r.git_commit ?? "–")}` + (r.git_dirty ? ` <span class="warn">+ uncommitted changes ${esc((r.git_diff_sha ?? "").slice(0, 12))}</span>` : ", clean");
  const facts = [
    ["Suite", `${esc(r.suite)} <span class="muted">@${esc(ver(r.suite_version))}</span>`],
    ["Stream", `${esc(r.stream)} <span class="muted">@${esc(ver(r.stream_version))}</span>` + (r.client ? ` on ${esc(r.client)}` : "")],
    ["Status", pill(r.status) + (r.error ? ` <span class="bad">${esc(r.error)}</span>` : "")],
    ["Started", `${when(r.started)} <span class="muted">ended ${when(r.ended)}</span>`],
    ["Code", code],
    ["Driver", esc(env.gpu?.driver ?? "–")],
    ["Access point", ap(env.wifi_bssid)],
    ["Environment", `${esc((r.environment_hash ?? "–").slice(0, 12))} ` + details("snapshot", pre(env))],
  ];
  const rows = r.passes.map(p => {
    const m = p.metric;
    const state = p.status === "error" ? pill("error", p.error) : p.invalid_reason ? pill("invalid", p.invalid_reason) : pill("ok");
    return `<tr class="${p.warmup ? "dim" : ""}"><td>${passLink(p.id, String(p.id))}</td><td>${esc(p.scenario)}</td>
      <td>${esc(p.config)} <span class="muted">@${esc(ver(p.config_version))}</span></td>
      <td class="n">${p.rep}${p.warmup ? ' <span class="muted">warm-up</span>' : ""}</td><td>${state}</td>
      <td class="n">${fmt(m?.avg, 1)}</td><td class="n">${fmt(m?.low1, 1)}</td><td class="n">${fmt(m?.low01, 1)}</td>
      <td class="n">${fmt(m?.over33)}</td><td class="n">${fmt(m?.max_ms, 1)}</td>
      <td class="why">${esc(p.invalid_reason ?? p.error ?? "")}</td></tr>`;
  }).join("");
  $("#run-body").innerHTML = `<h2>Run ${r.id}</h2>` +
    card("", `<dl class="facts">${facts.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`) +
    card(`Passes <span class="muted">metrics ${mver(r.metrics_version)}</span>`,
      `<div class="hs"><table><thead><tr><th>Pass</th><th>Scenario</th><th>Config</th><th class="n">Rep</th><th>State</th>
       <th class="n">Avg fps</th><th class="n">1% low</th><th class="n">0.1% low</th><th class="n">&gt;33 ms</th><th class="n">Max ms</th><th>Why</th>
       </tr></thead><tbody>${rows}</tbody></table></div>`);
}
