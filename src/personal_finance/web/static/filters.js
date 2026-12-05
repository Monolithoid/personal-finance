"use strict";
// Operations list. Without scripts everything still works: the "Filtrer" button stays
// and a decision brings the page back at its top.
(() => {
  const form = document.querySelector("form.filters");
  if (!form) return;
  form.querySelector("button").hidden = true;
  form.addEventListener("change", ({ target }) => {
    // A date being typed goes through years such as 0002: wait for a plausible one.
    if (target.type === "date" && target.value && target.value < "1900") return;
    form.requestSubmit();
  });

  // Deciding on proposals reloads the list: come back where the owner was reading.
  const KEY = "list-position";
  const position = sessionStorage.getItem(KEY);
  sessionStorage.removeItem(KEY);
  const address = new URL(location.href);
  if (address.searchParams.has("did")) {
    if (position !== null) scrollTo(0, Number(position));
    address.searchParams.delete("did"); // a later reload must not repeat the message
    address.searchParams.delete("done");
    history.replaceState(null, "", address);
  }
  document.querySelector("form.decide")?.addEventListener("submit", () => {
    sessionStorage.setItem(KEY, String(scrollY));
  });
})();
