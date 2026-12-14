// What the agent sees: the page's visible text and a numbered list of things it can act on.
// Each listed element gets a data-agent-ref attribute so the agent's action can find it again.
() => {
  const MAX = 150;
  const clip = (s, n = 120) => (s || "").replace(/\s+/g, " ").trim().slice(0, n);
  const visible = (el) => {
    if (typeof el.checkVisibility === "function" && !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };
  const labelOf = (el) => {
    if (el.labels && el.labels.length) return el.labels[0].innerText;
    const wrap = el.closest("label");
    if (wrap) return wrap.innerText;
    return el.getAttribute("aria-label") || el.getAttribute("title") || el.getAttribute("placeholder") || el.getAttribute("name") || "";
  };
  const absolute = (value) => {
    try {
      return new URL(value, location.href).href;
    } catch (e) {
      return null;
    }
  };

  document.querySelectorAll("[data-agent-ref]").forEach((e) => e.removeAttribute("data-agent-ref"));
  const found = Array.from(
    document.querySelectorAll('a[href], button, input:not([type="hidden"]), select, textarea, [role="button"], [role="link"]')
  )
    .filter(visible)
    .slice(0, MAX);

  const elements = found.map((el, i) => {
    const ref = "e" + (i + 1);
    el.setAttribute("data-agent-ref", ref);
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    const role = el.getAttribute("role");
    let kind = "textbox";
    if (tag === "a" || role === "link") kind = "link";
    else if (tag === "select") kind = "select";
    else if (tag === "button" || role === "button" || ["submit", "button", "reset"].includes(type)) kind = "button";
    else if (type === "checkbox") kind = "checkbox";
    else if (type === "radio") kind = "radio";
    const item = { ref, kind };
    item.text = clip(kind === "button" || kind === "link" ? el.innerText || el.value || el.getAttribute("aria-label") : labelOf(el));
    if (kind === "link") item.href = absolute(el.getAttribute("href"));
    if (kind === "checkbox" || kind === "radio") item.checked = el.checked;
    if (kind === "select") {
      item.options = Array.from(el.options).map((o) => clip(o.text, 60));
      item.value = clip(el.selectedIndex >= 0 ? el.options[el.selectedIndex].text : "", 60);
    }
    if (kind === "textbox") item.value = clip(el.value, 60);
    if (kind === "button") {
      item.submit = !!el.form && ((tag === "button" && (type === "" || type === "submit")) || (tag === "input" && type === "submit"));
      if (item.submit) {
        item.form_method = (el.getAttribute("formmethod") || el.form.getAttribute("method") || "get").toLowerCase();
        item.form_action = absolute(el.getAttribute("formaction") || el.form.getAttribute("action") || location.href);
      }
    }
    if (el.closest('[role="dialog"], dialog[open]')) item.in_dialog = true;
    if ((kind === "link" || kind === "button") && item.text.length < 25) {
      // short labels like "Dispute" or "Pay" need their row to mean anything
      const row = el.closest("tr, li, article");
      if (row) item.near = clip(row.innerText, 140);
    }
    return item;
  });

  const dialog = Array.from(document.querySelectorAll('[role="dialog"], dialog[open]')).find(visible);
  return {
    url: location.href,
    title: clip(document.title, 150),
    text: clip(document.body ? document.body.innerText : "", 4000),
    elements,
    dialog: dialog ? clip(dialog.innerText, 500) : null,
  };
}
