"use strict";
// Asking the LLM takes a while: say so, and keep the button from being pressed twice.
(() => {
  for (const form of document.querySelectorAll("form[data-wait]")) {
    const waiting = (busy) => {
      form.querySelector(".wait").hidden = !busy;
      form.querySelector("button").disabled = busy;
    };
    form.addEventListener("submit", () => waiting(true));
    addEventListener("pageshow", () => waiting(false)); // back to a page kept in memory
  }
})();
