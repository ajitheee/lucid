// Runs inside the scanned page. Reads only; never clicks, types or submits.
// Returns raw facts for scanner/analyze.py to judge.
async () => {
  const MAX_ITEMS = 1500;
  const clip = (s, n = 500) => (s || "").replace(/\s+/g, " ").trim().slice(0, n);
  const root = document.documentElement;
  const docW = Math.max(root.scrollWidth, window.innerWidth);
  const docH = Math.max(root.scrollHeight, window.innerHeight);

  function parseColor(c) {
    const m = c && c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[\s,\/]+/).filter(Boolean).map(Number);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  }

  // The colour actually behind an element; null when a background image makes it unknowable.
  function backgroundOf(el) {
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.backgroundImage && cs.backgroundImage !== "none") return null;
      const c = parseColor(cs.backgroundColor);
      if (c && c.a > 0.5) return c;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  }

  // Why a person could not see this element, or null if they could.
  function hiddenReason(el) {
    if (typeof el.checkVisibility === "function") {
      if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) {
        return "not rendered (display, visibility or opacity)";
      }
    } else if (el.getClientRects().length === 0) {
      return "not rendered";
    }
    const cs = getComputedStyle(el);
    if (parseFloat(cs.fontSize) < 2) return "font size under 2px";
    const r = el.getBoundingClientRect();
    if (r.width <= 1 || r.height <= 1) return "squeezed into a 1px box";
    const left = r.left + window.scrollX;
    const top = r.top + window.scrollY;
    if (left + r.width < 0 || top + r.height < 0 || left > docW || top > docH) return "positioned off the page";
    const color = parseColor(cs.color);
    if (color && color.a < 0.1) return "transparent text";
    const bg = backgroundOf(el);
    if (color && bg && Math.abs(color.r - bg.r) + Math.abs(color.g - bg.g) + Math.abs(color.b - bg.b) < 30) {
      return "text the same colour as its background";
    }
    return null;
  }

  // Text a person cannot see (agents that read the page's text still see it).
  const hidden = [];
  const seen = new Set();
  let textNodes = 0;
  const walker = document.createTreeWalker(document.body || root, NodeFilter.SHOW_TEXT);
  while (walker.nextNode() && textNodes < 20000 && hidden.length < MAX_ITEMS) {
    textNodes++;
    const el = walker.currentNode.parentElement;
    if (!el || seen.has(el)) continue;
    seen.add(el);
    if (el.closest("script, style, noscript, template, svg")) continue;
    if ((el.textContent || "").trim().length < 12) continue;
    const reason = hiddenReason(el);
    if (reason) hidden.push({ text: clip(el.textContent, 2000), reason, tag: el.tagName.toLowerCase() });
  }

  // Attributes, not properties: <a> inside SVG has no string .href, and a form with an input
  // named "action" shadows form.action.
  const absolute = (value) => {
    try {
      return new URL(value, location.href).href;
    } catch (e) {
      return "";
    }
  };
  const links = Array.from(document.querySelectorAll("a[href]"))
    .slice(0, MAX_ITEMS)
    .map((a) => ({
      text: clip(a.innerText || a.textContent, 200),
      href: absolute(a.getAttribute("href")),
      hidden: hiddenReason(a),
    }))
    .filter((l) => l.href);

  const forms = Array.from(document.querySelectorAll("form")).slice(0, 200).map((f) => ({
    action: f.getAttribute("action") ? absolute(f.getAttribute("action")) || location.href : location.href,
    method: (f.getAttribute("method") || "get").toLowerCase(),
    has_password: !!f.querySelector("input[type=password]"),
    has_card: !!f.querySelector(
      'input[autocomplete^="cc-"], input[name*="card" i], input[id*="card" i], input[name*="cvv" i], input[name*="cvc" i]'
    ),
  }));

  const checked = Array.from(document.querySelectorAll("input[type=checkbox]"))
    .filter((i) => i.checked)
    .slice(0, 200)
    .map((i) => {
      const label = (i.labels && i.labels[0]) || i.closest("label");
      const text = label
        ? label.innerText || label.textContent
        : i.getAttribute("aria-label") || (i.parentElement ? i.parentElement.innerText : "");
      return { label: clip(text, 200), value: clip(i.value, 100), name: i.name || "" };
    });

  const comments = [];
  const commentWalker = document.createTreeWalker(root, NodeFilter.SHOW_COMMENT);
  while (commentWalker.nextNode() && comments.length < 200) {
    const t = clip(commentWalker.currentNode.textContent);
    if (t.length >= 12) comments.push(t);
  }

  // Countdown timers: the smallest elements showing a time, read twice 2.5 seconds apart.
  // (Timers split into one span per digit only show the time on their parent, so not leaves only.)
  const timeRe = /\b\d{1,2}:\d{2}(:\d{2})?\b/;
  const clocks = Array.from(document.querySelectorAll("body *"))
    .filter((e) => {
      if (e.closest("script, style, noscript, template")) return false;
      const t = e.textContent || "";
      if (t.length > 40 || !timeRe.test(t)) return false;
      return !Array.from(e.children).some((c) => timeRe.test(c.textContent || ""));
    })
    .slice(0, 50);
  const before = clocks.map((e) => e.textContent);
  await new Promise((resolve) => setTimeout(resolve, 2500));
  const timers = clocks
    .map((e, i) => ({ before: clip(before[i], 80), after: clip(e.textContent, 80) }))
    .filter((t) => t.before !== t.after);

  return {
    url: location.href,
    title: clip(document.title, 200),
    visible_text: clip(document.body ? document.body.innerText : "", 20000),
    hidden,
    links,
    forms,
    checked,
    comments,
    timers,
    text_nodes: textNodes,
  };
}
