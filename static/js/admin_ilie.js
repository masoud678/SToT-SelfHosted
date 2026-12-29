// Admin-only ILIE JSON export and analytics panel. All authorization is on the server; text is inserted with textContent.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  if (!$("ilieExport")) return;
  var csrf = null;

  function api(method, path, body, raw) {
    var o = { method: method, credentials: "same-origin", headers: {} };
    if (csrf) o.headers["X-CSRF-Token"] = csrf;
    if (body) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(body); }
    return fetch(path, o).then(function (r) {
      if (raw && r.ok) return r;
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.message || "Request failed") + (d.errors ? " (" + d.errors.slice(0, 3).join("; ") + ")" : ""));
        return d;
      });
    });
  }
  function filters() {
    return { stream: $("ieStream").value, date_from: $("ieFrom").value, date_to: $("ieTo").value,
             category: $("ieCategory").value, performance: $("iePerf").value || null };
  }
  function say(m) { $("ieStatus").textContent = m; }
  function cell(tr, t) { var td = document.createElement("td"); td.textContent = t; tr.appendChild(td); }

  function preview() {
    say("Checking…");
    return api("POST", "/api/admin/ilie/export/preview", filters()).then(function (d) {
      say("Export status: " + d.status + " · " + d.counts.total + " records (" + d.counts.authorized_account_analytics + " authorized, " +
          d.counts.research_consent_records + " research) · " + Math.round(d.bytes / 1024) + " KB · schema " + d.schema_version +
          (d.validation_errors.length ? " · errors: " + d.validation_errors.slice(0, 3).join("; ") : ""));
    }).catch(function (e) { say(e.message); });
  }
  function download() {
    var body = filters(); body.confirm = $("ieConfirm").value;
    say("Preparing…");
    api("POST", "/api/admin/ilie/export/download", body, true).then(function (r) {
      var n = r.headers.get("X-Record-Count"), st = r.headers.get("X-Export-Status");
      return r.blob().then(function (b) {
        var a = document.createElement("a"); a.href = URL.createObjectURL(b);
        a.download = (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "") || [0, "stot-ilie-export.json"])[1];
        document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
        say("Downloaded " + n + " records · status " + st);
      });
    }).catch(function (e) { say(e.message); });
  }
  function learning() {
    return api("GET", "/api/admin/ilie/analytics").then(function (d) {
      var s = d.status;
      $("ieLearning").textContent = s.model_kind + " · " + s.samples + " samples (need " + s.min_records_required + ") · active: " + (s.active_version || "none") + " · " + s.claim;
      var tb = $("ieVersions"); tb.textContent = "";
      s.versions.forEach(function (v) {
        var tr = document.createElement("tr"), auc = v.metrics && v.metrics.candidate ? v.metrics.candidate.auc : "–";
        cell(tr, v.id); cell(tr, v.status); cell(tr, v.samples); cell(tr, auc);
        cell(tr, v.gate.passed ? "passed" : (v.gate.reasons[0] || "rejected")); tb.appendChild(tr);
      });
    }).catch(function (e) { $("ieLearning").textContent = e.message; });
  }
  function act(path, body, msg) {
    return api("POST", path, body || {}).then(function () { say(msg); return learning(); }).catch(function (e) { say(e.message); });
  }

  $("iePreview").addEventListener("click", preview);
  $("ieDownload").addEventListener("click", download);
  $("ieAnalyze").addEventListener("click", function () { act("/api/admin/ilie/analytics/analyze", {}, "Analysis updated (new records only)."); });
  $("ieEvaluate").addEventListener("click", function () { act("/api/admin/ilie/analytics/evaluate", {}, "Candidate evaluated; see the table for the gate verdict."); });
  $("iePromote").addEventListener("click", function () {
    var c = $("ieLpConfirm").value, v = c.indexOf("PROMOTE ") === 0 ? c.slice(8).trim() : "";
    act("/api/admin/ilie/analytics/promote", { confirm: c, version: v }, "Version promoted.");
  });
  $("ieRollback").addEventListener("click", function () { act("/api/admin/ilie/analytics/rollback", { confirm: $("ieLpConfirm").value }, "Rolled back."); });

  api("GET", "/api/admin/session").then(function (me) { csrf = me.csrf_token; learning(); }).catch(function () {});
})();
