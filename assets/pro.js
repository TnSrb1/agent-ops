(function () {
  var cfg = window.SITE_CONFIG || {};
  function real(v) { return typeof v === "string" && v !== "" && v.indexOf("{{") === -1; }
  document.querySelectorAll("[data-price]").forEach(function (el) {
    var v = cfg["PRICE_" + el.getAttribute("data-price")];
    if (real(v)) { el.textContent = v; }
  });
  document.querySelectorAll("[data-buy]").forEach(function (el) {
    var k = el.getAttribute("data-buy");
    var v = cfg["BUY_URL_" + k];
    if (real(v) && /^https:\/\//.test(v)) {
      el.setAttribute("href", v);
      el.textContent = "Buy " + el.textContent.replace(/^Ask about /, "");
    }
  });
})();
