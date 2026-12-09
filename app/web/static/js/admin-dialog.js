// Native dialogs keep the underlying card in place and contain keyboard focus.
(() => {
  function updateFields(dialog) {
    const action = dialog.querySelector("[data-status-action]")?.value;
    for (const panel of dialog.querySelectorAll("[data-for-action]")) {
      const selected = panel.dataset.forAction.split(" ").includes(action);
      panel.hidden = !selected;
      if (panel instanceof HTMLFieldSetElement) panel.disabled = !selected;
    }
  }

  function open(dialog, trigger) {
    updateFields(dialog);
    dialog.showModal();
    dialog.addEventListener("close", () => trigger.focus({ preventScroll: true }), { once: true });
    dialog.querySelector('[aria-invalid="true"]')?.focus();
  }

  for (const trigger of document.querySelectorAll("[data-admin-dialog]")) {
    const dialog = document.getElementById(trigger.dataset.adminDialog);
    trigger.addEventListener("click", () => open(dialog, trigger));
    dialog.addEventListener("change", (event) => {
      if (event.target.matches("[data-status-action]")) updateFields(dialog);
    });
    dialog.querySelector("[data-close-dialog]").addEventListener("click", () => dialog.close());
    if (dialog.hasAttribute("data-reopen")) {
      trigger.scrollIntoView({ block: "nearest" });
      open(dialog, trigger);
    }
  }
})();
