/* Gift Log frontend: plain JS, no build step. */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const h = (tag, attrs = {}, ...kids) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid);
  return el;
};
const debounce = (fn, ms) => {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
};
const uuid = () =>
  crypto.randomUUID ? crypto.randomUUID()
    : "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
        const r = (Math.random() * 16) | 0;
        return (c === "x" ? r : (r & 3) | 8).toString(16);
      });

/** Group marker shown before group names everywhere. */
const isGroup = (p) => p && p.kind === "group";
const icon = (p) => (isGroup(p) ? h("span", { class: "grp", title: "Group", "aria-label": "Group" }, "👥") : null);

/* ================================================================ API */

class ApiError extends Error {
  /** kind: network | timeout | auth | server | client | aborted */
  constructor(kind, status, message, data) {
    super(message);
    this.kind = kind; this.status = status; this.data = data;
  }
  get retryable() { return ["network", "timeout", "auth", "server"].includes(this.kind); }
}

function detailMessage(data) {
  if (!data) return "";
  const d = data.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((e) => `${(e.loc || []).slice(-1)[0] || ""}: ${e.msg}`).join("; ");
  return "";
}

async function api(path, { method = "GET", body, timeout = 15000, signal } = {}) {
  const ctrl = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; ctrl.abort(); }, timeout);
  if (signal) {
    if (signal.aborted) ctrl.abort();
    else signal.addEventListener("abort", () => ctrl.abort(), { once: true });
  }
  // redirect: "manual": the API never redirects, but the auth proxy does when
  // the session has expired (to the login page, usually on another domain).
  // Followed automatically, that cross-origin redirect fails like a network
  // error ("Can't reach the server"); not followed, it's recognisable.
  const opts = { method, signal: ctrl.signal, credentials: "same-origin", headers: {}, redirect: "manual" };
  if (body instanceof FormData) opts.body = body;
  else if (body !== undefined) {
    opts.body = JSON.stringify(body);
    opts.headers["Content-Type"] = "application/json";
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    if (signal && signal.aborted) throw new ApiError("aborted", 0, "Cancelled");
    if (timedOut) throw new ApiError("timeout", 0, "The server took too long to answer");
    throw new ApiError("network", 0, "Can’t reach the server");
  } finally {
    clearTimeout(timer);
  }
  if (res.type === "opaqueredirect" || res.status === 401 || res.status === 407) {
    Auth.expired();
    throw new ApiError("auth", res.status, Auth.MESSAGE);
  }
  setOnline(true);
  Auth.ok();
  if (res.status === 204) return null;
  const isJson = (res.headers.get("content-type") || "").includes("json");
  // A login page served in place of the API (HTML, no redirect) also means signed out.
  if (!isJson && res.ok) {
    Auth.expired();
    throw new ApiError("auth", res.status, Auth.MESSAGE);
  }
  let data = null;
  try { data = isJson ? await res.json() : null; } catch { /* ignore */ }
  if (!res.ok) {
    const kind = res.status === 401 || res.status === 403 ? "auth" : res.status >= 500 ? "server" : "client";
    throw new ApiError(kind, res.status, detailMessage(data) || `Error ${res.status}`, data);
  }
  return data;
}

function setOnline(on) {
  if (Auth.signedOut) return;  // "Signed out" wins over "Offline"
  $("#conn-status").textContent = "Offline";
  $("#conn-status").hidden = on;
}
window.addEventListener("offline", () => setOnline(false));
window.addEventListener("online", () => { setOnline(true); Outbox.flush(); });

/* ================================================================ toast */

let toastTimer;
function toast(msg, { action, onAction, warn = false, ms = 5000 } = {}) {
  const el = $("#toast");
  $("#toast-msg").textContent = msg;
  el.classList.toggle("warn", warn);
  const btn = $("#toast-action");
  btn.hidden = !action;
  btn.textContent = action || "";
  btn.onclick = action ? () => { el.hidden = true; onAction(); } : null;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), ms);
}

/* ================================================================ dialog */

const Dialog = {
  el: null,
  onClose: null,
  open(content, onClose) {
    const d = (this.el = $("#dlg"));
    d.replaceChildren(content);
    this.onClose = onClose || null;
    if (!d.open) d.showModal();
    // Android back gesture closes the sheet instead of leaving the app.
    // (We don't history.back() on close: that races with re-opening.)
    if (!(history.state && history.state.sheet)) history.pushState({ sheet: true }, "");
  },
  close() {
    const d = $("#dlg");
    if (!d.open) return;
    d.close();
    const cb = this.onClose;
    this.onClose = null;
    if (cb) cb();
  },
};
window.addEventListener("popstate", () => {
  // Back closes the small ask/confirm box first, then the sheet under it,
  // and otherwise goes to the page in the URL.
  if ($("#ask").open) {
    Ask.finish(null);
    if ($("#dlg").open) history.pushState({ sheet: true }, "");
  } else if ($("#dlg").open) {
    Dialog.close();
  } else {
    App.route({ nav: "none" });
  }
});
$("#dlg").addEventListener("cancel", (e) => { e.preventDefault(); Dialog.close(); });
$("#dlg").addEventListener("click", (e) => { if (e.target.id === "dlg") Dialog.close(); });

/* In-app replacement for the browser's native text/yes-no popups: those look
   out of place in an installed app and some embedded browsers don't support
   them. Uses its own <dialog> so it can sit on top of an open sheet. */
const Ask = {
  resolve: null,
  finish(value) {
    const d = $("#ask");
    if (d.open) d.close();
    const r = this.resolve;
    this.resolve = null;
    if (r) r(value);
  },
  /** Resolves to the text (input), true (OK), "alt" (the optional third button) or null. */
  open({ title = "", message = "", input = false, value = "", placeholder = "", ok = "OK",
         danger = false, cancel = "Cancel", alt = null }) {
    this.finish(null);  // only one at a time
    return new Promise((resolve) => {
      this.resolve = resolve;
      const field = input
        ? h("input", { class: "input", value, placeholder, autocapitalize: "words", enterkeyhint: "done" })
        : null;
      const submit = () => {
        if (!input) return this.finish(true);
        const v = field.value.trim();
        if (v) this.finish(v); else field.focus();
      };
      const d = $("#ask");
      d.replaceChildren(h("form", { class: "ask-inner", onsubmit: (e) => { e.preventDefault(); submit(); } },
        title ? h("h2", {}, title) : null,
        message ? h("p", {}, message) : null,
        field,
        h("div", { class: "row ask-actions" },
          h("button", { type: "button", class: "btn secondary", onclick: () => this.finish(null) }, cancel),
          alt ? h("button", { type: "button", class: "btn secondary", onclick: () => this.finish("alt") }, alt) : null,
          h("button", { type: "submit", class: `btn ${danger ? "danger" : "primary"}` }, ok))));
      d.showModal();
      if (field) field.focus();
    });
  },
};
const askConfirm = (message, opts = {}) => Ask.open({ message, ...opts }).then(Boolean);
const askText = (title, opts = {}) => Ask.open({ title, input: true, ...opts });
$("#ask").addEventListener("cancel", (e) => { e.preventDefault(); Ask.finish(null); });

function sheet(title, ...body) {
  return h("div", { class: "sheet-inner" },
    h("div", { class: "sheet-head" },
      h("h2", {}, title),
      h("button", { type: "button", class: "link-btn", onclick: () => Dialog.close() }, "Close")),
    ...body);
}

/** Let the user choose an existing person. Resolves to {id, name} or null. */
function pickPerson(title, { exclude = [], kind = null } = {}) {
  return new Promise(async (resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    const filter = h("input", { class: "input", type: "search", placeholder: "Find a person",
      autocapitalize: "none" });
    const list = h("ul", { class: "list" });
    let people = [];
    const render = () => {
      const q = filter.value.trim().toLowerCase();
      list.replaceChildren(...people
        .filter((p) => !exclude.includes(p.id) && (!kind || p.kind === kind))
        .filter((p) => !q || p.name.toLowerCase().includes(q) ||
          p.aliases.some((a) => a.alias.toLowerCase().includes(q)))
        .map((p) => h("li", {}, h("button", { type: "button", onclick: () => {
          finish(p); Dialog.close();
        } }, h("span", {}, h("div", { class: "name" }, icon(p), p.name),
          p.aliases.length ? h("div", { class: "aka" }, p.aliases.map((a) => a.alias).join(", ")) : null)))));
    };
    filter.addEventListener("input", render);
    Dialog.open(sheet(title, filter, list), () => finish(null));
    try { people = await api("/api/people"); render(); }
    catch (e) { list.replaceChildren(h("li", { class: "error" }, e.message)); }
  });
}

/* ================================================================ people picker */

class PeoplePicker {
  /** side: "from" (chips are aliases) or "to" (chips are people). */
  constructor(root, side) {
    this.root = root;
    this.side = side;
    this.selected = [];
    this.suggestions = [];
    this.active = 0;
    this.cache = new Map();
    this.recent = [];
    this.box = h("div", { class: "picker-box" });
    this.input = h("input", {
      placeholder: side === "from" ? "Who gave it?" : "Who got it?",
      autocapitalize: "words", autocomplete: "off", enterkeyhint: "done",
      "aria-label": side === "from" ? "From" : "To",
    });
    this.list = h("ul", { class: "suggest", hidden: true });
    this.recentRow = h("div", { class: "chips" });
    root.append(this.box, this.list, this.recentRow);
    this.box.addEventListener("click", (e) => { if (e.target === this.box) this.input.focus(); });
    this.input.addEventListener("input", () => this.onInput());
    this.input.addEventListener("keydown", (e) => this.onKey(e));
    this.input.addEventListener("blur", () => setTimeout(() => {
      if (!root.contains(document.activeElement)) this.list.hidden = true;
    }, 150));
    this.fetchSuggest = debounce((q) => this.loadSuggest(q), 120);
    this.render();
  }

  key(p) { return this.side === "from" ? `a${p.alias_id}` : `p${p.person_id}`; }

  add(p) {
    if (!this.selected.some((s) => this.key(s) === this.key(p))) this.selected.push(p);
    this.input.value = "";
    this.list.hidden = true;
    this.render();
    this.input.focus();
  }

  remove(p) {
    this.selected = this.selected.filter((s) => this.key(s) !== this.key(p));
    this.render();
  }

  set(list) { this.selected = [...list]; this.input.value = ""; this.list.hidden = true; this.render(); }
  clear() { this.set([]); }

  label(p) {
    if (this.side === "to") return [p.name, null];
    return [p.alias, p.alias.toLowerCase() !== p.name.toLowerCase() ? p.name : null];
  }

  render() {
    this.box.replaceChildren(
      ...this.selected.map((p) => {
        const [main, sub] = this.label(p);
        return h("button", { type: "button", class: "chip selected", "aria-label": `Remove ${main}`,
          onclick: () => this.remove(p) },
          icon(p), main, sub ? h("span", { class: "sub" }, sub) : null, h("span", { class: "x" }, "×"));
      }),
      this.input);
    const recent = this.recent.filter((r) => !this.selected.some((s) => this.key(s) === this.key(r)));
    this.recentRow.replaceChildren(...recent.slice(0, 6).map((p) => {
      const [main] = this.label(p);
      return h("button", { type: "button", class: "chip recent", onclick: () => this.add(p) }, icon(p), main);
    }));
  }

  async loadRecent() {
    try { this.recent = await api(`/api/people/recent?side=${this.side}`); this.render(); }
    catch { /* not critical */ }
  }

  onInput() {
    const q = this.input.value.trim();
    if (!q) { this.list.hidden = true; return; }
    if (this.cache.has(q.toLowerCase())) this.showSuggest(q, this.cache.get(q.toLowerCase()));
    this.fetchSuggest(q);
  }

  async loadSuggest(q) {
    try {
      const res = await api(`/api/people/suggest?q=${encodeURIComponent(q)}&limit=8`);
      this.cache.set(q.toLowerCase(), res);
      if (this.input.value.trim() === q) this.showSuggest(q, res);
    } catch (e) {
      if (this.input.value.trim() === q) this.showSuggest(q, [], e.message);
    }
  }

  showSuggest(q, res, error) {
    let items = res;
    if (this.side === "to") {  // one row per person
      const seen = new Set();
      items = res.filter((r) => !seen.has(r.person_id) && seen.add(r.person_id));
    }
    const exact = res.some((r) => r.exact);
    this.suggestions = items.map((r) => ({ kind: "pick", p: r }));
    if (!exact) {
      this.suggestions.push({ kind: "new", q });
      this.suggestions.push({ kind: "alias", q });
    }
    this.active = 0;
    this.list.replaceChildren(
      ...(error ? [h("li", { class: "error" }, error)] : []),
      ...this.suggestions.map((s, i) => h("li", {}, h("button", {
        type: "button", class: i === 0 ? "active" : "",
        onmousedown: (e) => e.preventDefault(),  // keep the keyboard up
        onclick: () => this.choose(s),
      }, ...this.suggestionLabel(s)))));
    this.list.hidden = this.suggestions.length === 0;
  }

  suggestionLabel(s) {
    if (s.kind === "new") return [h("span", { class: "add" }, `+ Add “${s.q}”`), h("span", { class: "sub" }, " new person")];
    if (s.kind === "alias") return [h("span", { class: "add" }, `+ “${s.q}” is another name for…`)];
    const p = s.p;
    const grp = isGroup(p) ? [icon(p)] : [];
    const tail = isGroup(p) ? h("span", { class: "sub" }, " group") : "";
    if (this.side === "to") return [...grp, p.name, p.alias.toLowerCase() !== p.name.toLowerCase() ? h("span", { class: "sub" }, ` (${p.alias})`) : "", tail];
    return [...grp, p.alias, p.alias.toLowerCase() !== p.name.toLowerCase() ? h("span", { class: "sub" }, ` → ${p.name}`) : "", tail];
  }

  onKey(e) {
    if (e.key === "Enter") {
      e.preventDefault();
      const s = this.suggestions[this.active];
      if (!this.list.hidden && s && s.kind === "pick") this.choose(s);
    } else if (e.key === "Backspace" && !this.input.value && this.selected.length) {
      this.remove(this.selected[this.selected.length - 1]);
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const n = this.suggestions.length;
      if (!n) return;
      this.active = (this.active + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
      $$("button", this.list).forEach((b, i) => b.classList.toggle("active", i === this.active));
    } else if (e.key === "Escape") {
      this.list.hidden = true;
    }
  }

  async choose(s) {
    try {
      if (s.kind === "pick") return this.add(s.p);
      if (s.kind === "new") {
        const p = await api("/api/people", { method: "POST", body: { name: s.q } });
        this.cache.clear();
        return this.add(fromPerson(p));
      }
      if (s.kind === "alias") {
        const target = await pickPerson(`“${s.q}” is another name for…`);
        if (!target) return this.input.focus();
        const p = await api(`/api/people/${target.id}/aliases`, { method: "POST", body: { alias: s.q } });
        this.cache.clear();
        const a = p.aliases.find((x) => x.alias.toLowerCase() === s.q.toLowerCase());
        return this.add({ alias_id: a.id, alias: a.alias, person_id: p.id, name: p.name, kind: p.kind });
      }
    } catch (e) {
      if (e.status === 409 && e.data && e.data.person) {
        const o = e.data.person;
        toast(`${e.message} — picked them`);
        return this.add({ alias_id: o.alias_id, alias: o.alias, person_id: o.id, name: o.name, kind: o.kind });
      }
      toast(e.message, { warn: true });
    }
  }

  /** If text is typed but not chosen, try to resolve it exactly. Returns error text or null. */
  async commitTyped() {
    const q = this.input.value.trim();
    if (!q) return null;
    let res = this.cache.get(q.toLowerCase());
    if (!res) {
      res = await api(`/api/people/suggest?q=${encodeURIComponent(q)}&limit=8`);
    }
    const exact = res.find((r) => r.exact);
    if (exact) { this.add(exact); return null; }
    this.input.focus();
    this.showSuggest(q, res);
    return `Tap a suggestion for “${q}” (or + Add) before saving`;
  }
}

function fromPerson(p) {
  const a = p.aliases.find((x) => x.is_name) || p.aliases[0];
  return { alias_id: a.id, alias: a.alias, person_id: p.id, name: p.name, kind: p.kind };
}

/* ================================================================ outbox */
// Entries that couldn't reach the server are kept in localStorage and retried.

const Outbox = {
  KEY: "giftlog.outbox.v1",
  flushing: false,
  load() {
    try { return JSON.parse(localStorage.getItem(this.KEY)) || []; } catch { return []; }
  },
  save(list) {
    localStorage.setItem(this.KEY, JSON.stringify(list));  // may throw (quota) – callers handle
    this.renderBadge();
  },
  add(entry) { const l = this.load(); l.push(entry); this.save(l); },
  remove(clientId) { this.save(this.load().filter((e) => e.payload.client_id !== clientId)); },
  renderBadge() {
    const l = this.load();
    const b = $("#outbox-badge");
    b.hidden = l.length === 0;
    const failed = l.filter((e) => e.error).length;
    b.textContent = failed ? `⚠ ${l.length} not saved` : `⟳ ${l.length} waiting to upload`;
  },
  async flush() {
    if (this.flushing) return;
    this.flushing = true;
    try {
      for (const entry of this.load()) {
        try {
          const g = await api("/api/gifts", { method: "POST", body: entry.payload });
          if (entry.photo) {
            try { await uploadPhoto(g.id, dataUrlToBlob(entry.photo)); }
            catch { toast(`“${g.item}” uploaded, but its photo didn’t`, { warn: true }); }
          }
          this.remove(entry.payload.client_id);
          toast(`Uploaded “${g.item}”`);
        } catch (e) {
          if (e.retryable) break;  // still offline – try later
          const l = this.load();
          const it = l.find((x) => x.payload.client_id === entry.payload.client_id);
          if (it) { it.error = e.message; this.save(l); }
        }
      }
    } finally {
      this.flushing = false;
      this.renderBadge();
    }
  },
  show() {
    const list = h("ul", { class: "list" });
    const render = () => list.replaceChildren(...this.load().map((e) => h("li", {},
      h("div", { class: "card" }, h("div", { class: "body" },
        h("div", { class: "item" }, e.payload.item),
        h("div", { class: "who" }, `${e.payload.event} ${e.payload.year}`),
        e.error ? h("div", { class: "error" }, e.error) : h("div", { class: "muted small" }, "Waiting for connection"),
        h("div", { class: "row" },
          h("button", { type: "button", class: "btn secondary", onclick: () => {
            Dialog.close(); App.editDraft(e); this.remove(e.payload.client_id);
          } }, "Edit"),
          h("button", { type: "button", class: "btn danger", onclick: async () => {
            if (await askConfirm(`Discard “${e.payload.item}”? It has not been saved anywhere.`, { ok: "Discard", danger: true })) {
              this.remove(e.payload.client_id); render();
            }
          } }, "Discard")))))));
    render();
    Dialog.open(sheet("Not uploaded yet",
      h("p", { class: "muted small" }, "These gifts are stored on this phone only. They upload automatically when the server is reachable."),
      h("button", { type: "button", class: "btn primary", onclick: async () => { await this.flush(); render(); } }, "Retry now"),
      list));
  },
};
$("#outbox-badge").addEventListener("click", () => Outbox.show());
setInterval(() => { if (Outbox.load().length) Outbox.flush(); }, 30000);

/* ================================================================ photos */

async function resizeImage(file, max = 1600, quality = 0.82) {
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, max / Math.max(bmp.width, bmp.height));
    const c = document.createElement("canvas");
    c.width = Math.round(bmp.width * scale);
    c.height = Math.round(bmp.height * scale);
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    return await new Promise((r) => c.toBlob(r, "image/jpeg", quality));
  } catch {
    return file;  // let the server deal with it
  }
}
const blobToDataUrl = (b) => new Promise((r) => { const fr = new FileReader(); fr.onload = () => r(fr.result); fr.readAsDataURL(b); });
function dataUrlToBlob(u) {
  const [head, b64] = u.split(",");
  const bin = atob(b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  return new Blob([arr], { type: head.slice(5).split(";")[0] });
}
function uploadPhoto(giftId, blob) {
  const fd = new FormData();
  fd.append("file", blob, "photo.jpg");
  return api(`/api/gifts/${giftId}/photo`, { method: "POST", body: fd, timeout: 60000 });
}

/* ================================================================ sign-in */

/** The sign-in proxy's session (Authentik, oauth2-proxy, ...) can expire while the app stays open.
 *  When that happens, a full page load goes through the proxy and normally
 *  comes straight back signed in. API calls can't do that themselves, so:
 *  save what's on screen, reload, and restore it afterwards. Entries waiting
 *  to upload are already kept in the outbox (localStorage). */
const Auth = {
  MESSAGE: "You’ve been signed out. Gifts you save are kept on this phone until you sign in again.",
  RESUME: "giftlog.resume",  // sessionStorage: screen state saved before reloading
  LAST: "giftlog.reauthAt",  // sessionStorage: when we last reloaded to sign in
  signedOut: false,
  lastOk: Date.now(),

  ok() {
    this.lastOk = Date.now();
    if (!this.signedOut) return;
    this.signedOut = false;
    $("#conn-status").hidden = true;
  },

  expired() {
    if (this.signedOut) return;
    this.signedOut = true;
    $("#conn-status").textContent = "Signed out";
    $("#conn-status").hidden = false;
    // Reload straight away unless that would interrupt something, or we only
    // just tried (then the proxy may need an interactive login: let them tap).
    const busy = document.querySelector("dialog[open]") ||
      (document.activeElement && document.activeElement.matches("input, textarea"));
    const recent = Date.now() - (+sessionStorage.getItem(this.LAST) || 0) < 60000;
    if (!busy && !recent) return this.signIn();
    toast(this.MESSAGE, { warn: true, ms: 10 * 60 * 1000, action: "Sign in", onAction: () => this.signIn() });
  },

  signIn() {
    // If a save is in progress, let it finish first (it queues the gift in
    // the outbox and clears the form); otherwise the restored form would
    // show a gift that is also waiting to upload.
    if (App.saving) { setTimeout(() => this.signIn(), 100); return; }
    sessionStorage.setItem(this.LAST, String(Date.now()));
    try {
      sessionStorage.setItem(this.RESUME, JSON.stringify({
        at: Date.now(),
        editing: App.editing,
        form: App.formState(),
      }));
    } catch { /* storage full: reload anyway; the outbox is separate */ }
    location.reload();
  },

  /** After a sign-in reload, put the Add form back as it was. */
  resume() {
    let r = null;
    try { r = JSON.parse(sessionStorage.getItem(this.RESUME) || "null"); } catch { /* ignore */ }
    sessionStorage.removeItem(this.RESUME);
    if (!r || Date.now() - r.at > 15 * 60 * 1000) return;
    if (r.editing) App.enterEdit(r.editing);
    if (r.editing || App.page === "add") App.setFormState(r.form);
  },

  /** Back in the foreground after a while: check the session before the user
   *  starts typing, and upload anything waiting. */
  async onVisible() {
    if (document.visibilityState !== "visible") return;
    if (Date.now() - this.lastOk > 5 * 60 * 1000) {
      try { await api("/api/health", { timeout: 8000 }); } catch { /* handled in api() */ }
    }
    if (!this.signedOut && Outbox.load().length) Outbox.flush();
  },
};
document.addEventListener("visibilitychange", () => Auth.onVisible());
window.addEventListener("pageshow", (e) => { if (e.persisted) Auth.onVisible(); });

/* ================================================================ service worker */

/** Offline caching is for the installed app on its real (HTTPS) host only.
 *  On a dev host it just serves stale files, and in some embedded browsers the
 *  worker can't reach the server at all, so there we remove any old one. */
function setupServiceWorker() {
  if (!("serviceWorker" in navigator)) return;
  const dev = ["localhost", "127.0.0.1", "[::1]", "0.0.0.0"].includes(location.hostname) ||
    location.hostname.endsWith(".localhost");
  if (!dev) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
    return;
  }
  navigator.serviceWorker.getRegistrations()
    .then((regs) => Promise.all(regs.map((r) => r.unregister())))
    .catch(() => {});
  if (window.caches) {
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith("giftlog-")).map((k) => caches.delete(k))))
      .catch(() => {});
  }
}

/* ================================================================ keyboard */

/** On touch devices, hide the tab bar while the on-screen keyboard is open so
 *  Save sits right above it.
 *
 *  A focused text field alone isn't enough: Android doesn't open the keyboard
 *  for a field focused by script (like the autofocused Gift field on load), so
 *  that left the tab bar hidden with no keyboard on screen. Instead we treat
 *  the keyboard as open when a text field has focus *and* the visible height
 *  has shrunk well below the tallest height seen in this orientation. */
function watchKeyboard() {
  if (!matchMedia("(pointer: coarse)").matches) return;  // mouse/keyboard: bar always stays
  const vv = window.visualViewport;
  const height = () => Math.min(window.innerHeight, vv ? vv.height : Infinity);
  let full = height();
  const update = () => {
    const h = height();
    full = Math.max(full, h);
    const field = document.activeElement && document.activeElement.matches("input:not([type=file]), textarea");
    document.body.classList.toggle("typing", !!field && h < full - 150);
  };
  window.addEventListener("resize", update);
  if (vv) vv.addEventListener("resize", update);
  document.addEventListener("focusin", update);
  // Let focus settle (e.g. tapping from one field to the next) before deciding.
  document.addEventListener("focusout", () => setTimeout(update, 50));
  // A new orientation has a new full height; re-learn it.
  const reset = () => setTimeout(() => { full = height(); update(); }, 300);
  if (screen.orientation) screen.orientation.addEventListener("change", reset);
  else window.addEventListener("orientationchange", reset);
}

/* ================================================================ pages */

// Each page has its own URL ("/" is the home screen). The server serves the
// same index.html for all of them; see PAGES in app/main.py.
const PAGES = ["home", "add", "plan", "search", "people", "activity"];
const pathFor = (page) => (page === "home" ? "/" : `/${page}`);
const pageFromPath = (path) => {
  const name = path.replace(/^\/+|\/+$/g, "") || "home";
  return PAGES.includes(name) ? name : "home";
};

// Links to pages (tab bar, home buttons, title) navigate inside the app. A
// modified click (new tab/window) is left to the browser.
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-tab]");
  if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  Search.setBack(null);  // a fresh start, like tapping the tab bar
  App.tab(a.dataset.tab, { nav: "push" });
});

/* ================================================================ app */

const App = {
  meta: null,
  editing: null,       // gift being edited, or null when adding
  draft: null,         // add-form state stashed while editing
  photoBlob: null,     // new photo chosen in the form
  removePhoto: false,
  saving: false,
  lastSaved: null,

  async init() {
    this.from = new PeoplePicker($("#from-picker"), "from");
    this.to = new PeoplePicker($("#to-picker"), "to");
    this.initYear();
    this.bindForm();
    Search.init();
    People.init();
    Activity.init();
    Plan.init();

    watchKeyboard();

    this.route({ nav: "replace" });

    this.setEvent(this.defaultEvent());
    Outbox.renderBadge();
    try {
      this.meta = await api("/api/meta");
      this.eventNotes = this.meta.event_notes;
      this.renderNoteChips();
      if (this.meta.user) $("#whoami").textContent = `Signed in as ${this.meta.user}`;
      if (!localStorage.getItem("giftlog.lastEvent") && !this.isChristmasSeason() && this.meta.last_event) {
        this.setEvent(this.meta.last_event);
      }
    } catch { /* api() handles signed-out; offline is shown in the header */ }
    Auth.resume();
    this.from.loadRecent();
    this.to.loadRecent();
    Outbox.flush();
    setupServiceWorker();
  },

  /** Show the page named in the URL. Old links like "/?tab=add" still work,
   *  and "/search?q=lego" fills in the search. */
  route({ nav = "none" } = {}) {
    const params = new URLSearchParams(location.search);
    let page = pageFromPath(location.pathname);
    if (page === "home" && PAGES.includes(params.get("tab"))) page = params.get("tab");
    if (page === "search" && params.has("q")) $("#q").value = params.get("q");
    this.tab(page, { nav, focus: page !== "search" || !params.has("q") });
  },

  /** Switch pages.
   *  - `focus: false` skips focusing the text field, e.g. when arriving with a
   *    prefilled search, so a phone keyboard doesn't cover the results.
   *  - `nav`: "push" adds a history entry (the user navigated), "replace" (the
   *    default, for moves the app makes itself) updates the current one, and
   *    "none" leaves the URL alone (Back/Forward already changed it). */
  tab(name, { focus = true, nav = "replace" } = {}) {
    if (!PAGES.includes(name)) name = "home";
    this.page = name;
    for (const t of PAGES) $(`#tab-${t}`).hidden = t !== name;
    // The home page's big buttons do the tab bar's job, so it's hidden there.
    document.body.classList.toggle("on-home", name === "home");
    $$("#tabbar [data-tab]").forEach((b) => {
      if (b.dataset.tab === name) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    if (nav !== "none") {
      const q = name === "search" ? Search.query() : "";
      const url = pathFor(name) + (q ? `?q=${encodeURIComponent(q)}` : "");
      if (location.pathname + location.search !== url) {
        if (nav === "push") history.pushState({ page: name }, "", url);
        else history.replaceState({ ...(history.state || {}), page: name }, "", url);
      }
    }
    $("#main").scrollTop = 0;
    // preventScroll: keep the top of the tab (year/event row) in view.
    if (name === "add" && !this.editing && focus) $("#item").focus({ preventScroll: true });
    if (name === "search") { Search.run(); if (focus) $("#q").focus({ preventScroll: true }); }
    if (name === "people") People.load();
    if (name === "activity") Activity.load();
    if (name === "plan") Plan.load();
  },

  /* ---------------- year / event */
  isChristmasSeason() { const m = new Date().getMonth(); return m === 11 || m === 0; },
  defaultEvent() {
    if (this.isChristmasSeason()) return "Christmas";
    return localStorage.getItem("giftlog.lastEvent") || "Birthday";
  },
  defaultYear(event) {
    const d = new Date();
    // In January, Christmas gifts belong to last year's Christmas.
    return d.getMonth() === 0 && event === "Christmas" ? d.getFullYear() - 1 : d.getFullYear();
  },
  initYear() {
    const sel = $("#year");
    const now = new Date().getFullYear();
    for (let y = now + 1; y >= 1990; y--) sel.append(h("option", { value: y }, String(y)));
    sel.value = this.defaultYear(this.defaultEvent());
    $("#year-dec").onclick = () => this.setYear(+sel.value - 1);
    $("#year-inc").onclick = () => this.setYear(+sel.value + 1);
  },
  setYear(y) {
    const sel = $("#year");
    if (![...sel.options].some((o) => +o.value === y)) return;
    sel.value = y;
  },
  get year() { return +$("#year").value; },
  get event() { return $("#event-seg [aria-checked=true]")?.dataset.event || "Christmas"; },
  /** One-tap chips for past "Other" occasions (most used first), narrowed by
   *  what's typed. Replaces a <datalist>, whose browser-drawn popup isn't
   *  reliably tappable in every browser. */
  renderNoteChips() {
    const input = $("#event-note");
    const q = input.value.trim().toLowerCase();
    const notes = (this.eventNotes || [])
      .filter((n) => n.toLowerCase() !== q && (!q || n.toLowerCase().includes(q)))
      .slice(0, 6);
    $("#event-note-chips").replaceChildren(...notes.map((n) => h("button", {
      type: "button", class: "chip recent",
      onmousedown: (e) => e.preventDefault(),  // keep the keyboard up
      onclick: () => { input.value = n; this.renderNoteChips(); $("#item").focus(); },
    }, n)));
  },

  setEvent(ev) {
    $$("#event-seg button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.event === ev)));
    $("#event-note-wrap").hidden = ev !== "Other";
  },

  /* ---------------- form */
  bindForm() {
    $$("#event-seg button").forEach((b) => b.addEventListener("click", () => {
      this.setEvent(b.dataset.event);
      if (b.dataset.event === "Other") { this.renderNoteChips(); $("#event-note").focus(); }
    }));
    $("#event-note").addEventListener("input", () => this.renderNoteChips());
    $("#gift-form").addEventListener("submit", (e) => { e.preventDefault(); this.save(); });
    $("#item").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); this.from.input.focus(); }
    });
    $("#btn-clear").onclick = () => { this.resetForm(true); $("#item").focus(); };
    $("#btn-cancel").onclick = () => this.exitEdit();
    $("#btn-delete").onclick = () => this.deleteEditing();
    $("#photo-input").addEventListener("change", async (e) => {
      const f = e.target.files[0];
      e.target.value = "";
      if (!f) return;
      this.photoBlob = await resizeImage(f);
      this.removePhoto = false;
      this.showPhoto(URL.createObjectURL(this.photoBlob));
    });
    $("#photo-remove").onclick = () => {
      this.photoBlob = null;
      this.removePhoto = true;
      this.showPhoto(null);
    };
  },

  showPhoto(src) {
    $("#photo-preview").hidden = !src;
    $("#photo-remove").hidden = !src;
    if (src) $("#photo-preview").src = src; else $("#photo-preview").removeAttribute("src");
  },

  showError(msg) {
    const el = $("#form-error");
    el.textContent = msg || "";
    el.hidden = !msg;
    if (msg) el.scrollIntoView({ block: "nearest" });
  },

  formState() {
    return {
      year: this.year, event: this.event, event_note: $("#event-note").value.trim(),
      item: $("#item").value.trim(), notes: $("#notes").value.trim(),
      from: [...this.from.selected], to: [...this.to.selected],
    };
  },

  setFormState(s) {
    this.setYear(s.year);
    this.setEvent(s.event);
    $("#event-note").value = s.event_note || "";
    this.renderNoteChips();
    $("#item").value = s.item || "";
    $("#notes").value = s.notes || "";
    this.from.set(s.from || []);
    this.to.set(s.to || []);
    $("#more").open = !!s.notes;
  },

  /** Clear item/from (and photo/notes); keep year/event/to unless `all`. */
  resetForm(all = false) {
    $("#item").value = "";
    $("#notes").value = "";
    this.from.clear();
    if (all) {
      this.to.clear();
      $("#event-note").value = "";
      this.renderNoteChips();
    }
    this.photoBlob = null;
    this.removePhoto = false;
    this.showPhoto(null);
    $("#more").open = false;
    this.showError(null);
  },

  setSaving(on) {
    this.saving = on;
    const b = $("#btn-save");
    b.disabled = on;
    b.classList.toggle("busy", on);
    $("#btn-delete").disabled = on;
  },

  async save() {
    if (this.saving) return;
    this.showError(null);
    this.setSaving(true);
    try {
      for (const p of [this.from, this.to]) {
        let err;
        try { err = await p.commitTyped(); } catch (e) { err = e.message; }
        if (err) return this.showError(err);
      }
      const s = this.formState();
      if (!s.item) { $("#item").focus(); return this.showError("What was the gift?"); }
      const payload = {
        year: s.year, event: s.event, event_note: s.event === "Other" ? s.event_note : "",
        item: s.item, notes: s.notes,
        from_alias_ids: s.from.map((p) => p.alias_id), to_person_ids: s.to.map((p) => p.person_id),
      };
      if (this.editing) return await this.saveEdit(payload);
      payload.client_id = uuid();
      await this.saveNew(payload, s);
    } finally {
      this.setSaving(false);
    }
  },

  async saveNew(payload, s) {
    const photo = this.photoBlob;
    let gift;
    try {
      gift = await api("/api/gifts", { method: "POST", body: payload });
    } catch (e) {
      if (!e.retryable) return this.showError(e.message);
      // Couldn't reach the server: keep it on the phone and retry later.
      try {
        Outbox.add({ payload, photo: photo ? await blobToDataUrl(photo) : null, saved_at: Date.now(),
                     labels: { from: s.from, to: s.to } });
      } catch {
        return this.showError(`${e.message}. Not saved — please try again.`);
      }
      localStorage.setItem("giftlog.lastEvent", s.event);
      this.resetForm();
      $("#item").focus();
      const why = e.kind === "auth" ? "Signed out" : e.message;
      toast(`${why} — “${payload.item}” kept on this phone and will upload automatically`, {
        warn: true, ms: 7000, action: "Undo",
        onAction: () => { Outbox.remove(payload.client_id); this.restoreAfterUndo(s); },
      });
      return;
    }
    localStorage.setItem("giftlog.lastEvent", s.event);
    if (payload.event_note && !(this.eventNotes || []).some((n) => n.toLowerCase() === payload.event_note.toLowerCase())) {
      this.eventNotes = [...(this.eventNotes || []), payload.event_note];
    }
    this.resetForm();
    $("#item").focus();
    let photoNote = "";
    if (photo) {
      try { await uploadPhoto(gift.id, photo); }
      catch (e) { photoNote = " (photo failed — add it from Search)"; }
    }
    const dup = (gift.possible_duplicates || [])[0];
    const dupNote = dup
      ? ` — looks like a duplicate of one ${dup.entered_by || "someone"} added ${
          new Date(dup.entered_at).toLocaleDateString([], { dateStyle: "medium" })}`
      : "";
    toast(`Saved “${gift.item}”${photoNote}${dupNote}`, {
      action: "Undo", ms: dup ? 10000 : 6000, warn: !!(photoNote || dup),
      onAction: async () => {
        try {
          await api(`/api/gifts/${gift.id}`, { method: "DELETE" });
          this.restoreAfterUndo(s);
          toast(`Removed “${gift.item}”`);
        } catch (e) { toast(`Couldn’t undo: ${e.message}`, { warn: true }); }
      },
    });
    this.from.loadRecent();
    this.to.loadRecent();
    Search.stale = true;
  },

  restoreAfterUndo(s) {
    if (this.editing) return;
    this.tab("add");
    this.setFormState(s);
    $("#item").focus();
  },

  /* ---------------- edit mode */
  enterEdit(g) {
    if (!this.editing) {
      this.draft = this.formState();
      this.returnTo = ["activity", "people", "plan"].includes(this.page) ? this.page : "search";
    }
    this.editing = g;
    this.tab("add");
    this.resetForm(true);
    this.setFormState({
      year: g.year, event: g.event, event_note: g.event_note, item: g.item, notes: g.notes,
      from: g.from, to: g.to.map((t) => ({ person_id: t.person_id, name: t.name, alias: t.name, kind: t.kind })),
    });
    this.showPhoto(g.photo_url);
    if (g.photo_url) $("#more").open = true;
    $("#edit-banner").hidden = false;
    $("#edit-banner").textContent = `Editing gift${g.entered_by ? ` · added by ${g.entered_by}` : ""}`;
    $("#btn-save").textContent = "Save changes";
    $("#btn-clear").hidden = true;
    $("#btn-delete").hidden = false;
    $("#btn-cancel").hidden = false;
  },

  exitEdit(toSearch = true) {
    this.editing = null;
    $("#edit-banner").hidden = true;
    $("#btn-save").textContent = "Save & add another";
    $("#btn-clear").hidden = false;
    $("#btn-delete").hidden = true;
    $("#btn-cancel").hidden = true;
    this.resetForm(true);
    if (this.draft) this.setFormState(this.draft);
    this.draft = null;
    if (toSearch) this.tab(this.returnTo || "search", { focus: false });
    this.returnTo = null;
  },

  /** Load an un-uploaded outbox entry back into the form. */
  editDraft(entry) {
    if (this.editing) this.exitEdit(false);
    this.tab("add");
    const p = entry.payload;
    this.setFormState({ year: p.year, event: p.event, event_note: p.event_note, item: p.item,
      notes: p.notes, from: entry.labels?.from || [], to: entry.labels?.to || [] });
    if (entry.photo) { this.photoBlob = dataUrlToBlob(entry.photo); this.showPhoto(entry.photo); $("#more").open = true; }
  },

  async saveEdit(payload) {
    const g = this.editing;
    payload = { ...payload, version: g.version };
    try {
      await api(`/api/gifts/${g.id}`, { method: "PUT", body: payload });
      if (this.photoBlob) await uploadPhoto(g.id, this.photoBlob);
      else if (this.removePhoto && g.photo_url) await api(`/api/gifts/${g.id}/photo`, { method: "DELETE" });
    } catch (e) {
      if (e.status === 409 && e.data && e.data.conflict === "edit") return this.resolveConflict(e, payload);
      return this.showError(e.retryable ? `${e.message}. Not saved yet — try again.` : e.message);
    }
    toast(`Updated “${payload.item}”`);
    Search.stale = true;
    this.exitEdit();
  },

  /** Someone else saved this gift while it was open here: let the user choose. */
  async resolveConflict(e, payload) {
    const cur = e.data.current;
    const at = new Date(cur.updated_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    const choice = await Ask.open({
      title: e.message.charAt(0).toUpperCase() + e.message.slice(1),
      message: `They saved it ${at}. Your changes are not saved yet.`,
      ok: "Save mine anyway", alt: "Load their version", cancel: "Keep editing",
    });
    if (choice === true) {
      this.editing = { ...this.editing, version: cur.version };
      return this.saveEdit(payload);
    }
    if (choice === "alt") {
      this.enterEdit(cur);
      toast("Loaded their version");
      return;
    }
    this.showError(`${e.message}. Not saved — choose “Save” again to decide.`);
  },

  async deleteEditing() {
    const g = this.editing;
    if (!g || !(await askConfirm(`Delete “${g.item}”? This can’t be undone.`, { ok: "Delete", danger: true }))) return;
    this.setSaving(true);
    try {
      await api(`/api/gifts/${g.id}`, { method: "DELETE" });
    } catch (e) {
      return this.showError(e.message);
    } finally {
      this.setSaving(false);
    }
    toast(`Deleted “${g.item}”`);
    Search.stale = true;
    this.exitEdit();
  },
};

/* ================================================================ search */

const Search = {
  ctrl: null,
  stale: true,
  lastQ: null,
  includeMembers: false,
  back: null,  // {id, name} of the person sheet this search was opened from

  /** Show a search for a person's gifts, with a button back to their sheet. */
  showFor(person, q) {
    Dialog.close();
    $("#q").value = q;
    App.tab("search", { focus: false });
    this.setBack(person);
  },
  setBack(person) {
    this.back = person ? { id: person.id, name: person.name } : null;
    const b = $("#search-back");
    b.hidden = !this.back;
    if (this.back) b.textContent = `‹ Back to ${this.back.name}`;
  },
  init() {
    const run = debounce(() => this.run(), 200);
    $("#search-back").addEventListener("click", () => {
      const back = this.back;
      if (!back) return;
      App.tab("people", { focus: false });
      People.open(back.id);
    });
    $("#q").addEventListener("input", run);
    $("#q").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("#q").blur(); this.run(); } });
    $$("#quick-chips .chip").forEach((c) => c.addEventListener("click", () => {
      const on = c.getAttribute("aria-pressed") !== "true";
      c.setAttribute("aria-pressed", String(on));
      // "This year" and "Last year" are exclusive.
      if (on && c.dataset.token.endsWith("year")) {
        $$("#quick-chips .chip").forEach((o) => {
          if (o !== c && o.dataset.token.endsWith("year")) o.setAttribute("aria-pressed", "false");
        });
      }
      this.run();
    }));
    $("#members-toggle").addEventListener("click", () => {
      this.includeMembers = !this.includeMembers;
      this.run();
    });
  },
  query() {
    const tokens = $$("#quick-chips .chip[aria-pressed=true]").map((c) => c.dataset.token);
    return [$("#q").value.trim(), ...tokens].filter(Boolean).join(" ");
  },
  async run() {
    const q = this.query();
    const key = `${q}|${this.includeMembers}`;
    if (key === this.lastQ && !this.stale) return;
    if (this.ctrl) this.ctrl.abort();
    const ctrl = (this.ctrl = new AbortController());
    try {
      const res = await api(`/api/gifts?q=${encodeURIComponent(q)}&limit=100&include_members=${this.includeMembers}`,
        { signal: ctrl.signal });
      this.lastQ = key;
      if (App.page === "search") {
        const url = q ? `/search?q=${encodeURIComponent(q)}` : "/search";
        if (location.pathname + location.search !== url) history.replaceState(history.state, "", url);
      }
      this.stale = false;
      $("#search-error").hidden = true;
      this.render(res, q);
    } catch (e) {
      if (e.kind === "aborted") return;
      $("#search-error").textContent = e.message;
      $("#search-error").hidden = false;
    }
  },
  summary(res, q) {
    const p = res.parsed;
    const bits = [];
    for (const f of p.from) bits.push(`from ${f.people.length ? f.people.join(" / ") : `“${f.text}” (nobody)`}`);
    for (const t of p.to) bits.push(`to ${t.people.length ? t.people.join(" / ") : `“${t.text}” (nobody)`}`);
    if (p.events.length) bits.push(p.events.join(" or "));
    if (p.years.length) bits.push(p.years.join(" or "));
    if (p.terms.length) bits.push(`matching ${p.terms.map((t) => `“${t}”`).join(" + ")}`);
    const n = res.total === 1 ? "1 gift" : `${res.total} gifts`;
    if (!q) return `Most recent · ${n}`;
    return `${n}${bits.length ? " · " + bits.join(" · ") : ""}${res.total > res.results.length ? ` · showing ${res.results.length}` : ""}`;
  },
  render(res, q) {
    $("#search-summary").textContent = this.summary(res, q);
    const groups = res.parsed.groups || [];
    const tog = $("#members-toggle");
    tog.hidden = groups.length === 0;
    tog.setAttribute("aria-pressed", String(this.includeMembers));
    tog.replaceChildren(h("span", { class: "grp" }, "👥"), " Include members’ own gifts");
    tog.title = `Also show gifts from/to members of ${groups.join(", ")}`;
    const ul = $("#results");
    if (!res.results.length) {
      ul.replaceChildren(h("li", { class: "empty" }, q ? "Nothing found. Try fewer words." : "No gifts yet — add one!"));
      return;
    }
    ul.replaceChildren(...res.results.map((g) => h("li", {}, card(g))));
  },
};

function card(g) {
  const from = g.from.map((f) => [
    icon(f),
    f.alias,
    f.alias.toLowerCase() !== f.name.toLowerCase() ? h("span", { class: "real" }, ` (${f.name})`) : "",
  ]);
  const fromNodes = [];
  from.forEach((f, i) => { if (i) fromNodes.push(", "); fromNodes.push(...f); });
  const when = `${g.event === "Other" ? (g.event_note || "Other") : g.event} ${g.year}`;
  return h("div", { class: "card", role: "button", tabindex: "0",
      onclick: () => App.enterEdit(g), onkeydown: (e) => { if (e.key === "Enter") App.enterEdit(g); } },
    h("div", { class: "body" },
      h("div", { class: "top" }, h("span", { class: "item" }, g.item), h("span", { class: "when" }, when)),
      g.from.length ? h("div", { class: "who" }, "from ", ...fromNodes) : null,
      g.to.length ? h("div", { class: "who" }, "to ", ...g.to.flatMap((t, i) => [i ? ", " : "", icon(t), t.name])) : null,
      g.via_groups && g.via_groups.length
        ? h("div", { class: "via" }, ...g.via_groups.map((n) => h("span", { class: "tag" }, `with ${n}`)))
        : null,
      g.notes ? h("div", { class: "notes" }, g.notes) : null),
    g.photo_url ? h("img", { src: g.photo_url, alt: "", loading: "lazy" }) : null);
}

/* ================================================================ plan */

const Plan = {
  people: [],   // from the server: people/groups with ideas
  picked: [],   // chosen here but without ideas yet
  drafts: {},   // person id -> {text, client_id}: typed but not added
  openGiven: new Set(),
  collapsed: new Set(),  // person ids, remembered on this device
  COLLAPSED: "giftlog.planCollapsed",
  KEY: "giftlog.plan",  // sessionStorage, so a sign-in reload loses nothing typed

  init() {
    try {
      const s = JSON.parse(sessionStorage.getItem(this.KEY) || "{}");
      this.picked = s.picked || [];
      this.drafts = s.drafts || {};
    } catch { /* ignore */ }
    try { this.collapsed = new Set(JSON.parse(localStorage.getItem(this.COLLAPSED) || "[]")); } catch { /* ignore */ }
    $("#plan-pick").addEventListener("click", () => this.pick());
  },

  remember() {
    try { sessionStorage.setItem(this.KEY, JSON.stringify({ picked: this.picked, drafts: this.drafts })); }
    catch { /* storage full: only matters across a reload */ }
  },

  async load() {
    try {
      this.people = await api("/api/ideas");
      this.picked = this.picked.filter((p) => !this.people.some((x) => x.id === p.id));
      this.remember();
      $("#plan-error").hidden = true;
      this.render();
    } catch (e) {
      $("#plan-error").textContent = e.message;
      $("#plan-error").hidden = false;
      this.render();
    }
  },

  setCollapsed(id, on) {
    if (on) this.collapsed.add(id); else this.collapsed.delete(id);
    try { localStorage.setItem(this.COLLAPSED, JSON.stringify([...this.collapsed])); } catch { /* not critical */ }
    this.render();
  },

  /** Newly picked people first (that's where you're about to type). */
  cards() { return [...this.picked.map((p) => ({ ...p, ideas: [] })), ...this.people]; },

  async pick() {
    const p = await pickPerson("Who are you planning for?");
    if (!p) return;
    if (!this.cards().some((c) => c.id === p.id)) {
      this.picked.unshift({ id: p.id, name: p.name, kind: p.kind });
      this.remember();
    }
    this.setCollapsed(p.id, false);  // open and ready to type; also renders
    this.focusInput(p.id);
  },

  input: (id) => $(`#plan-list [data-person="${id}"] .idea-add input`),
  focusInput(id) {
    const el = this.input(id);
    if (!el) return;
    el.focus({ preventScroll: true });
    el.closest(".plan-card").scrollIntoView({ block: "nearest" });
  },

  async add(person, form) {
    const input = $("input", form), btn = $("button", form);
    const item = input.value.trim();
    if (!item) return input.focus();
    if (btn.disabled) return;
    // Same client_id if this exact text is retried, so it's never added twice.
    const draft = this.drafts[person.id] || {};
    const clientId = draft.client_id && draft.sent === item ? draft.client_id : uuid();
    this.drafts[person.id] = { text: item, sent: item, client_id: clientId };
    this.remember();
    btn.disabled = true;
    try {
      await api("/api/ideas", { method: "POST", body: { person_id: person.id, item, client_id: clientId } });
      delete this.drafts[person.id];
      input.value = "";
      this.remember();
      await this.load();
      this.focusInput(person.id);
    } catch (e) {
      toast(`Not added: ${e.message}`, { warn: true });  // the text stays in the field
    } finally {
      btn.disabled = false;
    }
  },

  async toggle(idea, field, btn) {
    const on = !idea[field];
    btn.disabled = true;
    btn.setAttribute("aria-checked", String(on));
    try {
      Object.assign(idea, await api(`/api/ideas/${idea.id}`, { method: "PATCH", body: { [field]: on } }));
    } catch (e) {
      toast(`Not saved: ${e.message}`, { warn: true });
      if (e.status === 404) return this.load();
    }
    this.render();
  },

  async rename(idea) {
    const item = await askText("Edit idea", { value: idea.item, ok: "Save" });
    if (!item || item === idea.item) return;
    try {
      await api(`/api/ideas/${idea.id}`, { method: "PATCH", body: { item } });
      this.load();
    } catch (e) { toast(`Not saved: ${e.message}`, { warn: true }); }
  },

  async remove(person, idea) {
    try {
      await api(`/api/ideas/${idea.id}`, { method: "DELETE" });
    } catch (e) {
      if (e.status !== 404) return toast(`Not removed: ${e.message}`, { warn: true });
    }
    await this.load();
    toast(`Removed “${idea.item}”`, { action: "Undo", ms: 8000, onAction: async () => {
      try {
        await api("/api/ideas", { method: "POST", body: {
          person_id: person.id, item: idea.item, ordered: idea.ordered, wrapped: idea.wrapped } });
        this.load();
      } catch (e) { toast(`Couldn’t undo: ${e.message}`, { warn: true }); }
    } });
  },

  /** Take a person or group off the plan, with all their ideas. */
  async removePerson(p) {
    const open = p.ideas.filter((i) => !i.gift_id).length;
    if (open && !(await askConfirm(
      `Remove ${p.name} from the plan? This deletes ${open === 1 ? "1 idea" : `${open} ideas`} and can’t be undone. Gifts already in the log stay.`,
      { ok: "Remove", danger: true }))) return;
    if (p.ideas.length) {
      const through = Math.max(...p.ideas.map((i) => i.id));
      try { await api(`/api/people/${p.id}/ideas?through_id=${through}`, { method: "DELETE" }); }
      catch (e) { return toast(`Not removed: ${e.message}`, { warn: true }); }
    }
    this.picked = this.picked.filter((x) => x.id !== p.id);
    delete this.drafts[p.id];
    this.remember();
    await this.load();
    toast(`Removed ${p.name} from the plan`);
  },

  /** Ask for the occasion, then add the idea to the gift log. */
  give(person, idea) {
    let event = App.defaultEvent();
    let year = App.defaultYear(event);
    const note = h("input", { class: "input", placeholder: "Occasion (e.g. Easter)", maxlength: 200, autocapitalize: "words" });
    const yearLabel = h("strong", { "aria-live": "polite" }, String(year));
    const step = (n) => () => { year += n; yearLabel.textContent = String(year); };
    const seg = h("div", { class: "seg", role: "radiogroup", "aria-label": "Event" });
    const paint = () => {
      seg.replaceChildren(...["Christmas", "Birthday", "Other"].map((ev) => h("button", {
        type: "button", role: "radio", "aria-checked": String(ev === event),
        onclick: () => { event = ev; paint(); },
      }, ev)));
      note.hidden = event !== "Other";
    };
    paint();
    const err = h("div", { class: "error", role: "alert", hidden: true });
    const ok = h("button", { class: "btn primary" }, "Add to gift log");
    const form = h("form", { class: "give-form", onsubmit: async (e) => {
      e.preventDefault();
      if (ok.disabled) return;
      ok.disabled = true;
      try {
        const r = await api(`/api/ideas/${idea.id}/give`, { method: "POST",
          body: { year, event, event_note: event === "Other" ? note.value.trim() : "" } });
        Dialog.close();
        Search.stale = true;
        await this.load();
        const dup = r.possible_duplicates.length ? " — looks like it was already logged" : "";
        toast(`Added “${idea.item}” to the gift log${dup}`, { action: "Undo", ms: 8000, warn: !!dup, onAction: async () => {
          try { await api(`/api/gifts/${r.gift_id}`, { method: "DELETE" }); this.load(); }
          catch (e2) { toast(`Couldn’t undo: ${e2.message}`, { warn: true }); }
        } });
      } catch (e2) {
        err.textContent = `Not added: ${e2.message}`;
        err.hidden = false;
      } finally { ok.disabled = false; }
    } },
      h("p", {}, h("strong", {}, idea.item), " to ", icon(person), person.name),
      seg,
      h("div", { class: "year-stepper", role: "group", "aria-label": "Year" },
        h("button", { type: "button", class: "icon-btn", "aria-label": "Previous year", onclick: step(-1) }, "−"),
        yearLabel,
        h("button", { type: "button", class: "icon-btn", "aria-label": "Next year", onclick: step(1) }, "+")),
      note, err, ok);
    Dialog.open(sheet("Give", form));
  },

  async openGift(idea) {
    try { App.enterEdit(await api(`/api/gifts/${idea.gift_id}`)); }
    catch (e) { toast(e.message, { warn: true }); this.load(); }
  },

  check(idea, field, label) {
    const btn = h("button", { type: "button", class: "idea-check", role: "checkbox",
      "aria-checked": String(idea[field]), "aria-label": `${label}: ${idea.item}`,
      onclick: () => this.toggle(idea, field, btn) }, h("span", { class: "box", "aria-hidden": "true" }), label);
    return btn;
  },

  card(p) {
    const open = p.ideas.filter((i) => !i.gift_id);
    const given = p.ideas.filter((i) => i.gift_id);
    const count = (f) => open.filter((i) => i[f]).length;
    const progress = open.length
      ? `${count("ordered")}/${open.length} ordered · ${count("wrapped")}/${open.length} wrapped`
      : given.length ? `${given.length} given` : "";
    const closed = this.collapsed.has(p.id);
    const head = h("h3", {}, h("button", { type: "button", class: "plan-top", "aria-expanded": String(!closed),
      onclick: () => {
        this.setCollapsed(p.id, !closed);
        $(`#plan-list [data-person="${p.id}"] .plan-top`).focus({ preventScroll: true });
      } },
      h("span", { class: "plan-name" }, icon(p), p.name), h("span", { class: "muted small" }, progress)));
    // Red: something still to order. Yellow: all ordered. Green: all ordered and wrapped.
    // Given ideas don't count; a card with no open ideas stays plain.
    const status = !open.length ? "" : count("ordered") < open.length ? "todo"
      : count("wrapped") < open.length ? "ordered" : "done";
    const attrs = { class: "plan-card", "data-person": p.id, "data-status": status, "aria-label": p.name };
    if (closed) return h("section", attrs, head);
    const input = h("input", { class: "input grow", placeholder: "Add an idea", "aria-label": `Add an idea for ${p.name}`,
      maxlength: 500, autocapitalize: "sentences", autocomplete: "off", enterkeyhint: "done",
      value: (this.drafts[p.id] || {}).text || "",
      oninput: () => { this.drafts[p.id] = { ...this.drafts[p.id], text: input.value }; this.remember(); } });
    const form = h("form", { class: "idea-add", onsubmit: (e) => { e.preventDefault(); this.add(p, form); } },
      input, h("button", { class: "btn secondary" }, "Add"));
    const details = given.length ? h("details", { class: "plan-given", open: this.openGiven.has(p.id),
      ontoggle: () => { details.open ? this.openGiven.add(p.id) : this.openGiven.delete(p.id); } },
      h("summary", {}, `Given (${given.length})`),
      ...given.map((i) => h("button", { type: "button", class: "given-row", onclick: () => this.openGift(i) },
        h("span", {}, `✓ ${i.item}`), h("span", { class: "muted small" }, Activity.occasion(i.gift))))) : null;
    return h("section", attrs, head,
      ...open.map((i) => h("div", { class: "idea" },
        h("div", { class: "idea-top" },
          h("button", { type: "button", class: "idea-item", title: "Edit", onclick: () => this.rename(i) }, i.item),
          h("button", { type: "button", class: "idea-x", "aria-label": `Remove ${i.item}`, onclick: () => this.remove(p, i) }, "×")),
        h("div", { class: "idea-actions" },
          this.check(i, "ordered", "Ordered"), this.check(i, "wrapped", "Wrapped"),
          h("button", { type: "button", class: "idea-give", "aria-label": `Give: ${i.item}`, onclick: () => this.give(p, i) }, "Give")))),
      form, details,
      h("button", { type: "button", class: "link-btn plan-remove", onclick: () => this.removePerson(p) }, "Remove from plan"));
  },

  render() {
    // Rebuilding the list would drop the cursor from a half-typed idea.
    const active = document.activeElement;
    const typing = active && active.matches(".idea-add input")
      ? { id: active.closest(".plan-card").dataset.person, at: active.selectionStart } : null;
    const cards = this.cards();
    $("#plan-list").replaceChildren(...(cards.length ? cards.map((p) => this.card(p))
      : [h("p", { class: "empty" }, "No ideas yet. Pick a person or group to start a list.")]));
    const el = typing && this.input(typing.id);
    if (el) { el.focus({ preventScroll: true }); el.setSelectionRange(typing.at, typing.at); }
  },
};

/* ================================================================ activity */

const Activity = {
  items: [],
  next: null,
  expanded: new Set(),  // ids of collapsed runs the user opened
  VERB: {
    add: "added", edit: "edited", delete: "removed",
    photo_add: "added a photo to", photo_remove: "removed the photo from",
  },
  FIELD: { item: "Item", year: "Year", event: "Event", event_note: "Occasion", notes: "Notes", from: "From", to: "To" },

  init() {
    $("#activity-more").addEventListener("click", () => this.load(true));
  },

  async load(more = false) {
    const btn = $("#activity-more");
    btn.disabled = true;
    try {
      const res = await api(`/api/activity?limit=100${more && this.next ? `&before=${this.next}` : ""}`);
      this.items = more ? [...this.items, ...res.items] : res.items;
      this.next = res.next_before;
      $("#activity-error").hidden = true;
      this.render();
    } catch (e) {
      $("#activity-error").textContent = e.message;
      $("#activity-error").hidden = false;
    } finally {
      btn.disabled = false;
    }
  },

  who: (a) => a.user || "Someone",
  dayKey: (iso) => new Date(iso).toDateString(),
  dayLabel(iso) {
    const d = new Date(iso), today = new Date(), y = new Date();
    y.setDate(today.getDate() - 1);
    if (d.toDateString() === today.toDateString()) return "Today";
    if (d.toDateString() === y.toDateString()) return "Yesterday";
    return d.toLocaleDateString([], { weekday: "short", year: "numeric", month: "short", day: "numeric" });
  },
  time: (iso) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),

  occasion(g) {
    return `${g.event === "Other" ? (g.event_note || "Other") : g.event} ${g.year}`;
  },

  /** [main line nodes, sub line text] for one entry. */
  describe(a) {
    const d = a.data || {};
    if (a.entity === "gift") {
      const g = d.gift || {};
      const main = [`${this.who(a)} ${this.VERB[a.action] || a.action} `, h("strong", {}, g.item || "a gift")];
      let sub;
      if (a.action === "edit") {
        const ch = d.changes || [];
        sub = ch.length
          ? ch.map((c) => {
              const label = this.FIELD[c.field] || c.field;
              if (c.added || c.removed) {
                return `${label}: ${[...(c.added || []).map((x) => `+${x}`), ...(c.removed || []).map((x) => `−${x}`)].join(" ")}`;
              }
              if (c.field === "notes") return "Notes changed";
              return `${label}: “${c.from ?? ""}” → “${c.to ?? ""}”`;
            }).join(" · ")
          : "Details weren’t recorded for this edit";
      } else {
        const bits = [];
        if ((g.from || []).length) bits.push(`from ${g.from.join(", ")}`);
        if ((g.to || []).length) bits.push(`to ${g.to.join(", ")}`);
        bits.push(this.occasion(g));
        sub = bits.join(" · ");
      }
      return [main, sub];
    }
    const p = d.person || {};
    const name = h("strong", {}, p.name || "someone");
    const who = this.who(a);
    const kindWord = p.kind === "group" ? "group" : "person";
    switch (a.action) {
      case "add": return [[`${who} added ${kindWord} `, name], null];
      case "rename": return [[`${who} renamed “${d.old}” to `, name], "The old name is kept as an alias"];
      case "kind": return [[`${who} made `, name, ` a ${kindWord}`], null];
      case "notes": return [[`${who} edited notes for `, name], null];
      case "delete": return [[`${who} removed ${kindWord} `, name], null];
      case "merge": return [[`${who} merged “${(d.source || {}).name}” into `, name], "Its gifts and aliases moved over"];
      case "alias_add": return [[`${who} added alias “${d.alias}” to `, name], null];
      case "alias_remove": return [[`${who} removed alias “${d.alias}” from `, name], null];
      case "member_add": return [[`${who} added ${d.member} to `, name], null];
      case "member_remove": return [[`${who} removed ${d.member} from `, name], null];
      default: return [[`${who} changed `, name], a.action];
    }
  },

  icon(a) {
    const glyph = a.entity === "person" ? "👤"
      : { add: "+", edit: "✎", delete: "×", photo_add: "📷", photo_remove: "📷" }[a.action] || "•";
    return h("span", { class: `act-icon${a.action === "delete" ? " delete" : ""}`, "aria-hidden": "true" }, glyph);
  },

  async open(a) {
    try {
      if (a.entity === "gift") App.enterEdit(await api(`/api/gifts/${a.gift_id}`));
      else { App.tab("people", { focus: false }); People.open(a.person_id); }
    } catch (e) {
      toast(e.status === 404 ? "That’s been removed since" : e.message, { warn: true });
    }
  },

  row(a) {
    const [main, sub] = this.describe(a);
    const gone = !a.exists;
    return h("button", {
      type: "button", class: "act-row", disabled: gone || null,
      title: gone ? "No longer exists" : null, onclick: () => this.open(a),
    },
      this.icon(a),
      h("span", { class: "act-main" }, ...[main].flat(), sub ? h("div", { class: "act-sub" }, sub) : null,
        gone && a.action !== "delete" ? h("div", { class: "act-sub" }, "(since removed)") : null),
      h("span", { class: "act-time" }, this.time(a.at)));
  },

  /** Consecutive gift adds/removals by one person close together (an import,
   *  or a pile of presents entered in one go) collapse into one row. */
  runs(items) {
    const out = [];
    for (const a of items) {
      const last = out[out.length - 1];
      const same = last && last.length && a.entity === "gift" && ["add", "delete"].includes(a.action) &&
        last[0].entity === "gift" && last[0].action === a.action && last[0].user === a.user &&
        this.dayKey(last[0].at) === this.dayKey(a.at) &&
        Math.abs(new Date(last[last.length - 1].at) - new Date(a.at)) <= 15 * 60 * 1000;
      if (same) last.push(a); else out.push([a]);
    }
    return out;
  },

  render() {
    const list = $("#activity-list");
    if (!this.items.length) {
      list.replaceChildren(h("p", { class: "empty" }, "Nothing yet. Changes show up here as they happen."));
      $("#activity-more").hidden = true;
      return;
    }
    const nodes = [];
    let day = null;
    for (const run of this.runs(this.items)) {
      const first = run[0];
      if (this.dayKey(first.at) !== day) {
        day = this.dayKey(first.at);
        nodes.push(h("h3", { class: "act-day" }, this.dayLabel(first.at)));
      }
      if (run.length < 4) { nodes.push(...run.map((a) => this.row(a))); continue; }
      const open = this.expanded.has(first.id);
      const verb = first.action === "add" ? "added" : "removed";
      nodes.push(h("button", {
        type: "button", class: "act-row", "aria-expanded": String(open),
        onclick: () => { open ? this.expanded.delete(first.id) : this.expanded.add(first.id); this.render(); },
      },
        h("span", { class: `act-icon${first.action === "delete" ? " delete" : ""}`, "aria-hidden": "true" }, run.length > 99 ? "99+" : String(run.length)),
        h("span", { class: "act-main" }, `${this.who(first)} ${verb} `, h("strong", {}, `${run.length} gifts`),
          h("div", { class: "act-sub" }, open ? "Tap to collapse" : `${run.slice(0, 3).map((a) => (a.data.gift || {}).item).join(", ")}, … · tap to show all`)),
        h("span", { class: "act-time" }, this.time(first.at))));
      if (open) nodes.push(h("div", { class: "act-run" }, ...run.map((a) => this.row(a))));
    }
    list.replaceChildren(h("div", { class: "act-list" }, ...nodes));
    $("#activity-more").hidden = !this.next;
  },
};

/* ================================================================ people */

const People = {
  list: [],  // from the server, most frequent/recent first
  sort: localStorage.getItem("giftlog.peopleSort") || "frequent",
  init() {
    $("#people-filter").addEventListener("input", () => this.render());
    $$("#people-sort .chip").forEach((c) => c.addEventListener("click", () => {
      this.sort = c.dataset.sort;
      localStorage.setItem("giftlog.peopleSort", this.sort);
      this.render();
    }));
    $("#btn-add-person").onclick = () => this.addPerson("person");
    $("#btn-add-group").onclick = () => this.addPerson("group");
    $("#btn-backup").onclick = async (e) => {
      e.target.disabled = true;
      try {
        const r = await api("/api/backup", { method: "POST", timeout: 60000 });
        toast("Backup saved");
        this.showBackups(r);
      } catch (err) { toast(err.message, { warn: true }); }
      finally { e.target.disabled = false; }
    };
  },
  async load() {
    try { this.list = await api("/api/people"); this.render(); }
    catch (e) { $("#people-list").replaceChildren(h("li", { class: "error" }, e.message)); }
    api("/api/backups").then((b) => this.showBackups(b)).catch(() => {});
  },
  /** "Last nightly backup: … · Last manual backup: …" under the backup button. */
  showBackups(b) {
    const when = (list) => list && list.length
      ? new Date(list[0].created).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })
      : "none yet";
    $("#backup-info").textContent =
      `Last nightly backup: ${when(b.auto)} · Last manual backup: ${when(b.manual)} (${(b.manual || []).length} kept)`;
  },
  render() {
    $$("#people-sort .chip").forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.sort === this.sort)));
    const q = $("#people-filter").value.trim().toLowerCase();
    let rows = this.list.filter((p) => !q || p.name.toLowerCase().includes(q) ||
      p.aliases.some((a) => a.alias.toLowerCase().includes(q)));
    if (this.sort === "az") {
      rows = [...rows].sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
    }
    $("#people-list").replaceChildren(...(rows.length ? rows.map((p) => {
      const sub = [];
      if (p.aliases.length) sub.push("aka " + p.aliases.map((a) => a.alias).join(", "));
      if (isGroup(p)) sub.push(p.members.length ? p.members.map((m) => m.name).join(", ") : "no members");
      return h("li", {},
        h("button", { type: "button", onclick: () => this.open(p.id) },
          h("span", {}, h("div", { class: "name" }, icon(p), p.name),
            sub.length ? h("div", { class: "aka" }, sub.join(" · ")) : null),
          h("span", { class: "count" }, `${p.gifts_from} from · ${p.gifts_to} to`)));
    }) : [h("li", { class: "empty" }, this.list.length ? "No match" : "No people yet")]));
  },
  async addPerson(kind) {
    const name = await askText(kind === "group" ? "New group" : "New person", {
      placeholder: kind === "group" ? "e.g. The Smiths" : "Name", ok: "Create" });
    if (!name) return;
    try {
      const p = await api("/api/people", { method: "POST", body: { name, kind } });
      await this.load();
      this.open(p.id);
    } catch (e) { toast(e.message, { warn: true }); }
  },
  async open(id) {
    let p;
    try { p = await api(`/api/people/${id}`); }
    catch (e) { return toast(e.message, { warn: true }); }
    const group = isGroup(p);
    const noun = group ? "group" : "person";
    const err = h("div", { class: "error", hidden: true });
    const fail = (e) => { err.textContent = e.message; err.hidden = false; };
    const refresh = async () => {
      await this.load(); App.from.cache.clear(); App.to.cache.clear(); Search.stale = true; this.open(id);
    };
    const call = async (path, opts, after) => {
      try { await api(path, opts); await refresh(); if (after) toast(after); } catch (e) { fail(e); }
    };

    const name = h("input", { class: "input grow", value: p.name, autocapitalize: "words" });
    const notes = h("textarea", { class: "input", rows: 2, placeholder: "Notes" }, p.notes);
    const aliasIn = h("input", { class: "input grow", placeholder: group ? "e.g. The Smith family" : "e.g. Nana",
      autocapitalize: "words" });

    // Group: editable member list. Person: the groups they're in.
    const membership = group
      ? h("section", {},
          h("h3", {}, `Members · ${p.members.length}`),
          h("div", { class: "chips" }, ...p.members.map((m) =>
            h("button", { type: "button", class: "chip selected", "aria-label": `Remove ${m.name}`, onclick: async () => {
              if (await askConfirm(`Remove ${m.name} from ${p.name}? Their gifts aren’t affected.`, { ok: "Remove" })) {
                call(`/api/people/${id}/members/${m.id}`, { method: "DELETE" });
              }
            } }, m.name, h("span", { class: "x" }, "×")))),
          h("button", { type: "button", class: "btn secondary", onclick: async () => {
            const m = await pickPerson(`Add to ${p.name}…`, { kind: "person", exclude: p.members.map((x) => x.id) });
            if (!m) return this.open(id);
            call(`/api/people/${id}/members`, { method: "POST", body: { person_id: m.id } });
          } }, "+ Add member"),
          h("p", { class: "muted small" }, "Members are optional. Gifts to or from the group stay with the group; searching a member also shows them."))
      : h("section", {},
          h("h3", {}, "Groups"),
          p.groups.length
            ? h("div", { class: "chips" }, ...p.groups.map((g) =>
                h("button", { type: "button", class: "chip", onclick: () => this.open(g.id) },
                  h("span", { class: "grp" }, "👥"), g.name)))
            : h("p", { class: "muted small" }, "Not in any group."),
          h("button", { type: "button", class: "btn secondary", onclick: async () => {
            const g = await pickPerson(`Add ${p.name} to a group…`, { kind: "group", exclude: p.groups.map((x) => x.id) });
            if (!g) return this.open(id);
            call(`/api/people/${g.id}/members`, { method: "POST", body: { person_id: id } });
          } }, "+ Add to a group"));

    const convertWarning = group
      ? (p.members.length ? ` Its ${p.members.length} member link(s) will be removed.` : "")
      : (p.groups.length ? ` They’ll be removed from ${p.groups.map((g) => g.name).join(", ")}.` : "");

    const body = sheet(h("span", {}, icon(p), p.name),
      err,
      h("section", {},
        h("h3", {}, "Name"),
        h("div", { class: "row" }, name,
          h("button", { type: "button", class: "btn secondary", onclick: () =>
            call(`/api/people/${id}`, { method: "PATCH", body: { name: name.value } }) }, "Rename")),
        h("p", { class: "muted small" }, "The old name is kept as an alias.")),
      h("section", {},
        h("h3", {}, "Also known as"),
        h("div", { class: "chips" }, ...p.aliases.filter((a) => !a.is_name).map((a) =>
          h("button", { type: "button", class: "chip selected", onclick: async () => {
            if (!(await askConfirm(`Remove alias “${a.alias}”?${a.uses ? ` Its ${a.uses} gift(s) will show as from ${p.name}.` : ""}`, { ok: "Remove" }))) return;
            call(`/api/aliases/${a.id}`, { method: "DELETE" });
          } }, a.alias, a.uses ? h("span", { class: "sub" }, String(a.uses)) : null, h("span", { class: "x" }, "×")))),
        h("form", { class: "row", onsubmit: (e) => {
          e.preventDefault();
          if (!aliasIn.value.trim()) return;
          call(`/api/people/${id}/aliases`, { method: "POST", body: { alias: aliasIn.value } });
        } }, aliasIn, h("button", { class: "btn secondary" }, "Add alias"))),
      membership,
      h("section", {},
        h("h3", {}, "Notes"), notes,
        h("button", { type: "button", class: "btn secondary", style: "margin-top:8px", onclick: async () => {
          try { await api(`/api/people/${id}`, { method: "PATCH", body: { notes: notes.value } }); toast("Notes saved"); }
          catch (e) { fail(e); }
        } }, "Save notes")),
      h("section", {},
        h("h3", {}, `Gifts · ${p.gifts_from} from · ${p.gifts_to} to`),
        h("div", { class: "row" },
          h("button", { type: "button", class: "btn secondary", onclick: () => {
            Search.showFor(p, `from ${p.name}`);
          } }, "Gifts from"),
          h("button", { type: "button", class: "btn secondary", onclick: () => {
            Search.showFor(p, `to ${p.name}`);
          } }, "Gifts to"))),
      h("section", {},
        h("h3", {}, "Merge"),
        h("p", { class: "muted small" }, `Same ${noun} entered twice? Merge them into ${p.name}: their names become aliases and all their gifts move here.`),
        h("button", { type: "button", class: "btn secondary", onclick: async () => {
          const src = await pickPerson(`Merge into ${p.name}…`, { exclude: [id], kind: p.kind });
          if (!src) return this.open(id);
          if (!(await askConfirm(`Merge “${src.name}” into “${p.name}”? ${src.name} will be removed and all their gifts and aliases moved to ${p.name}.`, { ok: "Merge" }))) return this.open(id);
          try { await api(`/api/people/${id}/merge`, { method: "POST", body: { source_id: src.id } }); await refresh(); toast(`Merged ${src.name} into ${p.name}`); }
          catch (e) { await this.open(id); toast(e.message, { warn: true }); }
        } }, `Merge another ${noun} into this one…`)),
      h("section", {},
        h("h3", {}, "Person or group"),
        h("button", { type: "button", class: "btn secondary", onclick: async () => {
          const to = group ? "person" : "group";
          if (!(await askConfirm(`Convert ${p.name} to a ${to}?${convertWarning} Gifts stay as they are.`, { ok: "Convert" }))) return;
          call(`/api/people/${id}`, { method: "PATCH", body: { kind: to } }, `${p.name} is now a ${to}`);
        } }, group ? "Convert to a person" : "Convert to a group")),
      !p.gifts_from && !p.gifts_to ? h("section", {},
        h("button", { type: "button", class: "btn danger", onclick: async () => {
          if (!(await askConfirm(`Delete ${p.name}?`, { ok: "Delete", danger: true }))) return;
          try { await api(`/api/people/${id}`, { method: "DELETE" }); Dialog.close(); this.load(); } catch (e) { fail(e); }
        } }, `Delete ${noun}`)) : null);
    Dialog.open(body);
  },
};

App.init();
