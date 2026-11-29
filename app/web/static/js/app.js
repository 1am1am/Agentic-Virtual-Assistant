/* Shared behaviour for server-rendered forms and HTMX partials. */
(function () {
  "use strict";

  const body = document.body;
  const region = document.getElementById("flash-region");
  let submitted = new WeakSet();
  let failedPath;
  const hideNextFocus = new WeakMap();
  const filters = document.querySelector("[data-collapse-mobile]");
  if (filters && !location.search && matchMedia("(max-width: 55.99rem)").matches) {
    filters.open = false;
  }

  function report(key, path) {
    const message = region?.dataset[key];
    if (!message) return;
    failedPath = path;
    region.querySelector(".flash-client")?.remove();
    const box = document.createElement("div");
    box.className = "flash flash-error flash-client";
    box.setAttribute("role", "alert");
    box.textContent = message;
    region.append(box);
  }

  function loadingSlot(detail) {
    const slot = detail.target;
    return slot?.matches(".partial-slot") ? slot.querySelector(".slot-loading") : null;
  }

  function showSlotError(detail) {
    const loading = loadingSlot(detail);
    if (!loading || !region) return false;
    loading.classList.add("cq-slot-error");
    loading.querySelector("p").textContent = region.dataset.slotError;
    return true;
  }

  body.addEventListener("htmx:beforeRequest", ({ detail }) => {
    if (loadingSlot(detail)) detail.target.setAttribute("aria-busy", "true");
    if (!detail.elt.matches('form[action="/recommendations/hide"]')) return;
    const item = detail.elt.closest(".recommendation-item");
    const neighbor = item?.nextElementSibling || item?.previousElementSibling;
    hideNextFocus.set(detail.xhr, neighbor?.querySelector(".activity-title a") || document.getElementById("content"));
  });

  body.addEventListener("htmx:beforeSwap", ({ detail }) => {
    if (detail.xhr.status >= 400 && showSlotError(detail)) detail.shouldSwap = false;
  });

  body.addEventListener("htmx:afterRequest", ({ detail }) => {
    detail.target?.removeAttribute("aria-busy");
    if (detail.successful && detail.pathInfo?.requestPath === failedPath) {
      region?.querySelector(".flash-client")?.remove();
      failedPath = undefined;
    }
    const next = hideNextFocus.get(detail.xhr);
    if (detail.successful && next && document.activeElement === body) next.focus();
  });

  function focusError(scope) {
    const error = scope?.querySelector('[aria-invalid="true"], .form-errors, [role="alert"]');
    if (!error) return;
    if (error.tabIndex < 0) error.tabIndex = -1;
    error.focus();
  }

  body.addEventListener("htmx:afterSettle", event => {
    if (event.detail.xhr.status === 422) focusError(event.target);
  });

  if (performance.getEntriesByType("navigation")[0]?.responseStatus === 422) {
    focusError(document.querySelector("main"));
  }

  for (const [event, key] of [["htmx:sendError", "networkError"], ["htmx:timeout", "timeout"]]) {
    body.addEventListener(event, ({ detail }) => {
      detail.target?.removeAttribute("aria-busy");
      if (!showSlotError(detail)) report(key, detail.pathInfo?.requestPath);
    });
  }

  // Keep the clicked submitter enabled so native POST includes its name and value.
  body.addEventListener("submit", event => {
    const form = event.target;
    if (event.defaultPrevented || form.method !== "post" || form.hasAttribute("hx-post")) return;
    if (submitted.has(form)) {
      event.preventDefault();
      return;
    }
    submitted.add(form);
    form.setAttribute("aria-busy", "true");
  });

  window.addEventListener("pageshow", () => {
    submitted = new WeakSet();
    document.querySelectorAll('form[aria-busy="true"]').forEach(form => form.removeAttribute("aria-busy"));
  });

  body.addEventListener("keydown", event => {
    const account = event.target.closest(".site-user[open]");
    if (account && event.key === "Escape") {
      account.open = false;
      account.querySelector("summary").focus();
    }
  });
})();
