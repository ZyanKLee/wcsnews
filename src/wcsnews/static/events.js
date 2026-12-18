// Filter und Karte der Terminseite. Ohne JavaScript zeigt die Seite einfach alle Termine.
// Der Zustand steht in der Adresse (#tage=30&stadt=…), damit man gefilterte Ansichten teilen kann.
(function () {
  "use strict";
  const form = document.getElementById("filters");
  if (!form) return;
  const places = JSON.parse(document.getElementById("places").textContent);
  const items = Array.from(document.querySelectorAll("li.event"));
  const days = Array.from(document.querySelectorAll("section.day"));
  const chips = Array.from(form.querySelectorAll(".chip"));
  const allTypes = chips.map((c) => c.dataset.type);
  const defaults = { tage: "30", stadt: "", km: "0", q: "", typ: allTypes.join(","), karte: "0" };
  let map = null;
  let markers = null;

  function today() {
    const d = new Date();
    return new Date(d.getFullYear(), d.getMonth(), d.getDate());
  }

  function parseDay(iso) {
    const [y, m, d] = iso.split("-").map(Number);
    return new Date(y, m - 1, d);
  }

  // Entfernung in km zwischen zwei Punkten [lat, lon]
  function distance(a, b) {
    const rad = Math.PI / 180;
    const dLat = (b[0] - a[0]) * rad;
    const dLon = (b[1] - a[1]) * rad;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[0] * rad) * Math.cos(b[0] * rad) * Math.sin(dLon / 2) ** 2;
    return 12742 * Math.asin(Math.sqrt(h));
  }

  function readState() {
    const state = Object.assign({}, defaults);
    new URLSearchParams(location.hash.slice(1)).forEach((value, key) => {
      if (key in state) state[key] = value;
    });
    return state;
  }

  function currentState() {
    return {
      tage: form.tage.value,
      stadt: form.stadt.value,
      km: form.km.value,
      q: form.q.value.trim(),
      typ: chips.filter((c) => c.getAttribute("aria-pressed") === "true").map((c) => c.dataset.type).join(","),
      karte: map && !document.getElementById("map-box").hidden ? "1" : "0",
    };
  }

  function writeState(state) {
    const params = new URLSearchParams();
    Object.keys(state).forEach((key) => {
      if (state[key] !== defaults[key]) params.set(key, state[key]);
    });
    const hash = params.toString();
    history.replaceState(null, "", hash ? "#" + hash : location.pathname + location.search);
  }

  function showState(state) {
    form.tage.value = state.tage;
    form.stadt.value = Array.from(form.stadt.options).some((o) => o.value === state.stadt) ? state.stadt : "";
    form.km.value = state.km;
    form.q.value = state.q;
    const active = new Set(state.typ.split(","));
    chips.forEach((c) => c.setAttribute("aria-pressed", active.has(c.dataset.type) ? "true" : "false"));
  }

  function matches(item, state, first, last, centre) {
    const day = parseDay(item.dataset.day);
    const end = parseDay(item.dataset.end || item.dataset.day);
    if (end < first || (last && day > last)) return false;
    if (!state.typ.split(",").includes(item.dataset.type)) return false;
    if (state.stadt) {
      const city = item.dataset.city;
      const km = Number(state.km);
      if (city !== state.stadt) {
        if (!km || !centre || !places[city] || distance(centre, places[city]) > km) return false;
      }
    }
    if (state.q && !item.textContent.toLowerCase().includes(state.q.toLowerCase())) return false;
    return true;
  }

  function apply() {
    const state = currentState();
    form.km.disabled = !state.stadt || !places[state.stadt];
    const first = today();
    const span = Number(state.tage);
    const last = span ? new Date(first.getFullYear(), first.getMonth(), first.getDate() + span - 1) : null;
    const centre = places[state.stadt];
    let count = 0;
    items.forEach((item) => {
      const show = matches(item, state, first, last, centre);
      item.hidden = !show;
      if (show) count++;
    });
    days.forEach((section) => {
      section.hidden = !section.querySelector("li.event:not([hidden])");
    });
    document.getElementById("count").textContent = count === 1 ? "1 Termin" : count + " Termine";
    document.getElementById("empty").hidden = count > 0;
    writeState(state);
    drawMap();
  }

  // --- Karte ---

  function openMap() {
    const box = document.getElementById("map-box");
    box.hidden = false;
    document.getElementById("map-toggle").textContent = "Karte ausblenden";
    document.getElementById("map-toggle").setAttribute("aria-expanded", "true");
    if (!map) {
      map = L.map("map", { scrollWheelZoom: false });
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 18,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a>',
      }).addTo(map);
      markers = L.layerGroup().addTo(map);
      map.setView([51.2, 10.4], 6);
    }
    map.invalidateSize();
  }

  function closeMap() {
    document.getElementById("map-box").hidden = true;
    document.getElementById("map-toggle").textContent = "Karte zeigen";
    document.getElementById("map-toggle").setAttribute("aria-expanded", "false");
  }

  function popup(city, list) {
    const box = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = city + (list.length === 1 ? ": 1 Termin" : ": " + list.length + " Termine");
    box.appendChild(title);
    const ul = document.createElement("ul");
    list.slice(0, 8).forEach((item) => {
      const li = document.createElement("li");
      const link = document.createElement("a");
      const source = item.querySelector("a.title");
      link.href = source.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = source.childNodes[0].textContent + " ";
      const hint = document.createElement("span");
      hint.className = "sr-only";
      hint.textContent = "(öffnet in neuem Tab)";
      link.appendChild(hint);
      const day = item.dataset.day.split("-").reverse().join(".");
      li.append(day + " ", link);
      ul.appendChild(li);
    });
    if (list.length > 8) {
      const more = document.createElement("li");
      more.textContent = "… und " + (list.length - 8) + " weitere";
      ul.appendChild(more);
    }
    box.appendChild(ul);
    return box;
  }

  function drawMap() {
    if (!map || document.getElementById("map-box").hidden) return;
    markers.clearLayers();
    const byCity = {};
    items.forEach((item) => {
      if (item.hidden || !places[item.dataset.city]) return;
      (byCity[item.dataset.city] = byCity[item.dataset.city] || []).push(item);
    });
    const points = [];
    Object.keys(byCity).forEach((city) => {
      const list = byCity[city];
      const where = places[city];
      points.push(where);
      L.circleMarker(where, {
        radius: 6 + 3 * Math.sqrt(list.length),
        color: "#a3341f",
        weight: 2,
        fillOpacity: 0.45,
      })
        .bindTooltip(city + " (" + list.length + ")")
        .bindPopup(popup(city, list))
        .addTo(markers);
    });
    if (points.length === 1) map.setView(points[0], 10);
    else if (points.length) map.fitBounds(points, { padding: [30, 30], maxZoom: 10 });
  }

  // --- Bedienung ---

  form.hidden = false;
  form.addEventListener("submit", (e) => e.preventDefault());
  form.addEventListener("input", apply);
  form.addEventListener("change", apply);
  chips.forEach((chip) =>
    chip.addEventListener("click", () => {
      chip.setAttribute("aria-pressed", chip.getAttribute("aria-pressed") === "true" ? "false" : "true");
      apply();
    })
  );
  document.getElementById("reset").addEventListener("click", () => {
    const keepMap = currentState().karte;
    showState(Object.assign({}, defaults));
    apply();
    if (keepMap === "1") openMap(), drawMap(), writeState(currentState());
  });
  document.getElementById("map-toggle").addEventListener("click", () => {
    if (map && !document.getElementById("map-box").hidden) closeMap();
    else openMap();
    apply();
  });

  // Beim Laden und wenn jemand eine andere gefilterte Adresse öffnet
  function load() {
    const state = readState();
    showState(state);
    if (state.karte === "1") openMap();
    else if (map) closeMap();
    apply();
  }
  window.addEventListener("hashchange", load);
  load();
})();
