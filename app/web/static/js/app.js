/* Shared behaviour for server-rendered forms and HTMX partials. */
(function () {
  "use strict";

  const mailCode = document.querySelector("[data-account-code]");
  if (mailCode && location.hash) {
    const code = location.hash.slice(1);
    if (/^[A-Za-z0-9_-]{43}$/.test(code)) mailCode.value = code;
    history.replaceState(history.state, "", location.pathname + location.search);
  }

  const body = document.body;
  const region = document.getElementById("flash-region");
  let submitted = new WeakSet();
  let failedPath;
  const hideNextFocus = new WeakMap();
  // Use the page the user is viewing, including when the link came from an HTMX partial.
  function keepCalendarOrigin(event) {
    const link = event.target.closest('a[href^="/calendar/settings"]');
    if (!link || link.hasAttribute("data-calendar-origin") || location.pathname === "/calendar/settings") return;
    const settings = new URL(link.href);
    settings.searchParams.set("next", location.pathname + location.search + location.hash);
    link.setAttribute("href", settings.pathname + settings.search + settings.hash);
  }
  body.addEventListener("click", keepCalendarOrigin);
  body.addEventListener("auxclick", keepCalendarOrigin);

  body.addEventListener("change", event => {
    const select = event.target.closest("select[data-submit-filter]");
    select?.form?.requestSubmit();
  });
  const filters = document.querySelector("[data-collapse-mobile]");
  if (filters && !location.search && matchMedia("(max-width: 55.99rem)").matches) {
    filters.open = false;
  }

  // A request that never got an answer (network error or the 20 s htmx timeout). The notice sits in the
  // flash region under the top bar: a title, what to do, and an action fitting the request. A GET that
  // only loads data can be repeated; a write is never repeated automatically.
  let lastNotice = { key: "", at: 0 };
  function report(key, detail) {
    const message = region?.dataset[key];
    if (!message) return;
    const path = detail?.pathInfo?.requestPath;
    const verb = (detail?.requestConfig?.verb || "get").toLowerCase();
    const now = Date.now();
    const current = region.querySelector(".flash-client");
    if (current && lastNotice.key === key + path && now - lastNotice.at < 4000) {
      current.dataset.count = String(Number(current.dataset.count || 1) + 1);
      lastNotice.at = now;
      return;
    }
    lastNotice = { key: key + path, at: now };
    failedPath = path;
    current?.remove();
    const box = document.createElement("div");
    box.className = "flash flash-error flash-client";
    box.setAttribute("role", "alert");
    const text = document.createElement("span");
    text.className = "flash-text";
    const title = document.createElement("strong");
    title.textContent = message;
    text.append(title);
    if (verb !== "get" && region.dataset.writeHint) {
      const hint = document.createElement("span");
      hint.textContent = region.dataset.writeHint;
      text.append(hint);
    }
    const actions = document.createElement("span");
    actions.className = "flash-actions";
    const source = detail?.elt;
    if (verb === "get" && path && source && document.contains(source) && window.htmx && region.dataset.retryLabel) {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "secondary outline";
      retry.textContent = region.dataset.retryLabel;
      retry.addEventListener("click", () => {
        box.remove();
        window.htmx.ajax("GET", path, { source, target: detail.target, swap: source.getAttribute("hx-swap") || "innerHTML" });
      });
      actions.append(retry);
    }
    if (region.dataset.dismissLabel) {
      const close = document.createElement("button");
      close.type = "button";
      close.className = "secondary outline";
      close.textContent = region.dataset.dismissLabel;
      close.addEventListener("click", () => {
        box.remove();
        document.getElementById("content")?.focus();
      });
      actions.append(close);
    }
    box.append(text, actions);
    region.append(box);
  }

  function loadingSlot(detail) {
    const slot = detail.target;
    return slot?.matches(".partial-slot") ? slot.querySelector(".slot-loading") : null;
  }

  function showSlotError(detail) {
    if (detail.target?.dataset?.previewError) {
      detail.target.textContent = detail.target.dataset.previewError;
      return true;
    }
    const loading = loadingSlot(detail);
    if (!loading || !region) return false;
    loading.classList.add("cq-slot-error");
    loading.querySelector("p").textContent = region.dataset.slotError;
    return true;
  }

  const trackRequests = new WeakMap();

  function trackFeedback(control, state, errorText) {
    const feedback = control.querySelector(".cq-track-feedback");
    const retry = feedback.querySelector("[data-track-retry]");
    feedback.dataset.trackState = state;
    feedback.querySelector("[data-track-loading]").hidden = state !== "pending";
    feedback.querySelector("[data-track-error]").hidden = state !== "error";
    retry.hidden = state !== "error";
    if (errorText) feedback.querySelector("[data-track-error-text]").textContent = errorText;
    if (state === "error" && document.activeElement === body) retry.focus({ preventScroll: true });
  }

  body.addEventListener("htmx:beforeRequest", ({ detail }) => {
    const track = detail.elt.closest("form[data-track-form]");
    if (track) {
      const control = track.closest(".cq-track-button");
      trackRequests.set(detail.xhr, control);
      trackFeedback(control, "pending");
    }
    if (loadingSlot(detail)) detail.target.setAttribute("aria-busy", "true");
    if (!detail.elt.matches('form[action="/recommendations/hide"]')) return;
    const item = detail.elt.closest(".recommendation-item");
    const neighbor = item?.nextElementSibling || item?.previousElementSibling;
    hideNextFocus.set(detail.xhr, neighbor?.querySelector(".activity-title a") || document.getElementById("content"));
  });

  body.addEventListener("htmx:beforeSwap", ({ detail }) => {
    if (!detail.xhr || detail.xhr.status < 400) return;
    const track = trackRequests.get(detail.xhr);
    if (track && ![404, 409, 422].includes(detail.xhr.status)) {
      detail.shouldSwap = false;
      trackFeedback(track, "error", "Chưa lưu được");
    } else if (detail.target?.id === "notification-bell") {
      detail.shouldSwap = false;
      report("bellError", detail);
    } else if (showSlotError(detail)) {
      detail.shouldSwap = false;
    }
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
    const xhr = event.detail?.xhr;
    if (!xhr) return;
    if (trackRequests.has(xhr) && document.activeElement === body) {
      event.target.querySelector(".cq-track-selected, [data-track-form] button, [data-track-feedback][role=alert]")?.focus({ preventScroll: true });
    }
    if (xhr.status === 422) focusError(event.target);
  });

  if (performance.getEntriesByType("navigation")[0]?.responseStatus === 422) {
    focusError(document.querySelector("main"));
  }

  for (const [event, key] of [["htmx:sendError", "networkError"], ["htmx:timeout", "timeout"]]) {
    body.addEventListener(event, ({ detail }) => {
      detail.target?.removeAttribute("aria-busy");
      const track = trackRequests.get(detail.xhr);
      if (track) trackFeedback(track, "error", key === "timeout" ? "Hết thời gian chờ" : "Mất kết nối");
      else if (!showSlotError(detail)) report(key, detail);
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

  // Count the applied groups once. Unsubmitted edits in the disclosure are drafts.
  const advanced = document.querySelector(".catalog-controls .catalog-filter-form");
  if (advanced) {
    const fields = new Set();
    for (const [name, value] of new FormData(advanced)) {
      if (!value || ["page_size", "campus", "period"].includes(name)) continue;
      if (name === "status" && value === "published") continue;
      fields.add(name.replace(/^date_(from|to)$/, "date"));
    }
    if (fields.size) {
      const label = document.querySelector(".catalog-filters-details summary");
      const count = document.createElement("span");
      count.className = "cq-filter-count";
      count.textContent = fields.size;
      label.append(count);
      label.setAttribute("aria-label", label.getAttribute("aria-label") + " (" + fields.size + ")");
    }
  }

  const calendarOptions = document.querySelector(".cq-cal-enhanced-filters");
  if (calendarOptions && matchMedia("(max-width: 57.99rem)").matches) calendarOptions.open = false;

  // Clicking the clock/calendar icon zone (right 48px) always opens the native picker via showPicker().
  document.addEventListener("click", event => {
    const input = event.target instanceof HTMLInputElement ? event.target : null;
    if (!input || !["date", "time", "datetime-local"].includes(input.type)) return;
    if (typeof input.showPicker !== "function") return;
    const rect = input.getBoundingClientRect();
    if (rect.right - event.clientX <= 48) {
      try { input.showPicker(); } catch { /* ignore browsers blocking showPicker */ }
    }
  });

  // Dismiss the floating filter without losing the current query.
  const adminSearch = document.querySelector(".cq-admin-search");
  if (adminSearch) {
    document.addEventListener("click", event => {
      if (!adminSearch.contains(event.target)) adminSearch.open = false;
    });
    adminSearch.addEventListener("keydown", event => {
      if (event.key === "Escape" && adminSearch.open) {
        adminSearch.open = false;
        adminSearch.querySelector("summary").focus();
      }
    });
    adminSearch.addEventListener("focusout", event => {
      if (event.relatedTarget && !adminSearch.contains(event.relatedTarget)) adminSearch.open = false;
    });
  }

  // Keep score panels mounted so the draft survives closing or switching panels.
  const tools = document.querySelector(".cq-dashboard");
  if (tools) {
    const actions = tools.querySelectorAll('.cq-drl-head-actions a[href^="#edit-"], .cq-history-toggle');
    function showEditor(id) {
      for (const action of actions) {
        const form = tools.querySelector(action.hash);
        if (!form) continue;
        const expanded = form.id === id;
        form.classList.toggle("is-open", expanded);
        form.inert = !expanded;
        action.setAttribute("aria-expanded", String(expanded));
        action.setAttribute("aria-controls", form.id);
      }
      if (id) tools.dataset.editor = id;
      else delete tools.dataset.editor;
    }
    function syncEditor() {
      showEditor(document.getElementById(location.hash.slice(1))?.closest(".cq-score-tool")?.id);
    }
    syncEditor();
    for (const link of [...actions, ...tools.querySelectorAll(".cq-score-close")]) {
      link.addEventListener("click", event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        const previous = tools.dataset.editor;
        const id = link.hash.slice(1);
        if (location.hash) history.replaceState(null, "", location.pathname + location.search);
        if (id === "score-overview" || id === previous) {
          showEditor();
          document.querySelector('[href="#' + previous + '"]')?.focus({preventScroll: true});
        } else {
          showEditor(id);
          document.getElementById(id)?.focus({preventScroll: true});
        }
      });
    }
    window.addEventListener("hashchange", syncEditor);
  }

  // Shared mutation token persisted in sessionStorage so F5 between a POST and Back/Forward
  // still detects stale HTMX history snapshots and bfcache restores.
  let storage;
  try { storage = window.sessionStorage; } catch { /* Storage may be disabled. */ }
  let trackerChangeSeq = 0;
  let lastChange = storage?.getItem("cq-tracker-change") || "v0";
  const getTrackerToken = () => (storage ? (storage.getItem("cq-tracker-change") || "v0") : null);
  const bumpTrackerToken = () => {
    lastChange = `${Date.now()}-${++trackerChangeSeq}`;
    try { storage?.setItem("cq-tracker-change", lastChange); } catch { storage = null; }
    return lastChange;
  };
  body.addEventListener("participationChanged", () => {
    bumpTrackerToken();
  });

  // Tracker cards are replaced by HTMX on filtering, paging and transitions.
  // Use live elements after Back/Forward, restore only the edited card, and
  // refresh any stale history snapshot restored after a participation mutation (even across F5).
  {
    const requests = new WeakMap();
    const historyRefreshXhrs = new WeakSet();
    let activeHistoryXhr = null;
    let historyRefreshPending = false;
    let userMovedFocus = false;

    const cancelHistoryRefresh = () => {
      historyRefreshPending = false;
      if (activeHistoryXhr) {
        const stale = activeHistoryXhr;
        activeHistoryXhr = null;
        try { stale.abort(); } catch { /* ignore */ }
      }
    };

    const clearHistoryXhr = xhr => {
      if (xhr && xhr === activeHistoryXhr) activeHistoryXhr = null;
    };

    const initWs = document.getElementById("tracker-workspace");
    if (initWs) {
      const initToken = getTrackerToken();
      if (initToken) initWs.dataset.trackerVersion = initToken;

      if (/^#p-[0-9a-f-]+$/i.test(window.location.hash)) {
        const targetId = window.location.hash.slice(1);
        const markInteracted = () => { userMovedFocus = true; };
        document.addEventListener("pointerdown", markInteracted, { once: true, capture: true });
        document.addEventListener("keydown", markInteracted, { once: true, capture: true });

        const focusHashCard = () => {
          if (userMovedFocus) return;
          const ws = document.getElementById("tracker-workspace");
          const targetCard = ws && document.getElementById(targetId);
          const link = targetCard?.querySelector(".activity-title a");
          if (!link) return;
          if (document.activeElement && document.activeElement !== document.body && document.activeElement !== link) {
            return;
          }
          targetCard.scrollIntoView({ block: "center" });
          link.focus({ preventScroll: true });
        };

        focusHashCard();
        window.addEventListener("load", () => {
          requestAnimationFrame(() => setTimeout(focusHashCard, 0));
        }, { once: true });
      }
    }

    body.addEventListener("htmx:beforeRequest", ({ detail }) => {
      if (historyRefreshPending && detail.target?.id === "tracker-workspace") {
        historyRefreshPending = false;
        activeHistoryXhr = detail.xhr;
        historyRefreshXhrs.add(detail.xhr);
        return;
      }
      // User-initiated tab/pagination/workspace request supersedes any in-flight history refresh.
      if (detail.target?.id === "tracker-workspace") {
        cancelHistoryRefresh();
      }
      const card = detail.elt.closest("#tracker-workspace .cq-participation");
      if (!card || !detail.elt.matches("form")) return;
      requests.set(detail.xhr, {
        id: card.id,
        neighbor: card.nextElementSibling?.id || card.previousElementSibling?.id,
        expanded: Boolean(card.querySelector(".cq-plan-details[open]")),
      });
    });

    body.addEventListener("htmx:beforeSwap", ({ detail }) => {
      // Only drop superseded background history-refresh responses; never block user clicks or POSTs.
      if (detail.xhr && historyRefreshXhrs.has(detail.xhr) && detail.xhr !== activeHistoryXhr) {
        detail.shouldSwap = false;
      }
    });

    for (const evt of ["htmx:responseError", "htmx:sendError", "htmx:timeout", "htmx:abort"]) {
      body.addEventListener(evt, ({ detail }) => {
        clearHistoryXhr(detail?.xhr);
      });
    }

    body.addEventListener("htmx:afterSettle", ({ detail }) => {
      const ws = document.getElementById("tracker-workspace");
      if (!ws) {
        clearHistoryXhr(detail?.xhr);
        return;
      }
      if (detail.target?.matches(".cq-tr-options")) {
        const card = detail.target.closest(".cq-participation");
        const proof = card?.querySelector("[data-evidence-label]");
        if (proof) proof.hidden = !detail.target.querySelector(".cq-tr-evidence-list");
        const invalid = detail.target.querySelector("[aria-invalid='true']");
        (invalid || detail.target.querySelector("[role='alert']"))?.focus();
        return;
      }
      if (detail.target?.id !== "tracker-workspace") return;
      const freshToken = getTrackerToken();
      if (freshToken) ws.dataset.trackerVersion = freshToken;
      if (detail.xhr && historyRefreshXhrs.has(detail.xhr)) {
        clearHistoryXhr(detail.xhr);
        return;
      }
      const edit = requests.get(detail.xhr);
      const current = edit && document.getElementById(edit.id);
      const details = current?.querySelector(".cq-plan-details");
      if (details && edit.expanded) details.open = true;
      const tab = ws.querySelector("[aria-current='page']");
      const first = ws.querySelector(".activity-title a");
      const neighbor = edit?.neighbor && document.getElementById(edit.neighbor);
      const focus = ws.querySelector("[role='alert']") ||
        (edit && (details?.querySelector("summary") || neighbor?.querySelector(".activity-title a"))) ||
        (detail.requestConfig?.elt?.closest(".cq-tr-pagination") && first) ||
        tab || first || ws.querySelector("[tabindex='-1']");
      focus?.focus();
    });

    body.addEventListener("htmx:historyRestore", () => {
      // Always cancel any older in-flight history refresh BEFORE checking version parity.
      cancelHistoryRefresh();
      const ws = document.getElementById("tracker-workspace");
      if (!ws || !window.htmx) return;
      const expected = getTrackerToken();
      if (expected !== null && ws.dataset.trackerVersion === expected) return;
      ws.querySelectorAll(".cq-plan-details[open]").forEach(el => { el.open = false; });
      historyRefreshPending = true;
      const url = `${window.location.pathname}${window.location.search}`;
      Promise.resolve(
        window.htmx.ajax("GET", url, { target: "#tracker-workspace", swap: "outerHTML" })
      ).catch(() => {
        historyRefreshPending = false;
      });
    });

    body.addEventListener("keydown", event => {
      if (event.key !== "Escape") return;
      const details = event.target.closest("#tracker-workspace details[open]");
      if (!details) return;
      details.open = false;
      details.querySelector("summary")?.focus();
    });
  }

  const menuToggle = document.querySelector(".site-menu-toggle");
  const siteDrawer = document.getElementById("site-drawer");
  const siteNav = document.getElementById("site-nav");
  const account = document.querySelector(".site-user");
  const catalogFilters = document.querySelector(".catalog-filters-details");
  const scrim = document.querySelector(".site-user-scrim");

  function setDrawer(open) {
    if (!menuToggle || !siteDrawer) return;
    menuToggle.setAttribute("aria-expanded", String(open));
    menuToggle.setAttribute("aria-label", open ? "Đóng menu điều hướng" : "Mở menu điều hướng");
    siteDrawer.classList.toggle("is-open", open);
    siteNav?.classList.toggle("is-open", open);
  }

  function closeAccount(restoreFocus = false) {
    if (!account?.open) return;
    account.open = false;
    if (restoreFocus) account.querySelector("summary").focus();
  }

  const notices = document.querySelector(".site-notices");
  const preview = document.getElementById("notice-preview");
  const bell = () => document.getElementById("notification-bell");

  function setPreview(open, restoreFocus = false) {
    if (!preview || preview.hidden === !open) return;
    if (open) {
      closeAccount();
      setDrawer(false);
      preview.querySelector("[hx-get]").dispatchEvent(new Event("preview"));
    }
    preview.hidden = !open;
    bell()?.setAttribute("aria-expanded", String(open));
    if (restoreFocus) bell()?.focus();
  }

  // The unread counter is replaced by HTMX. Keep its popup and event handlers stable.
  notices?.addEventListener("htmx:afterSwap", () => {
    bell()?.setAttribute("aria-expanded", String(!preview.hidden));
  });
  notices?.addEventListener("click", event => {
    if (!event.target.closest("#notification-bell") || !preview.hidden ||
        event.ctrlKey || event.metaKey || event.shiftKey || !window.htmx) return;
    event.preventDefault();
    setPreview(true);
  });

  // A click on an already hovered avatar keeps the menu open until the next toggle.
  let accountOpenedByHover = false;
  account?.querySelector("summary").addEventListener("click", event => {
    if (accountOpenedByHover && account.open && event.detail > 0) event.preventDefault();
    accountOpenedByHover = false;
  });

  function hoverMenu(element, show, hide) {
    if (!element) return;
    let timer;
    element.addEventListener("pointerenter", event => {
      clearTimeout(timer);
      if (event.pointerType === "mouse") timer = setTimeout(show, 110);
    });
    element.addEventListener("pointerleave", event => {
      clearTimeout(timer);
      if (event.pointerType === "mouse") {
        timer = setTimeout(() => {
          if (!element.matches(":focus-within")) hide();
        }, 180);
      }
    });
    element.addEventListener("click", () => clearTimeout(timer));
    element.addEventListener("focusout", event => {
      if (event.relatedTarget && !element.contains(event.relatedTarget)) hide();
    });
    document.addEventListener("keydown", () => clearTimeout(timer));
  }
  hoverMenu(account, () => {
    if (!account.open) accountOpenedByHover = true;
    account.open = true;
  }, () => closeAccount());
  hoverMenu(notices, () => setPreview(true), () => setPreview(false));
  if (menuToggle && siteDrawer) {
    menuToggle.addEventListener("click", () => {
      const open = menuToggle.getAttribute("aria-expanded") === "true";
      closeAccount();
      setDrawer(!open);
    });
    matchMedia("(min-width: 51rem)").addEventListener("change", () => setDrawer(false));
  }

  account?.addEventListener("toggle", () => {
    if (account.open) {
      setPreview(false);
      setDrawer(false);
    }
    if (!account.open) accountOpenedByHover = false;
    if (scrim) scrim.hidden = !account.open;
  });
  account?.querySelector(".site-user-close")?.addEventListener("click", () => closeAccount(true));
  scrim?.addEventListener("click", () => closeAccount(true));

  document.addEventListener("click", event => {
    if (catalogFilters?.open && !catalogFilters.contains(event.target)) catalogFilters.open = false;
    if (!account?.contains(event.target)) closeAccount();
    if (!notices?.contains(event.target)) setPreview(false);
    if (!siteDrawer?.contains(event.target) && !menuToggle?.contains(event.target)) setDrawer(false);
  });

  // Back/forward bfcache may restore a gallery from before a change on another page.
  window.addEventListener("pageshow", event => {
    if (event.persisted && (!storage || lastChange !== (storage.getItem("cq-tracker-change") || "v0")) &&
        document.querySelector(".cq-bookmark-wrap, .cq-track-button, .tracker-page, .calendar-page")) {
      location.reload();
    }
  });

  body.addEventListener("htmx:afterSwap", ({ detail }) => {
    if (!detail.target?.matches(".cq-bookmark-wrap")) return;
    const bookmark = document.getElementById(detail.target.id);
    const card = bookmark?.closest(".cq-participation");
    if (card && bookmark.querySelector("button")) {
      const removed = !bookmark.querySelector(".is-tracked");
      card.querySelector(".cq-plan-details").hidden = removed;
      card.classList.toggle("is-removed", removed);
    }
    if (document.activeElement === body) {
      document.getElementById(detail.target.id)?.querySelector(".cq-bookmark-btn, [role=alert]")?.focus({ preventScroll: true });
    }
  });

  // Clicking a label briefly focuses the enclosing #content before its input.
  // Close on focus moving to another control, not on this intermediate step.
  document.addEventListener("focusin", event => {
    if (catalogFilters?.open && !catalogFilters.contains(event.target) &&
        !event.target.contains(catalogFilters)) catalogFilters.open = false;
  });

  body.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    if (catalogFilters?.open) {
      catalogFilters.open = false;
      catalogFilters.querySelector("summary").focus();
    }
    if (account?.open) closeAccount(true);
    setPreview(false, true);
    if (siteDrawer?.classList.contains("is-open")) {
      setDrawer(false);
      menuToggle.focus();
    }
  });
})();

// Offer a shortcut only after scrolling through a long activity list.
(function () {
  const topLink = document.querySelector('.cq-back-top');
  if (!topLink) return;
  function updateShortcut() {
    topLink.hidden = window.scrollY < window.innerHeight;
  }
  window.addEventListener('scroll', updateShortcut, { passive: true });
  window.addEventListener('resize', updateShortcut);
  updateShortcut();
})();

// Only lock a valid announcement while its native form submission is in flight.
(function () {
  const form = document.querySelector('.submit-announcement-page form[action="/submit/text"]');
  if (!form) return;
  const submit = form.querySelector('button[type="submit"]');
  const label = submit.querySelector('.cq-line');
  const idle = label.textContent;
  form.addEventListener('submit', function (event) {
    if (event.defaultPrevented) return;
    if (submit.disabled) {
      event.preventDefault();
      return;
    }
    submit.disabled = true;
    label.textContent = 'Đang phân tích…';
  });
  window.addEventListener('pageshow', function () {
    submit.disabled = false;
    label.textContent = idle;
  });
})();
