"use strict";
// Asking the LLM takes a while: say so, and keep the button from being pressed twice.
(() => {
  for (const form of document.querySelectorAll("form[data-wait]")) {
    const waiting = (busy) => {
      form.querySelector(".wait").hidden = !busy;
      for (const button of form.querySelectorAll("button")) button.disabled = busy;
    };
    // "Calculer" answers at once; only a request to the LLM is worth a spinner
    form.addEventListener("submit", ({ submitter }) => {
      if (form.querySelector("[formaction]") && !submitter?.hasAttribute("formaction")) return;
      setTimeout(() => waiting(true));
    });
    addEventListener("pageshow", () => waiting(false)); // back to a page kept in memory
  }
})();
