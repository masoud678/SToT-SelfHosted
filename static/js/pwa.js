/* PWA: service worker registration and update detection. */
(function () {
  "use strict";
  if (!("serviceWorker" in navigator)) return;

  function showUpdate(worker) {
    var t = document.getElementById("toast");
    if (!t) return;
    t.textContent = "";
    t.appendChild(document.createTextNode("Update available "));
    var b = document.createElement("button");
    b.type = "button"; b.className = "btn-chip"; b.textContent = "Reload";
    b.addEventListener("click", function () { worker.postMessage("skipWaiting"); });
    t.appendChild(b);
    t.hidden = false;
  }

  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(function (reg) {
      function watch(w) {
        w.addEventListener("statechange", function () {
          // "installed" with an existing controller = a new version is waiting.
          if (w.state === "installed" && navigator.serviceWorker.controller) showUpdate(w);
        });
      }
      if (reg.waiting && navigator.serviceWorker.controller) showUpdate(reg.waiting);
      reg.addEventListener("updatefound", function () { if (reg.installing) watch(reg.installing); });
      setInterval(function () { reg.update().catch(function () {}); }, 60 * 60 * 1000);
    }).catch(function () {});
    var reloaded = false;
    navigator.serviceWorker.addEventListener("controllerchange", function () {
      if (reloaded) return; reloaded = true; window.location.reload();
    });
  });
})();
