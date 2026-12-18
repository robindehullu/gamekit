/* The Set aside page: every pass that is not in a comparison because it is invalid or failed, with its reason. */
import {get} from "./api.js";
import {$, card, passLink, pill, runLink} from "./dom.js";
import {esc, ver, when} from "./format.js";

export async function loadAside() {
  const {passes} = await get("/api/set-aside");
  const rows = passes.map(p => `<tr><td>${passLink(p.id, String(p.id))}</td><td>${runLink(p.run_id)}</td><td>${when(p.started)}</td>
    <td>${esc(p.scenario)}</td><td>${esc(p.config)} <span class="muted">@${esc(ver(p.config_version))}</span></td><td>${esc(p.stream)}</td>
    <td class="n">${p.rep}${p.warmup ? ' <span class="muted">warm-up</span>' : ""}</td>
    <td>${p.status === "error" ? pill("error") : pill("invalid")}</td><td class="why">${esc(p.invalid_reason ?? p.error)}</td></tr>`).join("");
  $("#aside-body").innerHTML = card(`Invalid and failed passes <span class="muted">${passes.length}</span>`,
    passes.length ? `<p class="muted">Kept, never deleted: an invalid pass still has its numbers on its own page.</p>
      <div class="hs"><table><thead><tr><th>Pass</th><th>Run</th><th>Started</th><th>Scenario</th><th>Config</th><th>Stream</th>
      <th class="n">Rep</th><th>State</th><th>Why</th></tr></thead><tbody>${rows}</tbody></table></div>`
      : `<p class="muted">None.</p>`);
}
