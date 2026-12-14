(function () {
  "use strict";
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ---- stage map: the panel is cloned from the text list, so the text exists once ---- */
  document.querySelectorAll("details.stagelist-wrap").forEach(function (d) { d.open = false; });
  var map = document.querySelector(".mapsvg");
  var panel = map && document.getElementById(map.id.replace(/-map$/, "-panel"));
  var items = document.querySelectorAll("#stagelist > li");
  if (map && panel && items.length) {
    var links = Array.prototype.slice.call(map.querySelectorAll("a[data-stage]"));
    var select = function (key, focusPanel) {
      var src = null;
      items.forEach(function (li) { if (li.getAttribute("data-stage") === key) { src = li; } });
      if (!src) { return; }
      links.forEach(function (a) {
        if (a.getAttribute("data-stage") === key) { a.setAttribute("aria-current", "true"); }
        else { a.removeAttribute("aria-current"); }
      });
      items.forEach(function (li) { li.style.fontWeight = ""; });
      panel.innerHTML = "";
      Array.prototype.forEach.call(src.children, function (c) { panel.appendChild(c.cloneNode(true)); });
      if (focusPanel) { panel.focus({ preventScroll: true }); }
    };
    links.forEach(function (a, i) {
      a.addEventListener("click", function (ev) {
        ev.preventDefault();
        select(a.getAttribute("data-stage"), false);
      });
      a.addEventListener("keydown", function (ev) {
        var j = ev.key === "ArrowDown" ? i + 1 : ev.key === "ArrowUp" ? i - 1 : -1;
        if (j >= 0 && j < links.length) { ev.preventDefault(); links[j].focus(); }
        if (ev.key === " ") { ev.preventDefault(); select(a.getAttribute("data-stage"), false); }
      });
    });
    var m = /^#s-(.+)$/.exec(location.hash);
    select(m ? m[1] : links[0].getAttribute("data-stage"), false);
  }

  /* ---- merge train animation ---- */
  var svg = document.getElementById("train-svg");
  var steps = document.querySelectorAll("#trainsteps > li");
  if (svg && steps.length) {
    var cap = document.getElementById("t-cap");
    var state = document.getElementById("train-state");
    var gate = document.getElementById("train-gate");
    var main = document.getElementById("train-main");
    var mainT = document.getElementById("train-main-t");
    var prs = {};
    svg.querySelectorAll(".pr").forEach(function (g) { prs[g.getAttribute("data-pr")] = g; });
    var cur = -1, timer = null;
    var prState = [
      { A: "", B: "", C: "" },
      { A: "ok", B: "ok", C: "ok" },
      { A: "ok", B: "ok", C: "ok" },
      { A: "ok", B: "ok", C: "ok" },
      { A: "ok", B: "bad", C: "ok" },
      { A: "ok", B: "out", C: "ok" },
      { A: "ok", B: "out", C: "ok" },
      { A: "ok", B: "out", C: "ok" },
      { A: "ok", B: "out", C: "ok" }
    ];
    var prText = ["approved", "precheck ok", "precheck ok", "precheck ok", "precheck ok", "precheck ok", "precheck ok", "precheck ok", "precheck ok"];
    var gateClass = ["", "", "run", "red", "red", "", "run", "green", "green"];
    var render = function (n) {
      cur = n;
      Object.keys(prs).forEach(function (k) {
        var cls = prState[n][k] || "";
        prs[k].setAttribute("class", "pr " + cls);
        var t = prs[k].querySelector(".prs");
        t.textContent = (k === "B" && n >= 4) ? (n === 4 ? "fails the gate" : "dropped") : prText[n];
      });
      gate.setAttribute("class", "gate " + gateClass[n]);
      var s = steps[n];
      state.textContent = s.getAttribute("data-gate");
      state.setAttribute("class", "state" + (gateClass[n] === "red" ? " red" : gateClass[n] === "green" ? " green" : ""));
      mainT.textContent = s.getAttribute("data-main");
      main.setAttribute("class", "main" + (n === steps.length - 1 ? " done" : ""));
      cap.textContent = "Step " + (n + 1) + " of " + steps.length + ". " + s.textContent;
      steps.forEach(function (li, i) {
        if (i === n) { li.setAttribute("aria-current", "step"); li.style.fontWeight = "700"; }
        else { li.removeAttribute("aria-current"); li.style.fontWeight = ""; }
      });
    };
    var stop = function () {
      if (timer) { clearInterval(timer); timer = null; }
      auto.setAttribute("aria-pressed", "false");
      auto.textContent = "Auto play";
    };
    var next = function () { if (cur < steps.length - 1) { render(cur + 1); return true; } return false; };
    var next_btn = document.getElementById("t-next");
    var prev_btn = document.getElementById("t-prev");
    var auto = document.getElementById("t-auto");
    var reset = document.getElementById("t-reset");
    next_btn.addEventListener("click", function () { stop(); next(); });
    prev_btn.addEventListener("click", function () { stop(); if (cur > 0) { render(cur - 1); } });
    reset.addEventListener("click", function () { stop(); render(0); });
    if (reduced) {
      auto.disabled = true;
      document.getElementById("t-note").hidden = false;
    } else {
      auto.addEventListener("click", function () {
        if (timer) { stop(); return; }
        if (cur >= steps.length - 1) { render(0); }
        auto.setAttribute("aria-pressed", "true");
        auto.textContent = "Pause";
        timer = setInterval(function () { if (!next()) { stop(); } }, 2200);
      });
    }
    render(0);
    cap.textContent = "Press Step to start. " + steps[0].textContent;
  }
})();
