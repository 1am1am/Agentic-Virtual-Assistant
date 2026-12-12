(() => {
  const result = document.getElementById("assistant-result");
  if (!result) return;
  document.body.addEventListener("htmx:beforeRequest", ({ detail }) => {
    if (detail.target === result) result.setAttribute("aria-busy", "true");
  });
  document.body.addEventListener("htmx:afterRequest", ({ detail }) => {
    if (detail.target === result) result.setAttribute("aria-busy", "false");
  });
  result.addEventListener("htmx:afterSwap", () => {
    result.setAttribute("aria-busy", "false");
    result.querySelector("[data-assistant-heading]")?.focus();
  });
})();
