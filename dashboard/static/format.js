/* How the pages write values: the one place. Times from the database are local `2026-12-16 20:51:42`; the pages show
   them to the minute. */
export const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
export const fmt = (x, d = 0) => x == null || isNaN(x) ? "–"
  : Number(x).toLocaleString("en-GB", {maximumFractionDigits: d, minimumFractionDigits: d});
export const when = s => s ? esc(s.slice(0, 16)) : "–";
export const plural = (n, word) => `${fmt(n)} ${word}${n === 1 ? "" : "s"}`;
/** a spec version, shortened: imported-8d8d0d8c57dc stays readable as imported-8d8d0d */
export const ver = v => v == null ? "–" : v.startsWith("imported-") ? "imported-" + v.slice(9, 15) : v.slice(0, 8);
/** a metrics version: metrics@a608daee */
export const mver = v => esc(v);
/** an access point (BSSID): its last three bytes, which tell this house's apart */
export const ap = b => b == null ? "unknown" : esc(b.slice(-8));
/** seconds as 1:05 */
export const secs = s => s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
