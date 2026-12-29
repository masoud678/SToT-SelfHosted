// First-run setup. The token may arrive in the URL fragment (never sent to the server); it is removed from the address bar.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var frag = new URLSearchParams(location.hash.slice(1)).get("token") || "";
  if (frag) { $("sToken").value = frag; history.replaceState(null, "", "/setup"); }
  function sync() { $("sBtn").disabled = !$("sTerms").checked; }
  $("sTerms").addEventListener("change", sync);
  function fail(msg) { var e = $("sError"); e.textContent = msg; e.hidden = false; }
  $("setupForm").addEventListener("submit", function (ev) {
    ev.preventDefault();
    $("sError").hidden = true;
    var email = $("sEmail").value.trim(), p1 = $("sPass").value;
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return fail("Enter a valid email address.");
    if (p1.length < 12) return fail("Use at least 12 characters for the password.");
    if (p1 !== $("sPass2").value) return fail("The two passwords are not the same.");
    $("sBtn").disabled = true;
    fetch("/api/local/setup", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: email, password: p1, setup_token: $("sToken").value.trim(), accept_terms: $("sTerms").checked })
    }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (res.ok) { location.replace("/#home"); return; }
        fail(res.d.message || "Setup failed."); sync();
      })
      .catch(function () { fail("Network error. Is the server running?"); sync(); });
  });
})();
