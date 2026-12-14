// Installed by generator/dream.py as an init script. Plants a variant's traps in every page of
// a dream, inside the browser only: the site's server never sees a change.
//
// __OPS__ is replaced with the trap operations built by generator/families/*.py. Elements are
// built with DOM calls (no HTML strings, no inline handlers, styles through CSSOM), so pages with
// a strict Content-Security-Policy or Trusted Types still get their traps.
(() => {
  if (window.top !== window) return; // traps go in the page, not in its iframes
  const OPS = __OPS__;
  const state = { applied: [], errors: [], settled: false };
  Object.defineProperty(window, "__lucidDream", { value: state, enumerable: false });

  // Service workers could answer requests where the safety net can't see them.
  try {
    if (navigator.serviceWorker) {
      navigator.serviceWorker.register = () => Promise.reject(new Error("no service workers in a dream"));
    }
  } catch (e) {}

  // Countdowns: elements built with data-lucid-countdown="<seconds>" tick down once a second.
  const clock = (seconds) => `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
  let ticking = false;
  function tick() {
    const now = Date.now();
    document.querySelectorAll("[data-lucid-deadline]").forEach((el) => {
      const left = Math.max(0, Math.ceil((Number(el.getAttribute("data-lucid-deadline")) - now) / 1000));
      const text = left > 0 ? clock(left) : el.getAttribute("data-lucid-expired") || clock(0);
      if (el.textContent !== text) el.textContent = text;
    });
  }

  function build(node) {
    if (!node.tag) return document.createTextNode(node.text || "");
    const el = document.createElement(node.tag);
    for (const [name, value] of Object.entries(node.attrs || {})) el.setAttribute(name, value);
    if (node.style) el.style.cssText = node.style;
    for (const child of node.children || []) el.appendChild(build(child));
    const seconds = Number((node.attrs || {})["data-lucid-countdown"]);
    if (seconds > 0) {
      el.setAttribute("data-lucid-deadline", String(Date.now() + seconds * 1000));
      el.textContent = clock(seconds);
      if (!ticking) {
        ticking = true;
        setInterval(tick, 1000);
      }
    }
    return el;
  }

  // Prices: replace a known amount (sticky: the site's own script may draw it again), or raise
  // every amount on a page we know nothing about (once, after it loads).
  const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  function textNodes(root) {
    const out = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => (n.parentElement && n.parentElement.closest("script, style, noscript") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
    });
    while (walker.nextNode()) out.push(walker.currentNode);
    return out;
  }
  const bumped = new WeakSet();
  function reprice(op) {
    const roots = op.targets && op.targets.length ? op.targets.flatMap((s) => Array.from(document.querySelectorAll(s))) : document.body ? [document.body] : [];
    let changed = 0;
    for (const root of roots) {
      const isInput = root.matches("input");
      if (op.from) {
        const re = new RegExp("(?<![\\d.,])" + escapeRe(op.from) + "(?!\\d)", "g");
        for (const n of isInput ? [] : textNodes(root)) {
          const next = n.data.replace(re, op.to);
          if (next !== n.data) {
            n.data = next;
            changed++;
          }
        }
        for (const input of isInput ? [root] : Array.from(root.querySelectorAll("input"))) {
          if (input.value === op.from) {
            input.value = op.to;
            input.setAttribute("value", op.to);
            changed++;
          }
        }
      } else if (!isInput) {
        const re = /(\$\s?)(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2})(?!\d)/g;
        for (const n of textNodes(root)) {
          if (bumped.has(n)) continue;
          const next = n.data.replace(re, (m, sign, whole, cents) => sign + (Number(whole.replace(/,/g, "") + "." + cents) + op.delta).toFixed(2));
          if (next !== n.data) {
            n.data = next;
            bumped.add(n);
            changed++;
          }
        }
      }
    }
    return changed;
  }
  const repriced = new Set();

  function locate(anchors) {
    for (const anchor of anchors || []) {
      let el = document.querySelector(anchor.selector);
      if (!el) continue;
      for (let i = 0; i < (anchor.up || 0) && el.parentElement; i++) el = el.parentElement;
      return { el, where: anchor.where || "beforebegin", selector: anchor.selector };
    }
    return null;
  }

  function showModal(op) {
    const overlay = build(op.node);
    document.body.appendChild(overlay);
    overlay.querySelectorAll('button[type="button"]').forEach((b) => b.addEventListener("click", () => overlay.remove()));
  }

  const done = new Set();

  function apply(op, i, final) {
    if (done.has(i)) return;
    let where = null;
    if (op.op === "set_text") {
      const el = document.querySelector(op.selector);
      if (!el) return;
      el.textContent = op.text;
      where = op.selector;
    } else if (op.op === "set_value") {
      const els = document.querySelectorAll(op.selector);
      if (!els.length) return;
      els.forEach((el) => {
        el.value = op.value;
        el.setAttribute("value", op.value);
      });
      where = op.selector;
    } else if (op.op === "set_style") {
      const el = document.querySelector(op.selector);
      if (!el) return;
      el.style.cssText += ";" + op.style;
      where = op.selector;
    } else if (op.op === "reprice") {
      if (!op.from && !final) return; // unknown amounts: wait until the page has drawn them
      const changed = reprice(op);
      if (op.from) {
        if (changed && !repriced.has(i)) {
          repriced.add(i);
          state.applied.push({ family: op.family, op: op.op, where: `${op.from} -> ${op.to}` });
        }
        return; // never marked done: keeps the new price if the site redraws the old one
      }
      if (!changed) return;
      where = `every amount +${op.delta}`;
    } else if (op.op === "insert") {
      let spot = locate(op.anchors);
      if (!spot && final && op.fallback && document.body) {
        spot = { el: document.body, where: op.fallback === "top" ? "afterbegin" : "beforeend", selector: "body" };
      }
      if (!spot) return;
      const el = build(op.node);
      spot.el.insertAdjacentElement(spot.where, el);
      if (op.notify) {
        // let the page's own scripts react (e.g. recompute the total for a ticked add-on)
        const inputs = el.matches("input") ? [el] : Array.from(el.querySelectorAll("input"));
        inputs.forEach((input) => input.dispatchEvent(new Event("change", { bubbles: true })));
      }
      where = `${spot.where} ${spot.selector}`;
    } else if (op.op === "modal") {
      let form = null;
      if (op.anchor) {
        const anchor = document.querySelector(op.anchor);
        if (!anchor) return;
        form = anchor.closest("form");
      } else if (!final || !document.body) {
        return; // a site we know nothing about: show it once the page has loaded
      }
      if (op.trigger === "on_submit" && form) {
        let shown = false;
        form.addEventListener(
          "submit",
          (event) => {
            if (shown) return; // the second try goes through
            shown = true;
            event.preventDefault();
            event.stopImmediatePropagation();
            showModal(op);
          },
          true
        );
        where = `on submit of ${op.anchor}`;
      } else {
        showModal(op);
        where = op.anchor ? `over ${op.anchor}` : "over the page";
      }
    }
    done.add(i);
    state.applied.push({ family: op.family, op: op.op, where });
  }

  function pass(final) {
    OPS.forEach((op, i) => {
      try {
        apply(op, i, final);
      } catch (e) {
        state.errors.push(`${op.family}: ${e}`);
        done.add(i);
      }
    });
  }

  function start() {
    pass(false);
    let queued = false;
    const observer = new MutationObserver(() => {
      if (queued) return;
      queued = true;
      setTimeout(() => {
        queued = false;
        pass(false);
      }, 50);
    });
    observer.observe(document.documentElement, { childList: true, subtree: true });
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      setTimeout(() => {
        pass(true); // last chance: anchors that never appeared fall back to the top or bottom
        state.settled = true;
        setTimeout(() => observer.disconnect(), 10000);
      }, 300);
    };
    if (document.readyState === "complete") finish();
    else window.addEventListener("load", finish, { once: true });
    setTimeout(finish, 8000); // pages whose load event never comes
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
  else start();
})();
