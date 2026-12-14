document.querySelectorAll(".cq-profile-choice details").forEach(group => {
  const summary = group.querySelector("summary");
  group.addEventListener("toggle", () => {
    if (!group.open) return;
    const rect = summary.getBoundingClientRect();
    const below = window.innerHeight - rect.bottom;
    const height = group.querySelector("fieldset").offsetHeight + 8;
    group.classList.toggle("is-above", below < height && rect.top > below);
  });
  group.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !group.open) return;
    group.open = false;
    summary.focus();
  });
  for (const type of ["click", "focusin"]) {
    document.addEventListener(type, event => {
      if (group.open && !group.contains(event.target)) group.open = false;
    });
  }
  group.addEventListener("change", () => {
    const selected = Array.from(group.querySelectorAll("input:checked"), input => input.labels[0].textContent.trim());
    summary.querySelector("span").textContent = selected.join(", ") || "— Chưa chọn —";
  });
});
