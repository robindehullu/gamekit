/* Small DOM helpers shared by the pages. Pages build HTML strings with esc() on every value they did not write. */
import {ApiError} from "./api.js";
import {esc} from "./format.js";

export const $ = s => document.querySelector(s);
export const $$ = s => [...document.querySelectorAll(s)];
export const card = (title, body, cls = "") => `<div class="card ${cls}">${title ? `<h3>${title}</h3>` : ""}${body}</div>`;
export const kpi = (title, value, sub = "") => `<div class="card kpi"><h3>${title}</h3><div class="v">${value}</div><div class="s">${sub}</div></div>`;
export const runLink = id => `<a href="#run/${Number(id)}">run ${Number(id)}</a>`;
export const passLink = (id, text = `pass ${Number(id)}`) => `<a href="#pass/${Number(id)}">${esc(text)}</a>`;
export const details = (summary, body) => `<details class="more"><summary>${summary}</summary>${body}</details>`;
export const pre = obj => `<pre>${esc(JSON.stringify(obj, null, 1))}</pre>`;

const STATUS = {done: "done", ok: "done", running: "running", error: "bad", failed: "bad", stopped: "muted", invalid: "warn"};
/** a status as a pill, always with its text */
export const pill = (text, tip = "") => `<span class="pill ${STATUS[text] ?? "muted"}"${tip ? ` title="${esc(tip)}"` : ""}>${esc(text)}</span>`;

/** show an API error above the page (#<page>-error); anything that is not an ApiError is a bug and is thrown on */
export function showError(page, e) {
  if (!(e instanceof ApiError)) throw e;
  $("#" + page + "-error").innerHTML = `<p class="err" role="alert">${e.status ? `Error ${e.status}: ` : ""}${esc(e.message)}</p>`;
}
export const clearError = page => { $("#" + page + "-error").innerHTML = ""; };
