// Filter nach Art des Beitrags. Ohne JavaScript zeigt die Seite einfach alle Beiträge.
(function () {
  "use strict";
  const box = document.getElementById("kind-filter");
  if (!box) return;
  const chips = Array.from(box.querySelectorAll(".chip"));
  const items = Array.from(document.querySelectorAll("li.item"));
  function apply() {
    const active = new Set(chips.filter((c) => c.getAttribute("aria-pressed") === "true").map((c) => c.dataset.kind));
    items.forEach((item) => (item.hidden = !active.has(item.dataset.kind)));
    document.querySelectorAll("section.month").forEach((s) => {
      s.hidden = !s.querySelector("li.item:not([hidden])");
    });
  }
  chips.forEach((chip) =>
    chip.addEventListener("click", () => {
      chip.setAttribute("aria-pressed", chip.getAttribute("aria-pressed") === "true" ? "false" : "true");
      apply();
    })
  );
  box.hidden = false;
})();
