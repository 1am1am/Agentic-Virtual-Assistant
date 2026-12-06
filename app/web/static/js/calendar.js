/* Accessible modal and HTMX synchronization for the month-view calendar (Plan 5). */
(function () {
  "use strict";

  const modal = document.getElementById("calendar-modal");
  const dialog = document.getElementById("calendar-modal-dialog");
  const modalBody = document.getElementById("calendar-modal-body");
  if (!modal || !dialog || !modalBody) return;

  let lastTrigger = null;

  function focusableInside(root) {
    return Array.from(
      root.querySelectorAll(
        'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
      )
    ).filter(el => el.offsetParent !== null || el === document.activeElement);
  }

  function openModal() {
    modal.hidden = false;
    const focusables = focusableInside(dialog);
    if (focusables.length > 0) {
      focusables[0].focus();
    } else {
      dialog.focus();
    }
  }

  function closeModal() {
    if (modal.hidden) return;
    modal.hidden = true;
    modalBody.innerHTML = "";
    const target = lastTrigger;
    lastTrigger = null;
    if (target && document.contains(target)) {
      target.focus();
    } else {
      document.getElementById("calendar-grid-region")?.focus();
    }
  }

  document.body.addEventListener("htmx:beforeRequest", event => {
    if (event.detail?.target === modalBody && modal.hidden) {
      lastTrigger = event.detail.elt || document.activeElement;
    }
  });

  document.body.addEventListener("htmx:afterSwap", event => {
    if (event.detail?.target === modalBody && modalBody.innerHTML.trim() !== "") {
      openModal();
    }
  });

  modal.addEventListener("click", event => {
    if (event.target.closest("[data-modal-close]")) {
      event.preventDefault();
      closeModal();
    }
  });

  document.addEventListener("keydown", event => {
    if (modal.hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeModal();
      return;
    }
    if (event.key === "Tab") {
      const focusables = focusableInside(dialog);
      if (focusables.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  });

  function refreshGrid() {
    const region = document.getElementById("calendar-grid-region");
    const shell = region?.querySelector(".cq-cal-shell");
    const canonicalUrl = shell?.dataset.canonicalUrl;
    if (region && canonicalUrl && window.htmx) {
      window.htmx.ajax("GET", canonicalUrl, { target: "#calendar-grid-region", swap: "innerHTML" });
    }
  }

  for (const evt of ["participationChanged", "calendarChanged", "busySlotsChanged"]) {
    document.body.addEventListener(evt, refreshGrid);
  }
})();
