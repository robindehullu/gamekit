/* The dashboard's entry point: the pages, the hash that picks one, polling, the day/night switch. Pages in the tab bar
   are #runs, #compare, #aside and #queue; a run is #run/<id> and a pass #pass/<id>. A failed request shows its status and
   message above its page and leaves the rest as it was. The compute notice on top is loaded with every page and
   refreshed every 30 s while the dashboard is in view. */
import {$, $$, clearError, showError} from "./dom.js";
import {initRuns, loadRuns} from "./runs.js";
import {initCompare, loadCompare} from "./compare.js";
import {loadAside} from "./aside.js";
import {loadQueue} from "./queue.js";
import {loadRun} from "./run.js";
import {loadPass} from "./pass.js";
import {loadCompute} from "./compute.js";

/* page -> how to load it and how often (ms) to refresh it while it is open (0: not refreshed) */
const PAGES = {
  runs: {load: loadRuns, every: 15000},
  compare: {load: loadCompare, every: 0},
  aside: {load: loadAside, every: 60000},
  queue: {load: loadQueue, every: 15000},
  run: {load: loadRun, every: 0},
  pass: {load: loadPass, every: 0},
};
let page = "runs", arg = null;

function parseHash() {
  const [k, id] = location.hash.slice(1).split("/");
  if ((k === "run" || k === "pass") && /^\d+$/.test(id ?? "")) return [k, id];
  return [PAGES[k] && k !== "run" && k !== "pass" ? k : "runs", null];
}

async function load(k = page) {
  try {
    await PAGES[k].load(arg);
    clearError(k);
    $("#stamp").textContent = "updated " + new Date().toLocaleTimeString("en-GB");
  } catch (e) {
    showError(k, e);
  }
}

function show() {
  [page, arg] = parseHash();
  $$("#tabs button").forEach(b => {
    const on = b.dataset.k === page;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on);
    b.tabIndex = on || (!$$("#tabs button.on").length && b.dataset.k === "runs") ? 0 : -1;
  });
  $$("main section").forEach(s => s.classList.toggle("on", s.id === page));
  window.scrollTo(0, 0);
  load();
  loadCompute();
}

$("#tabs").addEventListener("click", e => {
  const b = e.target.closest("button[data-k]");
  if (b) location.hash = b.dataset.k;
});
$("#tabs").addEventListener("keydown", e => {   // arrow keys move between tabs
  const ks = $$("#tabs button").map(b => b.dataset.k), i = Math.max(0, ks.indexOf(page)), d = {ArrowRight: 1, ArrowLeft: -1}[e.key];
  if (d) { const k = ks[(i + d + ks.length) % ks.length]; location.hash = k; $(`#tabs [data-k="${k}"]`).focus(); }
});
window.addEventListener("hashchange", show);
setInterval(() => { if (!document.hidden) loadCompute(); }, 30000);
for (const [k, p] of Object.entries(PAGES)) {
  if (p.every) setInterval(() => { if (page === k && !document.hidden) load(k); }, p.every);
}

/* ---- day / night ---- */
const theme = $("#theme");
const paintTheme = () => {
  const light = document.documentElement.dataset.theme === "light";
  theme.textContent = light ? "☾" : "☀";
  theme.title = light ? "Switch to dark" : "Switch to light";
  theme.setAttribute("aria-label", theme.title);
};
theme.onclick = () => {
  const r = document.documentElement, light = r.dataset.theme !== "light";
  if (light) r.dataset.theme = "light"; else delete r.dataset.theme;
  localStorage.setItem("gamekit-theme", light ? "light" : "dark");
  paintTheme();
};

paintTheme();
initRuns();
initCompare(e => showError("compare", e));
show();
