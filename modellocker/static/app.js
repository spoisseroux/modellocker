// Tabs and copy buttons. No framework; the pages work without it.
document.addEventListener("click", (e) => {
  const tab = e.target.closest("[data-tab]");
  if (tab) {
    const group = tab.closest("[data-tabs]");
    group.querySelectorAll("[data-tab]").forEach((b) => {
      b.classList.toggle("on", b === tab);
      if (b.hasAttribute("role")) { b.setAttribute("aria-selected", b === tab ? "true" : "false"); b.tabIndex = b === tab ? 0 : -1; }
    });
    group.querySelectorAll("[data-pane]").forEach((p) => p.classList.toggle("on", p.dataset.pane === tab.dataset.tab));
    try { localStorage.setItem("ail-tab-" + group.dataset.tabs, tab.dataset.tab); } catch (_) {}
  }
  const copy = e.target.closest("[data-copy]");
  if (copy) {
    const code = copy.parentElement.querySelector("code");
    ml.copyText(code.innerText).then(() => {
      if (copy.classList.contains("done")) return;
      copy.classList.add("done");
      ml.swap(copy, ml.TICK + "Copied", true);
      setTimeout(() => { ml.swap(copy, "Copy"); copy.classList.remove("done"); }, 1500);
    });
  }
});
document.querySelectorAll("[data-tabs]").forEach((group) => {
  let want = null;
  try { want = localStorage.getItem("ail-tab-" + group.dataset.tabs); } catch (_) {}
  const btn = want && group.querySelector(`[data-tab="${want}"]`);
  if (btn) btn.click();
});

// Forms that need a yes first: data-confirm (title), data-confirm-body, data-confirm-ok, data-confirm-danger.
(() => {
  const dlg = document.getElementById("confirm");
  if (!dlg) return;
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (!form.matches("[data-confirm]") || form.dataset.confirmed) return;
    e.preventDefault();
    dlg.querySelector("[data-title]").textContent = form.dataset.confirm;
    dlg.querySelector("[data-body]").textContent = form.dataset.confirmBody || "";
    const ok = dlg.querySelector("[data-ok]");
    ok.textContent = form.dataset.confirmOk || "OK";
    dlg.querySelector('[value="cancel"]').textContent = form.dataset.confirmCancel || "Cancel";
    ok.classList.toggle("danger", "confirmDanger" in form.dataset);
    const cancelFirst = "confirmDanger" in form.dataset || "confirmCancelDefault" in form.dataset;
    dlg.onclose = () => {
      if (dlg.returnValue === "ok") { form.dataset.confirmed = "1"; form.requestSubmit(); }
      else form.dispatchEvent(new Event("confirm-cancel"));
    };
    dlg.returnValue = "";
    dlg.showModal();
    // A destructive yes is never the default: Enter on a danger dialog cancels.
    // Turning on something that acts by itself defaults to Cancel too.
    (cancelFirst ? dlg.querySelector('[value="cancel"]') : ok).focus();
  }, true);
})();

// Machine form: picking a known card fills its memory; add and remove GPU rows; shared-memory machines hide them.
document.querySelectorAll("[data-machine-form]").forEach((form) => {
  const rows = form.querySelector("[data-gpu-rows]");
  const known = {};
  document.querySelectorAll("#known-gpus option").forEach((o) => { known[o.value.toLowerCase()] = parseFloat(o.dataset.gb) || 0; });
  form.addEventListener("change", (e) => {
    if (e.target.matches("[data-gpu-name]")) {
      const gb = known[e.target.value.trim().toLowerCase()];
      const mem = e.target.closest(".gpu-row").querySelector("[data-gpu-vram]");
      if (gb && mem && !mem.value) mem.value = gb;
      if (gb === 0) {                       // a shared-memory chip (Apple M-series and the like)
        const box = form.querySelector("[data-unified]");
        box.checked = true; form.classList.add("is-unified");
      }
    }
    if (e.target.matches("[data-unified]")) form.classList.toggle("is-unified", e.target.checked);
  });
  form.addEventListener("click", (e) => {
    if (e.target.closest("[data-gpu-add]")) {
      const row = rows.lastElementChild.cloneNode(true);
      row.querySelectorAll("input").forEach((i) => { i.value = ""; });
      rows.appendChild(row);
      row.querySelector("input").focus();
    }
    const rm = e.target.closest("[data-gpu-remove]");
    if (rm) {
      const row = rm.closest(".gpu-row");
      if (rows.children.length > 1) row.remove(); else row.querySelectorAll("input").forEach((i) => { i.value = ""; });
    }
  });
});

// Starter list: running total, quick picks.
document.querySelectorAll("[data-starter]").forEach((form) => {
  const boxes = [...form.querySelectorAll("input[name=source]:not(:disabled)")];
  const sum = form.querySelector("[data-sum]"), go = form.querySelector("[data-go]");
  const update = () => {
    const on = boxes.filter((b) => b.checked);
    const gb = on.reduce((t, b) => t + parseFloat(b.dataset.gb || 0), 0);
    sum.textContent = on.length ? `${on.length} model${on.length > 1 ? "s" : ""}, ${gb.toFixed(1)} GB` : "Nothing ticked";
    go.disabled = !on.length;
    go.textContent = on.length ? `Download ${on.length}` : "Download";
  };
  form.addEventListener("change", update);
  form.addEventListener("click", (e) => {
    const pick = e.target.closest("[data-pick]");
    if (!pick) return;
    boxes.forEach((b) => { b.checked = pick.dataset.pick === "gpu" && b.dataset.level === "gpu"; });
    update();
  });
  update();
});

// Accent: this browser's choice, on the Settings page. Picking the server's default forgets the choice, so a later
// change of the default reaches this browser again. "custom" is any hue: its colours are worked out here once (OKLCH,
// lightness fixed so text on it and links in it pass WCAG AA at every hue) and saved, so the page head can apply them
// before anything is drawn.
const accentHex = (L, C, h) => {
  const lin = (c) => { const r = Math.cos(h * Math.PI / 180) * c, b = Math.sin(h * Math.PI / 180) * c;
    const l = (L + .3963377774 * r + .2158037573 * b) ** 3, m = (L - .1055613458 * r - .0638541728 * b) ** 3,
      s = (L - .0894841775 * r - 1.291485548 * b) ** 3;
    return [4.0767416621 * l - 3.3077115913 * m + .2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - .3413193965 * s,
      -.0041960863 * l - .7034186147 * m + 1.707614701 * s]; };
  let lo = 0, hi = C;                                    // largest chroma that stays inside sRGB
  for (let i = 0; i < 24; i++) { const mid = (lo + hi) / 2; lin(mid).every((x) => x >= -1e-6 && x <= 1 + 1e-6) ? lo = mid : hi = mid; }
  return "#" + lin(lo).map((x) => { x = Math.min(1, Math.max(0, x));
    x = x <= .0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - .055; return Math.round(x * 255).toString(16).padStart(2, "0"); }).join("");
};
const customAccent = (h) => ({ "--al": accentHex(.48, .16, h), "--al-ink": "#ffffff", "--al-soft": accentHex(.95, .03, h),
  "--ad": accentHex(.80, .11, h), "--ad-ink": "#16171a", "--ad-soft": accentHex(.27, .045, h) });
document.querySelectorAll("[data-accent-switch]").forEach((group) => {
  const root = document.documentElement, pop = document.getElementById("accent-hue");
  const picker = pop && pop.querySelector("hsl-color-picker");
  const clearCustom = () => { for (const k of Object.keys(customAccent(0))) root.style.removeProperty(k); };
  const setHue = (h) => {
    const c = customAccent(h);
    for (const k in c) root.style.setProperty(k, c[k]);
    root.dataset.accent = "custom";
    try { localStorage.setItem("ml-accent", "custom"); localStorage.setItem("ml-accent-hue", String(Math.round(h)));
      localStorage.setItem("ml-accent-custom", JSON.stringify(c)); } catch (_) {}
    group.style.setProperty("--custom-now", c["--al"]);
  };
  const savedHue = () => { try { const h = parseFloat(localStorage.getItem("ml-accent-hue")); return isNaN(h) ? 265 : h; } catch (_) { return 265; } };
  const show = () => {
    group.querySelectorAll("button").forEach((b) => {
      const on = b.dataset.accentSet === root.dataset.accent;
      b.setAttribute("aria-pressed", String(on)); b.setAttribute("aria-checked", String(on));
    });
    if (pop) pop.hidden = root.dataset.accent !== "custom";
  };
  group.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-accent-set]");
    if (!b) return;
    const v = b.dataset.accentSet;
    root.classList.add("accent-anim"); clearTimeout(group._anim);
    group._anim = setTimeout(() => root.classList.remove("accent-anim"), 450);
    if (v === "custom") {
      setHue(savedHue());
      if (picker) picker.color = { h: savedHue(), s: 100, l: 50 };
    } else {
      clearCustom(); root.dataset.accent = v;
      try { v === root.dataset.accentDefault ? localStorage.removeItem("ml-accent") : localStorage.setItem("ml-accent", v); } catch (_) {}
    }
    show();
    if (v === "custom" && picker) picker.shadowRoot?.querySelector('[part="hue"]')?.focus();
  });
  if (picker) {
    customElements.whenDefined("hsl-color-picker").then(() => requestAnimationFrame(() =>
      picker.shadowRoot?.querySelectorAll('[role="slider"]').forEach((s) => s.setAttribute("aria-label", "Accent hue"))));
    picker.color = { h: savedHue(), s: 100, l: 50 };
    picker.addEventListener("color-changed", (e) => { if (root.dataset.accent === "custom") setHue(e.detail.value.h); });
  }
  show();
});

// Appearance: Auto follows the system; Light or Dark is saved in this browser.
document.querySelectorAll("[data-theme-switch]").forEach((group) => {
  const root = document.documentElement;
  const show = () => {
    const now = root.dataset.theme || "auto";
    group.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.set === now)));
  };
  group.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-set]");
    if (!b) return;
    const v = b.dataset.set;
    if (v === "auto") delete root.dataset.theme; else root.dataset.theme = v;
    try { v === "auto" ? localStorage.removeItem("ml-theme") : localStorage.setItem("ml-theme", v); } catch (_) {}
    const dark = v === "dark" || (v === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
    document.querySelectorAll('meta[name="theme-color"]').forEach((m) => m.setAttribute("content", dark ? "#1a1b1d" : "#ffffff"));
    show();
  });
  show();
});

// Actions without a page load. A form with data-inline posts in the background and removes its [data-row];
// any other form that comes back to the same page keeps the scroll position. Without JS both still work.
document.addEventListener("submit", (e) => {
  const form = e.target;
  if (e.defaultPrevented || (form.method || "get").toLowerCase() !== "post") return;
  if (!form.matches("[data-inline]")) {
    try { sessionStorage.setItem("ml-scroll", JSON.stringify({ path: location.pathname + location.search, y: scrollY })); } catch (_) {}
    return;
  }
  e.preventDefault();
  const row = form.closest("[data-row]");
  form.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  fetch(form.action, { method: "POST", body: new FormData(form), redirect: "manual" })
    .then((r) => {
      if (r.type !== "opaqueredirect" && !r.ok) throw new Error(r.status);
      if (!row) return location.reload();
      row.classList.add("leaving");
      if (form.dataset.done) ml.toast(form.dataset.done);
      const badge = document.querySelector('nav a[href="' + location.pathname + '"] .count');
      if (badge) { const n = parseInt(badge.textContent, 10) - 1; if (n > 0) badge.textContent = n; else badge.remove(); }
      setTimeout(() => {
        const list = row.parentElement;
        row.remove();
        if (list && !list.querySelector("[data-row]")) location.reload();   // last one: show the empty state
      }, 180);
    })
    .catch(() => form.submit());
});
(() => {
  try {
    const saved = JSON.parse(sessionStorage.getItem("ml-scroll") || "null");
    sessionStorage.removeItem("ml-scroll");
    if (saved && saved.path === location.pathname + location.search) scrollTo(0, saved.y);
  } catch (_) {}
})();

// Watch / unwatch a publisher in place (the label swaps through a blur, a toast confirms).
document.addEventListener("submit", (e) => {
  const form = e.target;
  if (e.defaultPrevented || !form.matches("[data-inline-toggle]")) return;
  e.preventDefault();
  const b = form.querySelector("button"), on = form.querySelector('[name="on"]');
  const org = form.querySelector('[name="org"]').value;
  b.disabled = true;
  fetch(form.action, { method: "POST", body: new FormData(form), redirect: "manual" }).then((r) => {
    if (r.type !== "opaqueredirect" && !r.ok) throw new Error(r.status);
    const now = on.value === "1";
    on.value = now ? "0" : "1";
    ml.swap(b, (now ? "Watching " : "Watch ") + org);
    b.classList.toggle("on", now);
    b.disabled = false;
    ml.toast(now ? "Watching " + org + ": new models show under Watching" : "Stopped watching " + org);
  }).catch(() => form.submit());
});

// ---- Motion helpers. Everything here is decoration: with reduced motion it still works, just without movement.
const ml = window.ml = {
  calm: matchMedia("(prefers-reduced-motion: reduce)").matches,
  TICK: '<svg class="tick" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-6.5"/></svg>',
  // swap an element's text (or html) through a short blur
  swap(el, content, html) {
    const set = () => { if (html) el.innerHTML = content; else el.textContent = content; };
    if (ml.calm) return set();
    el.classList.remove("swap-in"); el.classList.add("swap-out");
    setTimeout(() => { set(); el.classList.remove("swap-out"); void el.offsetWidth; el.classList.add("swap-in"); }, 110);
  },
  // a toast that arrives with a spring and leaves faster than it came
  toast(text, bad) {
    const box = document.getElementById("toasts");
    if (!box) return;
    const t = document.createElement("div");
    t.className = "toast" + (bad ? " bad" : "");
    t.innerHTML = bad ? "" : ml.TICK;
    t.append(text);
    box.append(t);
    setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), ml.calm ? 0 : 170); }, 2600);
  },
  // navigator.clipboard only exists on https and localhost; over plain http (http://nas:8770) fall back to a selection
  copyText(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
    return new Promise((ok, fail) => {
      const ta = document.createElement("textarea");
      ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.append(ta); ta.select();
      try { document.execCommand("copy") ? ok() : fail(new Error("copy refused")); } catch (err) { fail(err); }
      ta.remove();
    });
  },
  shake(el) {
    if (!el || ml.calm) return;
    el.classList.remove("shake"); void el.offsetWidth; el.classList.add("shake");
    el.addEventListener("animationend", () => el.classList.remove("shake"), { once: true });
  },
};

// Server-side confirmations become toasts; error messages shake once when the page shows them.
document.querySelectorAll("[data-toast]").forEach((n) => { ml.toast(n.dataset.toast); n.hidden = true; });
// a one-time message carried in the address (?deleted=) isn't shown again on reload or Back
if (new URLSearchParams(location.search).has("deleted")) history.replaceState(null, "", location.pathname);

// Remember query/filter state for top-level views (Library, Discover) while navigating around in this tab.
// Clicking the active menu item again resets it back to its clean default view.
(() => {
  const navLinks = [...document.querySelectorAll("nav a[data-keep-state]")];
  if (!navLinks.length) return;
  const key = (id) => "ml-nav-" + id;
  const active = navLinks.find((a) => a.getAttribute("href") === location.pathname);
  if (active) {
    const id = active.dataset.keepState;
    try {
      if (location.search && location.search !== "?") sessionStorage.setItem(key(id), location.search);
      else sessionStorage.removeItem(key(id));
    } catch (_) {}
  }
  navLinks.forEach((a) => {
    const id = a.dataset.keepState, base = a.getAttribute("href");
    a.addEventListener("click", (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button) return;
      if (location.pathname === base) {
        try {
          sessionStorage.removeItem(key(id));
          if (id === "discover") sessionStorage.removeItem("ml-search-sort");
        } catch (_) {}
        return;
      }
      let saved = "";
      try { saved = sessionStorage.getItem(key(id)) || ""; } catch (_) {}
      if (saved && saved.startsWith("?")) {
        e.preventDefault();
        location.href = base + saved;
      }
    });
  });
})();
document.querySelectorAll("p.error, .field .error, div.error").forEach((n) => {
  const field = n.closest(".field, label, .row");
  ml.shake(field && field.querySelector("input, select, textarea") || n);
});
// A field the browser refuses (required, pattern, number range) shakes instead of only showing a bubble.
document.addEventListener("invalid", (e) => {
  const el = e.target;
  el.setAttribute("aria-invalid", "true");
  ml.shake(el);
  el.addEventListener("input", () => el.removeAttribute("aria-invalid"), { once: true });
}, true);

// Search boxes get a clear button; the text dissolves, and a search that was already applied is lifted.
document.querySelectorAll(".search").forEach((box) => {
  const input = box.querySelector('input[name="q"]');
  if (!input) return;
  const applied = input.value !== "";
  const clear = document.createElement("button");
  clear.type = "button"; clear.className = "clear"; clear.setAttribute("aria-label", "Clear the search");
  clear.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';
  box.append(clear);
  const sync = () => box.classList.toggle("has-text", input.value !== "");
  sync();
  input.addEventListener("input", sync);
  clear.addEventListener("click", () => {
    const done = () => {
      input.classList.remove("dissolve"); input.value = ""; sync(); input.focus();
      if (applied) { const f = input.form; if (f) f.requestSubmit ? f.requestSubmit() : f.submit(); }
    };
    if (ml.calm) return done();
    input.classList.add("dissolve");
    setTimeout(done, 170);
  });
});

// The search on Add asks four sources and can take a few seconds: show skeleton rows and say what it's doing.
document.querySelectorAll("form.finder").forEach((form) => {
  form.addEventListener("submit", () => {
    const q = (form.querySelector('input[name="q"]') || {}).value || "";
    if (!q.trim() || (!q.includes(" ") && (q.includes("/") || q.includes(":")))) return;   // a link: the form opens at once
    const src = form.querySelector(".seg a.on");
    const where = src && src.textContent.trim() !== "All" ? src.textContent.trim() : "Hugging Face, Ollama and ModelScope";
    const wrap = document.createElement("div");
    wrap.innerHTML = '<p class="searching shimmer"></p><div class="skel">' + '<div class="skel-row"><i></i><i></i><i></i><i></i></div>'.repeat(6) + "</div>";
    wrap.querySelector(".searching").textContent = "Searching " + where + "…";
    let next = form.nextElementSibling;
    while (next) { const n = next.nextElementSibling; next.remove(); next = n; }
    form.after(wrap);
  });
});
// Search result columns: show/hide optional columns and remember only overrides in this browser.
document.querySelectorAll("[data-search-table]").forEach((wrap) => {
  const boxes = [...wrap.querySelectorAll("[data-col-toggle]")];
  const picker = wrap.querySelector("details.colpick");
  const storageKey = "ml-search-cols-v2";
  const defaults = () => Object.fromEntries(boxes.map((b) => [b.dataset.colToggle, b.dataset.default === "1"]));
  const load = () => {
    const base = defaults();
    try {
      localStorage.removeItem("ml-search-cols");
      const saved = JSON.parse(localStorage.getItem(storageKey) || "null");
      if (saved && typeof saved === "object") return { ...base, ...saved };
    } catch (_) {}
    return base;
  };
  const apply = (state) => {
    boxes.forEach((b) => {
      const col = b.dataset.colToggle;
      const show = Boolean(state[col]);
      b.checked = show;
      wrap.querySelectorAll(`[data-col="${col}"]`).forEach((el) => { el.hidden = !show; });
    });
  };
  const save = (state) => {
    const base = defaults();
    const overrides = Object.fromEntries(Object.entries(state).filter(([k, v]) => Boolean(v) !== base[k]));
    try {
      if (Object.keys(overrides).length) localStorage.setItem(storageKey, JSON.stringify(overrides));
      else localStorage.removeItem(storageKey);
    } catch (_) {}
  };
  const state = load();
  apply(state);
  boxes.forEach((b) => b.addEventListener("change", () => {
    state[b.dataset.colToggle] = b.checked;
    apply(state);
    save(state);
  }));
  const reset = wrap.querySelector("[data-col-reset]");
  if (reset) reset.addEventListener("click", () => {
    Object.assign(state, defaults());
    apply(state);
    try { localStorage.removeItem(storageKey); } catch (_) {}
  });
  if (picker) document.addEventListener("click", (e) => { if (picker.open && !picker.contains(e.target)) picker.open = false; });

  // Client-side column sorting: numeric, date, and capabilities start descending; missing values stay at the bottom.
  const tbody = wrap.querySelector("tbody");
  const sortBtns = [...wrap.querySelectorAll("button.col-sort[data-sort-col]")];
  const sortKey = "ml-search-sort";
  const capOrder = ["tools", "vision", "reasoning", "coding", "chat", "image", "video", "audio", "embedding", "gguf", "gated"];
  const capScore = (val) => {
    const items = val ? val.split(",").filter(Boolean) : [];
    const primary = items.filter((s) => s !== "gguf" && s !== "gated" && s !== "chat").length;
    const hasTools = items.includes("tools") ? 1 : 0;
    return hasTools * 1000 + primary * 100 + items.length;
  };
  let sortCol = null, sortDir = 1;
  const applySort = (col, dir) => {
    const btn = sortBtns.find((b) => b.dataset.sortCol === col);
    if (!btn) return;
    const type = btn.dataset.sortType || "text";
    sortCol = col; sortDir = dir;
    sortBtns.forEach((b) => {
      const th = b.closest("th");
      if (!th) return;
      th.setAttribute("aria-sort", b === btn ? (sortDir > 0 ? "ascending" : "descending") : "none");
    });
    const rows = [...tbody.querySelectorAll("tr.srow-hit")];
    rows.sort((a, b) => {
      const va = (a.querySelector(`td[data-col="${col}"]`)?.dataset.sortVal || "").trim();
      const vb = (b.querySelector(`td[data-col="${col}"]`)?.dataset.sortVal || "").trim();
      if (!va && !vb) return 0;
      if (!va) return 1;
      if (!vb) return -1;
      if (type === "num") return (Number(va) - Number(vb)) * sortDir;
      if (type === "date") return ((Date.parse(va) || 0) - (Date.parse(vb) || 0)) * sortDir;
      if (type === "caps") {
        const diff = capScore(va) - capScore(vb);
        return (diff !== 0 ? diff : va.localeCompare(vb)) * sortDir;
      }
      return va.localeCompare(vb, undefined, { numeric: true, sensitivity: "base" }) * sortDir;
    });
    rows.forEach((r) => tbody.appendChild(r));
  };
  try {
    const savedSort = JSON.parse(sessionStorage.getItem(sortKey) || "null");
    if (savedSort && savedSort.col && (savedSort.dir === 1 || savedSort.dir === -1)) applySort(savedSort.col, savedSort.dir);
  } catch (_) {}
  sortBtns.forEach((btn) => btn.addEventListener("click", () => {
    const col = btn.dataset.sortCol, type = btn.dataset.sortType || "text";
    const nextDir = sortCol === col ? -sortDir : ((type === "num" || type === "date" || type === "caps") ? -1 : 1);
    applySort(col, nextDir);
    try { sessionStorage.setItem(sortKey, JSON.stringify({ col, dir: nextDir })); } catch (_) {}
  }));

  // Clickable capability filter pills (above the table and inside each row's Capabilities cell).
  const capBar = wrap.querySelector("[data-cap-filters]");
  const countEl = wrap.querySelector("[data-result-count]");
  const origCountHtml = countEl ? countEl.innerHTML : "";
  const allRows = [...tbody.querySelectorAll("tr.srow-hit")];
  const capCounts = new Map(), capLabels = new Map();
  allRows.forEach((row) => {
    row.querySelectorAll(".cap-tag[data-cap]").forEach((t) => {
      const s = t.dataset.cap;
      capCounts.set(s, (capCounts.get(s) || 0) + 1);
      if (!capLabels.has(s)) capLabels.set(s, t.dataset.capLabel || s);
    });
  });
  if (capBar && capCounts.size) {
    const activeCaps = new Set();
    const slugs = [...capCounts.keys()].sort((a, b) => {
      const ia = capOrder.indexOf(a), ib = capOrder.indexOf(b);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
    const lbl = document.createElement("span");
    lbl.className = "cap-filters-lbl";
    lbl.textContent = "Capabilities:";
    capBar.appendChild(lbl);
    const pillBtns = slugs.map((slug) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = `cap-tag cap-${slug}`;
      b.dataset.capFilter = slug;
      b.setAttribute("aria-pressed", "false");
      b.innerHTML = `<i class="cap-dot" aria-hidden="true"></i>${capLabels.get(slug)} <span class="cap-n">${capCounts.get(slug)}</span>`;
      capBar.appendChild(b);
      return b;
    });
    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "cap-clear";
    clearBtn.textContent = "Clear";
    clearBtn.hidden = true;
    capBar.appendChild(clearBtn);
    capBar.hidden = false;

    const applyCapFilter = () => {
      let shown = 0;
      allRows.forEach((row) => {
        const have = (row.dataset.caps || "").split(",").filter(Boolean);
        const ok = [...activeCaps].every((c) => have.includes(c));
        row.hidden = !ok;
        if (ok) shown++;
      });
      pillBtns.forEach((b) => {
        const on = activeCaps.has(b.dataset.capFilter);
        b.classList.toggle("on", on);
        b.setAttribute("aria-pressed", String(on));
      });
      wrap.querySelectorAll("tbody .cap-tag[data-cap]").forEach((t) => {
        t.classList.toggle("on", activeCaps.has(t.dataset.cap));
      });
      clearBtn.hidden = activeCaps.size === 0;
      if (countEl) {
        if (activeCaps.size) {
          const names = [...activeCaps].map((s) => capLabels.get(s)).join(" + ");
          countEl.textContent = `${shown} of ${allRows.length} result${allRows.length === 1 ? "" : "s"} with ${names}`;
        } else {
          countEl.innerHTML = origCountHtml;
        }
      }
    };
    const toggleCap = (slug) => {
      if (activeCaps.has(slug)) activeCaps.delete(slug); else activeCaps.add(slug);
      applyCapFilter();
    };
    pillBtns.forEach((b) => b.addEventListener("click", () => toggleCap(b.dataset.capFilter)));
    clearBtn.addEventListener("click", () => { activeCaps.clear(); applyCapFilter(); });
    tbody.addEventListener("click", (e) => {
      const tag = e.target.closest(".cap-tag[data-cap]");
      if (!tag) return;
      e.preventDefault();
      e.stopPropagation();
      toggleCap(tag.dataset.cap);
    });
  }
});

// Opening a result reads the repo or the Ollama tags first: clicking anywhere on the row follows its link.
document.addEventListener("click", (e) => {
  if (e.target.closest(".cap-tag[data-cap]")) return;
  const row = e.target.closest(".srow-hit");
  if (!row || e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
  const link = row.querySelector("a.row-link");
  const go = row.querySelector(".go");
  if (go && !row.querySelector(".pill")) { go.textContent = "Reading files…"; go.classList.add("shimmer"); }
  if (link && !e.target.closest("a")) link.click();
});

// Library numbers pop in digit by digit, once per visit.
(() => {
  if (ml.calm) return;
  let seen = false;
  try { seen = sessionStorage.getItem("ml-digits") === "1"; sessionStorage.setItem("ml-digits", "1"); } catch (_) {}
  if (seen) return;
  document.querySelectorAll(".statusbar .v").forEach((v, row) => {
    const first = v.firstChild;
    if (!first || first.nodeType !== 3) return;
    const text = first.textContent;
    const frag = document.createDocumentFragment();
    [...text].forEach((ch, i) => {
      const s = document.createElement("span");
      s.className = /\s/.test(ch) ? "" : "digit";
      s.style.animationDelay = (row * 60 + i * 35) + "ms";
      s.textContent = ch;
      frag.append(s);
    });
    first.replaceWith(frag);
  });
})();

// Dismissing the "new models from publishers you watch" notice: it stays away until the number changes.
document.querySelectorAll(".note-x").forEach((b) => b.addEventListener("click", () => {
  const n = b.closest(".note"); if (!n) return;
  try { localStorage.setItem("ml-disc-dismissed", n.dataset.key); } catch (_) {}
  n.hidden = true;
}));

// Arrow keys move between tabs, as screen readers expect of a tablist.
document.addEventListener("keydown", (e) => {
  const tab = e.target.closest && e.target.closest('[role="tab"]');
  if (!tab || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
  const all = [...tab.parentElement.querySelectorAll('[role="tab"]')];
  let i = all.indexOf(tab);
  i = e.key === "Home" ? 0 : e.key === "End" ? all.length - 1 : (i + (e.key === "ArrowRight" ? 1 : -1) + all.length) % all.length;
  e.preventDefault(); all[i].focus(); all[i].click(); all[i].scrollIntoView({ block: "nearest", inline: "nearest" });
});

// "Go back" on an error page returns to the form with what was typed still in it.
document.querySelectorAll("[data-back]").forEach((a) => a.addEventListener("click", (e) => {
  if (history.length > 1) { e.preventDefault(); history.back(); }
}));

// Turning scheduled pruning to Auto lets the archive delete old revisions by itself: ask once when saving.
document.querySelectorAll('select[name="MODELLOCKER_PRUNE"]').forEach((sel) => {
  const was = sel.value, form = sel.form;
  sel.addEventListener("change", () => {
    if (sel.value === "auto" && was !== "auto") {
      form.dataset.confirm = "Let ModelLocker delete old revisions by itself?";
      form.dataset.confirmBody = "Each prune suggestion on Storage is deleted when its grace period ends, unless you pin it. Aliased, pinned and critical models are never touched.";
      form.dataset.confirmOk = "Turn on Auto";
      form.dataset.confirmDanger = "";
    } else {
      delete form.dataset.confirm; delete form.dataset.confirmBody; delete form.dataset.confirmOk;
      delete form.dataset.confirmDanger;
    }
  });
});

// The sidebar shows a fade above its pinned bottom bar while there is more of it below.
document.querySelectorAll(".side").forEach((side) => {
  const sync = () => side.classList.toggle("more-below", side.scrollHeight - side.clientHeight - side.scrollTop > 4);
  side.addEventListener("scroll", sync, { passive: true });
  addEventListener("resize", sync);
  sync();
});

// Updates on a model page: clicking a choice saves it. With the keyboard, arrow keys only move the choice and
// Save appears, so you can reach Don't update without saving Ask me on the way. Every change asks first; Cancel
// puts the old choice back. Without JavaScript the Save button does the same.
document.querySelectorAll("form.updates-form").forEach((form) => {
  const save = form.querySelector("[data-save]"), radios = [...form.querySelectorAll('input[name="mode"]')];
  const was = form.dataset.mode, name = form.dataset.name, size = form.dataset.size;
  let pointer = false;
  save.hidden = true;
  form.addEventListener("pointerdown", () => { pointer = true; });
  form.addEventListener("keydown", () => { pointer = false; });
  const restore = () => { radios.forEach((r) => { r.checked = r.value === was; }); save.hidden = true; };
  form.addEventListener("confirm-cancel", restore);
  form.addEventListener("change", () => {
    const pick = radios.find((r) => r.checked)?.value;
    for (const k of ["confirm", "confirmBody", "confirmOk", "confirmCancelDefault", "confirmed"]) delete form.dataset[k];
    save.hidden = !pick || pick === was;
    if (!pick || pick === was) return;
    if (pick === "auto") {
      form.dataset.confirm = `Auto-update ${name}?`;
      form.dataset.confirmBody = `New versions download by themselves after each check. This model is ${size}; a new ` +
        "version can be as big.\n\nEvery file is verified and the version you have stays until it's pruned. Nothing " +
        "downloads if it would pass the archive size limit, or, on Hugging Face, after a license change or a rename " +
        "until you review it. Aliases move only if their own policy says so.";
      form.dataset.confirmOk = "Turn on Auto-update";
      form.dataset.confirmCancelDefault = "";
    } else if (was === "locked") {
      form.dataset.confirm = `Check ${name} for updates again?`;
      form.dataset.confirmBody = "ModelLocker checks it right away, then at every scheduled check. " +
        "A new version shows an Update available badge here and under Updates, for you to decide.";
      form.dataset.confirmOk = "Check for updates";
    } else if (pick === "locked") {
      form.dataset.confirm = `Keep ${name} on this version?`;
      form.dataset.confirmBody = "ModelLocker stops checking it for new versions" +
        (was === "auto" ? " and nothing downloads by itself" : "") + ". An Update available offer goes away. " +
        "The version you have stays as it is, and you can switch back anytime.";
      form.dataset.confirmOk = "Don't update";
    } else if (was === "auto") {
      form.dataset.confirm = `Stop auto-updating ${name}?`;
      form.dataset.confirmBody = "New versions no longer download by themselves. ModelLocker keeps checking, and a " +
        "new version shows an Update available badge here and under Updates, for you to decide.";
      form.dataset.confirmOk = "Ask me first";
    }
    if (pointer) form.requestSubmit();
  });
});

// Pages that follow a download refresh themselves, but never while a dialog is open or you're typing. The library
// only reloads when a model's download state actually changed.
const calm = () => !document.hidden && !document.querySelector("dialog[open]") &&
  !(document.activeElement && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName));
const every = document.querySelector('meta[name="ml-refresh"]');
if (every) setInterval(() => { if (calm()) location.reload(); }, (parseInt(every.content, 10) || 5) * 1000);
if (location.pathname === "/" && document.querySelector("[data-busy]")) {
  const sig = (doc) => [...doc.querySelectorAll(".cardstate, [data-busy], .mmeta")].map((e) => e.textContent.trim()).join("|");
  const now = sig(document);
  const poll = setInterval(async () => {
    if (!calm()) return;
    try {
      const html = await (await fetch(location.href, { headers: { "X-Poll": "1" } })).text();
      if (sig(new DOMParser().parseFromString(html, "text/html")) !== now) { clearInterval(poll); location.reload(); }
    } catch { /* offline for a moment: try again next time */ }
  }, 10000);
}

// Library filters: one line. When kinds are out of view, arrows and a fade show there's more; the selected one is
// scrolled into view.
document.querySelectorAll("[data-chip-scroll]").forEach((box) => {
  const track = box.querySelector(".chip-track"), prev = box.querySelector(".prev"), next = box.querySelector(".next");
  const sync = () => {
    const l = track.scrollLeft > 2, r = track.scrollLeft + track.clientWidth < track.scrollWidth - 2;
    box.classList.toggle("more-l", l); box.classList.toggle("more-r", r); prev.hidden = !l; next.hidden = !r;
  };
  for (const b of [prev, next]) b.addEventListener("click", () => {
    track.scrollBy({ left: Number(b.dataset.dir) * track.clientWidth * 0.7 });
  });
  track.addEventListener("scroll", sync, { passive: true });
  new ResizeObserver(sync).observe(track);
  const on = track.querySelector(".chip.on");
  if (on && on.offsetLeft + on.offsetWidth > track.clientWidth) track.scrollLeft = on.offsetLeft - 40;
  sync();
});
