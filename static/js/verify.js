// Email sign-in confirmation. The token is in the URL fragment (never sent to the server
// in the page request). A button press is required so link scanners cannot use the token.
(function () {
  "use strict";
  var token = new URLSearchParams(location.hash.slice(1)).get("token") || "";
  history.replaceState(null, "", "/verify"); // drop the token from the address bar
  var btn = document.getElementById("vBtn"), title = document.getElementById("vTitle"), text = document.getElementById("vText");
  if (!token) {
    title.textContent = "Link not valid"; text.textContent = "This sign-in link is incomplete. Request a new one from the app.";
    btn.hidden = true; document.getElementById("vHome").hidden = false; return;
  }
  btn.addEventListener("click", function () {
    btn.disabled = true;
    fetch("/api/auth/email/verify", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token })
    }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (res.ok) { title.textContent = "You're signed in"; text.textContent = "Redirecting…"; location.replace("/#home"); return; }
        title.textContent = "Sign-in failed"; text.textContent = res.d.message || "This link is not valid.";
        btn.hidden = true; document.getElementById("vHome").hidden = false;
      })
      .catch(function () { btn.disabled = false; text.textContent = "Network error. Try again."; });
  });
})();
