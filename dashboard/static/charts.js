/* SVG charts for the pass page. They only draw what they are given; every chart has a text label. */
import {esc, fmt, secs} from "./format.js";

const W = 900, PAD = [12, 12, 24, 44];   // top, right, bottom, left

function axes(H, ymax, yfmt, tmax, yticks) {
  const X = t => PAD[3] + (W - PAD[1] - PAD[3]) * t / Math.max(tmax, 1e-9);
  const Y = v => H - PAD[2] - (H - PAD[0] - PAD[2]) * Math.min(v, ymax) / ymax;
  let g = "";
  for (const v of yticks) {
    g += `<line x1="${PAD[3]}" x2="${W - PAD[1]}" y1="${Y(v)}" y2="${Y(v)}" class="grid"/>` +
      `<text x="${PAD[3] - 6}" y="${Y(v) + 4}" text-anchor="end">${yfmt(v)}</text>`;
  }
  const step = [5, 10, 15, 30, 60, 120, 300].find(s => tmax / s <= 10) ?? 600;
  for (let t = 0; t <= tmax; t += step) g += `<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${secs(t)}</text>`;
  return {X, Y, g};
}

/** frame times over the pass: per pixel column the fastest and slowest frame as a band, with lines at 16.7, 33.4
    and 60 ms; a frame above the top of the chart is a red tick there, with its time in its tooltip */
export function frameChart(ms) {
  const H = 260, n = ms.length;
  if (!n) return `<p class="muted">No frames.</p>`;
  const t = new Float64Array(n + 1);
  for (let i = 0; i < n; i++) t[i + 1] = t[i] + ms[i] / 1000;
  const tmax = t[n], maxMs = Math.max(...ms);
  const ymax = Math.min(Math.max(maxMs * 1.08, 25), 100);
  const {X, Y, g} = axes(H, ymax, v => fmt(v, 0) + " ms", tmax, [0, 16.7, 33.4, 60, 100].filter(v => v <= ymax));
  const cols = 450, lo = new Array(cols).fill(Infinity), hi = new Array(cols).fill(-Infinity);
  for (let i = 0; i < n; i++) {
    const c = Math.min(cols - 1, Math.floor(cols * t[i] / tmax));
    lo[c] = Math.min(lo[c], ms[i]);
    hi[c] = Math.max(hi[c], ms[i]);
  }
  const xs = c => X(tmax * (c + .5) / cols).toFixed(1);
  const used = [...Array(cols).keys()].filter(c => hi[c] > -Infinity);
  const top = used.map((c, i) => `${i ? "L" : "M"}${xs(c)} ${Y(hi[c]).toFixed(1)}`).join(" ");
  const bottom = [...used].reverse().map(c => `L${xs(c)} ${Y(lo[c]).toFixed(1)}`).join(" ");
  let clipped = "";
  for (let i = 0; i < n; i++) {
    if (ms[i] > ymax) clipped += `<line x1="${X(t[i])}" x2="${X(t[i])}" y1="${PAD[0]}" y2="${PAD[0] + 8}" class="clip"><title>${fmt(ms[i], 1)} ms at ${fmt(t[i], 1)} s</title></line>`;
  }
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Frame times over ${fmt(tmax, 0)} s, slowest ${fmt(maxMs, 1)} ms">` +
    `${g}<path d="${top} ${bottom} Z" class="band"/><path d="${top}" class="edge"/>${clipped}</svg>`;
}

/** one hardware value over the pass: pts are [seconds, value]; points without a value are left out */
export function lineChart(pts, label, unit) {
  const H = 150, have = pts.filter(p => p[0] != null && p[1] != null);
  if (have.length < 2) return "";
  const tmax = Math.max(...have.map(p => p[0])), vmax = Math.max(...have.map(p => p[1])) * 1.1 || 1;
  const {X, Y, g} = axes(H, vmax, v => fmt(v, 0), tmax, [0, vmax / 2, vmax]);
  const d = have.map((p, i) => `${i ? "L" : "M"}${X(p[0]).toFixed(1)} ${Y(p[1]).toFixed(1)}`).join(" ");
  return `<figure class="mini"><figcaption>${esc(label)} <span class="muted">(${esc(unit)})</span></figcaption>` +
    `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${esc(label)} over the pass">${g}<path d="${d}" class="edge"/></svg></figure>`;
}
