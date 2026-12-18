/* The compute notice on top of every page (/api/compute, gamekit/views.py compute_notice): whether `desk on --gaming`
   holds evalkit's queue, and the processes on the GPU with their memory. It only shows: a run checks the hold itself.
   A failed request is said in the notice and leaves the page alone. */
import {ApiError, get} from "./api.js";
import {$} from "./dom.js";
import {esc, fmt} from "./format.js";

const TYPES = {C: "compute", G: "graphics", "C+G": "compute and graphics"};

function hold(h) {
  if (h == null) return "";      // site.toml names no evalkit queue
  return `<span>Gaming hold ${h.held
    ? `<span class="pill good">held</span> <span class="muted">evalkit's queue is held, nothing of it running</span>`
    : `<span class="pill warn">not held</span> <span class="muted">${esc(h.why)}</span>`}</span>`;
}

function gpu(g) {
  if (g.error) return `<span>GPU <span class="bad">not read: ${esc(g.error)}</span></span>`;
  const procs = g.processes.map(p =>
    `<span class="chip${p.type.includes("C") ? " compute" : ""}" title="pid ${Number(p.pid)}, ${esc(TYPES[p.type] ?? p.type)}">` +
    `${esc(p.name)} ${fmt(p.mib)} MiB</span>`).join(" ");
  return `<span>GPU ${fmt(g.vram_used_mib)} MiB used${procs ? ": " + procs : `, <span class="muted">no processes</span>`}</span>`;
}

export async function loadCompute() {
  try {
    const n = await get("/api/compute");
    $("#compute").innerHTML = hold(n.hold) + gpu(n.gpu);
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    $("#compute").innerHTML = `<span class="err">Compute notice: ${e.status ? `error ${e.status}: ` : ""}${esc(e.message)}</span>`;
  }
}
