"use strict";
// Applies the filters of the operations list as soon as one is chosen. Without scripts
// the "Filtrer" button stays and does the same.
(() => {
  const form = document.querySelector("form.filters");
  if (!form) return;
  form.querySelector("button").hidden = true;
  form.addEventListener("change", ({ target }) => {
    // A date being typed goes through years such as 0002: wait for a plausible one.
    if (target.type === "date" && target.value && target.value < "1900") return;
    form.requestSubmit();
  });
})();
