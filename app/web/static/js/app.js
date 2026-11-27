/* App-wide behaviour. Owner: M1 | Status: implemented (T1.7 chunk B)
   No framework, no build step. HTMX itself is configured in base.html (<meta name="htmx-config">: 4xx/5xx responses
   are swapped so 422 form errors and error fragments show up). This file only reports requests that never got an answer.
   Messages are Vietnamese texts kept in data-* attributes of #flash-region (base.html) and are inserted with
   textContent, never innerHTML. */
(function () {
  "use strict";

  function report(key) {
    var region = document.getElementById("flash-region");
    if (!region || !region.dataset[key]) {
      return;
    }
    var old = region.querySelectorAll(".flash-client");
    for (var i = 0; i < old.length; i++) {
      old[i].remove();
    }
    var box = document.createElement("div");
    box.className = "flash flash-error flash-client";
    box.setAttribute("role", "alert");
    var icon = document.createElement("span");
    icon.className = "flash-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "\u2715";
    var text = document.createElement("span");
    text.className = "flash-text";
    text.textContent = region.dataset[key];
    box.appendChild(icon);
    box.appendChild(text);
    region.appendChild(box);
  }

  document.body.addEventListener("htmx:sendError", function () {
    report("networkError");
  });
  document.body.addEventListener("htmx:timeout", function () {
    report("timeout");
  });
})();
