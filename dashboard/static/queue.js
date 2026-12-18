/* The Queue page (/api/queue, gamekit/views.py queue): gamekit's queue of runs without a stream, the worker and the
   gaming hold it took. It only shows: items are added and removed with `gamekit queue` on the desktop. */
import {get} from "./api.js";
import {$, card, pill, runLink} from "./dom.js";
import {esc, when} from "./format.js";

const HOLD = {
  taking: "taking the gaming hold: `desk on --gaming` waits for evalkit's running suite",
  took: "has the gaming hold (it took it, and releases it when it is done)",
  "was held": "plays under a gaming hold that was there before it (it leaves it held)",
  releasing: "releasing the gaming hold (`desk off --gaming`)",
};

function worker(n) {
  if (n.stale) return `<p class="warn" role="alert">${esc(n.stale)}</p>`;
  if (!n.working) return `<p class="muted">No worker. <code>gamekit queue work</code> takes the gaming hold, plays every waiting item, releases the hold and exits.</p>`;
  const w = n.worker ?? {};
  return `<p>${pill("running")} Worker pid ${Number(w.pid)} since ${when(w.started)}: ${esc(HOLD[w.hold] ?? w.hold)}` +
    (w.waiting_for ? `; waiting for ${esc(w.waiting_for)}` : "") +
    (w.desk_log ? ` <span class="muted">desk's output: ${esc(w.desk_log)}</span>` : "") + `</p>`;
}

export async function loadQueue() {
  const n = await get("/api/queue");
  const rows = n.items.slice().reverse().map(x => `<tr><td class="n">${Number(x.id)}</td><td>${pill(x.state)}</td>
    <td>${esc(x.suite)}</td><td>${x.configs.map(esc).join("<br>")}</td><td>${esc(x.stream)}</td>
    <td>${when(x.added)}</td><td>${when(x.started)}</td><td>${when(x.ended)}</td>
    <td>${x.run_id == null ? "–" : runLink(x.run_id)}</td>
    <td class="small">${x.log ? esc(x.log) : ""}${x.exit_code ? ` <span class="bad">exit ${Number(x.exit_code)}</span>` : ""}</td>
    <td class="why">${esc(x.notes)}</td></tr>`).join("");
  $("#queue-body").innerHTML = card("Worker", worker(n)) + card(`Items <span class="muted">${n.items.length}</span>`,
    n.items.length ? `<div class="hs"><table><thead><tr><th class="n">Item</th><th>State</th><th>Suite</th><th>Configs</th>
      <th>Stream</th><th>Added</th><th>Started</th><th>Ended</th><th>Run</th><th>Log</th><th>Notes</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`
      : `<p class="muted">Empty. <code>gamekit queue add -s SUITE -c CONFIG</code> queues a run without a stream.</p>`);
}
