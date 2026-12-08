"use strict";
// Choosing rent or a loan ticks "administrative survival"; the box can still be unticked.
(() => {
  for (const select of document.querySelectorAll("select[data-ties]")) {
    select.addEventListener("change", () => {
      if (select.dataset.ties.split(" ").includes(select.value)) {
        select.closest("tr").querySelector('input[name="survival"]').checked = true;
      }
    });
  }
})();
