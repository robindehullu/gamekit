/* Sortable tables. A column is {key, label, tip, num, value(row), cell(row)}; a sort is {key, dir}, dir 1 ascending or
   -1. Headers are buttons, so the keyboard can sort; aria-sort says which column and which way. Rows with no value go
   last whichever way it runs. */
import {esc} from "./format.js";

export function table(name, cols, rows, sort, rowClass = () => "") {
  const value = cols.find(c => c.key === sort.key)?.value ?? (() => 0);
  const missing = r => value(r) == null;
  const sorted = [...rows].sort((a, b) => missing(a) - missing(b) ||
    (missing(a) ? 0 : sort.dir * (typeof value(a) === "string" ? value(a).localeCompare(value(b)) : value(a) - value(b))));
  const head = cols.map(c => {
    const dir = sort.key === c.key ? (sort.dir > 0 ? "ascending" : "descending") : null;
    return `<th class="${c.num ? "n" : ""}"${dir ? ` aria-sort="${dir}"` : ""}>` +
      (c.value ? `<button class="sort" type="button" data-table="${name}" data-sort="${c.key}"${c.tip ? ` title="${esc(c.tip)}"` : ""}>${c.label}</button>`
               : `<span${c.tip ? ` title="${esc(c.tip)}"` : ""}>${c.label}</span>`) + "</th>";
  }).join("");
  const body = sorted.map(r => `<tr class="${rowClass(r)}">${cols.map(c => `<td class="${c.num ? "n" : ""}">${c.cell(r)}</td>`).join("")}</tr>`).join("");
  return `<div class="hs"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

/** the sort after a click on column key: the same column flips, a new one starts high-first (numbers) or A-Z (text) */
export const nextSort = (sort, key, cols) =>
  sort.key === key ? {key, dir: -sort.dir} : {key, dir: cols.find(c => c.key === key).num ? -1 : 1};

/** listen in root for clicks on the sort buttons of table `name` */
export function onSort(root, name, handler) {
  root.addEventListener("click", e => {
    const b = e.target.closest("button.sort");
    if (b && b.dataset.table === name) handler(b.dataset.sort);
  });
}
