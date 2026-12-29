// Mandatory admin two-factor page. The server decides everything; this only calls the API.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var csrf = null;

  function api(method, path, body) {
    var o = { method: method, credentials: "same-origin", headers: {} };
    if (csrf) o.headers["X-CSRF-Token"] = csrf;
    if (body) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(body); }
    return fetch(path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) { if (!r.ok) throw new Error(d.message || "Request failed"); return d; });
    });
  }
  function msg(t) { $("msg").textContent = t; }

  function startEnroll() {
    $("enroll").hidden = false;
    api("POST", "/api/admin/2fa/enroll/start").then(function (d) {
      $("secret").textContent = d.secret.replace(/(.{4})/g, "$1 ").trim();
      $("otpLink").setAttribute("href", d.uri);
    }).catch(function (e) { msg(e.message); });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var logout = document.createElement("button");
    logout.type = "button";
    logout.textContent = "Sign out";
    logout.className = "small";
    logout.addEventListener("click", function () {
      api("POST", "/api/admin/logout", {}).then(function () {
        location.replace("/admin/login");
      }).catch(function () {
        alert("Sign-out failed. Reload and try again.");
      });
    });
    document.querySelector(".admin-top").appendChild(logout);

    api("GET", "/api/admin/session").then(function (me) {
      csrf = me.csrf_token;
      return api("GET", "/api/admin/2fa/status");
    }).then(function (st) {
      if (st.verified) { location.replace("/admin"); return; }
      if (st.enrolled) { $("verify").hidden = false; $("verifyCode").focus(); } else startEnroll();
    }).catch(function (e) { msg(e.message); });

    $("enrollForm").addEventListener("submit", function (ev) {
      ev.preventDefault();
      api("POST", "/api/admin/2fa/enroll/confirm", { code: $("enrollCode").value }).then(function (d) {
        $("enroll").hidden = true; $("recovery").hidden = false; msg("");
        d.recovery_codes.forEach(function (c) { var li = document.createElement("li"); li.textContent = c; $("codes").appendChild(li); });
      }).catch(function (e) { msg(e.message); });
    });
    $("verifyForm").addEventListener("submit", function (ev) {
      ev.preventDefault();
      api("POST", "/api/admin/2fa/verify", { code: $("verifyCode").value }).then(function () { location.replace("/admin"); })
        .catch(function (e) { msg(e.message); $("verifyCode").value = ""; });
    });
  });
})();
