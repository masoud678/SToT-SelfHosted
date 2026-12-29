// Owner dashboard (Mission 03.3). All authorization is on the server; this script only renders
// aggregates returned by /api/admin/*. All text is inserted with textContent.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var csrf = null;

  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === "text") n.textContent = attrs[k]; else if (k === "class") n.className = attrs[k]; else n.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (c) { n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  var toastT;
  function toast(m) { var t = $("toast"); t.textContent = m; t.hidden = false; clearTimeout(toastT); toastT = setTimeout(function () { t.hidden = true; }, 3500); }
  function num(n) { return n === null || n === undefined ? "–" : Number(n).toLocaleString(); }
  function pct(n) { return n === null || n === undefined ? "–" : n + "%"; }
  function mb(b) { return (b / 1048576).toFixed(b < 10485760 ? 2 : 0) + " MB"; }

  function api(method, path, body, raw) {
    var o = { method: method, credentials: "same-origin", headers: {} };
    if (csrf) o.headers["X-CSRF-Token"] = csrf;
    if (body) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(body); }
    return fetch(path, o).then(function (r) {
      if (raw && r.ok) return r;
      return r.json().catch(function () { return {}; }).then(function (d) { if (!r.ok) throw new Error(d.message || "Request failed"); return d; });
    });
  }

  function rows(table, pairs) {
    table.textContent = "";
    pairs.forEach(function (p) { table.appendChild(el("tr", null, [el("td", { text: p[0] }), el("td", { text: p[1] })])); });
  }

  function meter(id, valId, used, total, label) {
    var p = total ? Math.min(100, used / total * 100) : 0;
    var m = $(id);
    m.firstElementChild.style.width = p.toFixed(1) + "%";
    m.classList.toggle("is-high", p >= 85);
    m.setAttribute("role", "meter"); m.setAttribute("aria-valuenow", p.toFixed(0)); m.setAttribute("aria-valuemin", "0"); m.setAttribute("aria-valuemax", "100");
    m.title = label;
    $(valId).textContent = label;
  }

  function render(d) {
    $("generated").textContent = "Version " + d.version + " · updated " + new Date(d.generated_at).toLocaleString();
    var u = d.users, q = d.requests, r = d.research;
    $("kUsers").textContent = num(u.total); $("kUsersNote").textContent = num(u.signed_in_now) + " signed in now";
    $("kActive").textContent = num(u.active_30d); $("kActiveNote").textContent = num(u.active_7d) + " in last 7 days";
    $("kRequests").textContent = num(q.total); $("kRequestsNote").textContent = num(q.lifetime_successful) + " successful (all time)";
    $("kSuccess").textContent = pct(q.success_rate); $("kSuccessNote").textContent = num(q.completed) + " completed · " + num(q.failed) + " failed";
    $("kResearch").textContent = pct(r.participation_rate); $("kResearchNote").textContent = num(r.participants) + (r.participants === 1 ? " participant" : " participants");
    $("kRecords").textContent = num(r.storage.records); $("kRecordsNote").textContent = mb(r.storage.bytes) + " stored";

    rows($("reqTable"), [["Completed", num(q.completed)], ["Failed", num(q.failed)], ["Cancelled", num(q.cancelled)],
      ["Queued / running", num(q.queued) + " / " + num(q.running)], ["Videos transcribed", num(q.videos_completed)],
      ["Videos failed / skipped", num(q.videos_failed) + " / " + num(q.videos_skipped)],
      ["By source", Object.keys(q.by_source).map(function (k) { return k + " " + q.by_source[k]; }).join(" · ") || "–"]]);
    $("windowNote").textContent = d.window_note;

    var bars = $("langBars"); bars.textContent = "";
    var max = Math.max.apply(null, d.languages.map(function (x) { return x.count; }).concat([1]));
    if (!d.languages.length) bars.appendChild(el("li", { class: "muted small", text: "No completed transcripts yet." }));
    d.languages.forEach(function (x) {
      var fill = el("div", { class: "bar-fill" }); fill.style.width = (x.count / max * 100).toFixed(1) + "%";
      bars.appendChild(el("li", { title: x.language.toUpperCase() + ": " + x.count + " transcripts" }, [
        el("span", { text: x.language.toUpperCase() }), el("div", { class: "bar-track" }, [fill]), el("span", { class: "bar-val", text: num(x.count) })]));
    });

    var p = d.performance;
    rows($("perfTable"), [["Jobs measured", num(p.jobs_measured)], ["Median audio per job", p.median_audio_s === null ? "–" : p.median_audio_s + " s"],
      ["Median processing time", p.median_processing_s === null ? "–" : p.median_processing_s + " s"],
      ["Median real-time factor", p.median_real_time_factor === null ? "–" : p.median_real_time_factor + "×"],
      ["Whisper threads", String(p.whisper_threads)], ["Worker status", p.worker_waiting_reason ? "Paused: " + p.worker_waiting_reason : "Ready"]]);

    var s = d.system;
    meter("mCpu", "vCpu", s.cpu_percent, 100, s.cpu_percent.toFixed(0) + "% of " + s.cpu_count + " cores");
    meter("mRam", "vRam", s.ram_used_mb, s.ram_total_mb, num(s.ram_used_mb) + " / " + num(s.ram_total_mb) + " MB");
    meter("mDisk", "vDisk", s.disk_total_mb - s.disk_free_mb, s.disk_total_mb, num(s.disk_free_mb) + " MB free");
    $("sysNote").textContent = "App process " + num(s.process_rss_mb) + " MB RAM · app data " + s.data_dir_mb + " MB.";

    var st = r.storage;
    $("researchMeta").textContent = r.organization + " · " + r.purpose + " · policy v" + r.policy_version + " · retention " + st.retention_days +
      " days · oldest record " + (st.oldest_record_days === null ? "–" : st.oldest_record_days + " days") +
      " · acceptance among asked " + pct(r.acceptance_rate_of_asked);
    meter("mStore", "vStore", st.bytes, st.quota_bytes, mb(st.bytes) + " / " + mb(st.quota_bytes));
    var tb = $("catTable").tBodies[0]; tb.textContent = "";
    r.categories.forEach(function (c) {
      var status = c.enabled ? el("span", { class: "pill-on", text: "Enabled" }) : el("span", { class: "pill-off", text: c.prepared_only ? "Prepared only" : "Disabled" });
      tb.appendChild(el("tr", null, [el("td", { text: c.label }), el("td", null, [status]), el("td", { text: num(c.participants) })]));
    });

    var ft = $("flagTable").tBodies[0]; ft.textContent = "";
    Object.keys(d.flags).forEach(function (k) {
      var v = d.flags[k], cell;
      if (typeof v === "boolean") cell = el("span", { class: v ? (k === "EMERGENCY_STOP" ? "pill-warn" : "pill-on") : "pill-off", text: v ? "On" : "Off" });
      else cell = el("span", { text: String(v) });
      ft.appendChild(el("tr", null, [el("td", { text: k }), el("td", null, [cell])]));
    });

    var al = $("auditList"); al.textContent = "";
    d.audit.forEach(function (a) { al.appendChild(el("li", null, [el("span", { text: a.action.replace(/_/g, " ") }), el("time", { text: new Date(a.at).toLocaleString() })])); });
  }

  function load() { return api("GET", "/api/admin/metrics").then(render).catch(function (e) { $("generated").textContent = e.message; }); }

  function syncForms() {
    $("exBtn").disabled = !($("exPass").value.length >= 12 && $("exConfirm").value.trim() === "EXPORT");
    var ok = $("purgeConfirm").value.trim() === "PURGE";
    $("purgeExpired").disabled = !ok; $("purgeUnconsented").disabled = !ok;
  }

  function purge(path) {
    api("POST", path, { confirm: $("purgeConfirm").value.trim() }).then(function (r) {
      $("actionResult").textContent = r.deleted + " research record(s) deleted.";
      $("purgeConfirm").value = ""; syncForms(); load();
    }).catch(function (e) { toast(e.message); });
  }

  function row(a){ return "<tr>"+a.map(function(c){return "<td>"+String(c).replace(/[&<>]/g,function(x){return {"&":"&amp;","<":"&lt;",">":"&gt;"}[x];})+"</td>";}).join("")+"</tr>"; }
  function table(head,rows){ return "<table class='tbl'><thead><tr>"+head.map(function(h){return "<th>"+h+"</th>";}).join("")+"</tr></thead><tbody>"+rows.join("")+"</tbody></table>"; }
  function loadEvents(){
    api("GET","/api/admin/events").then(function(d){
      var ul=$("eventList"); ul.textContent="";
      if(!d.items.length){ ul.innerHTML="<li class='muted'>No alerts.</li>"; return; }
      d.items.slice(0,20).forEach(function(e){ var li=document.createElement("li"); li.textContent=(e.read_at?"":"● ")+e.created_at.slice(0,16).replace("T"," ")+" · "+e.severity+" · "+e.message; ul.appendChild(li); });
    }).catch(function(){});
  }
  function bars(id, items, labelKey, countKey) {
    var ul = $(id); ul.textContent = "";
    if (!items.length) { ul.appendChild(el("li", { class: "muted", text: "No data yet." })); return; }
    var max = Math.max.apply(null, items.map(function (i) { return i[countKey]; })) || 1;
    items.forEach(function (i) {
      var fill = el("span", { class: "bar-fill" }); fill.style.width = (100 * i[countKey] / max).toFixed(0) + "%";
      ul.appendChild(el("li", null, [el("span", { text: String(i[labelKey]) }), el("span", { class: "bar-track" }, [fill]), el("span", { text: String(i[countKey]) })]));
    });
  }
  function tile(label, value, note) { return el("div", { class: "tile" }, [el("span", { class: "tile-label", text: label }), el("span", { class: "tile-value", text: String(value) }), el("span", { class: "tile-note", text: note || "" })]); }
  function loadInsights() {
    api("GET", "/api/admin/research/overview").then(function (d) {
      var t = $("rdTiles"); t.textContent = "";
      var r = d.records, c = d.consent;
      [["Total records", r.total, ""], ["Eligible", r.eligible, "consented, in retention"], ["Rejected", r.rejected, "not usable now"], ["Duplicates", r.duplicates, "identical payloads"],
       ["Consent granted", c.by_status.granted || 0, c.undecided + " undecided of " + c.users + " users"], ["Storage", mb(d.storage.bytes), "of " + mb(d.storage.quota_bytes)]]
        .forEach(function (x) { t.appendChild(tile(x[0], x[1], x[2])); });
      var m = d.milestone;
      $("rdMilestone").textContent = "Milestone: " + m.eligible_records + " eligible records, next at " + m.next_milestone + " (" + m.progress_pct + "% of this step). E-mail alert " + (m.email_possible ? "possible" : "not possible: SMTP not configured; the in-app alert is used") + ".";
      $("rdMilestoneBar").style.width = m.progress_pct + "%";
      var why = Object.keys(r.rejected_reasons).map(function (k) { return k + ": " + r.rejected_reasons[k]; });
      $("rdRejected").textContent = "Rejected records: " + (why.length ? why.join("; ") : "none") + ".";
      bars("rdWeekly", d.weekly, "week", "records"); bars("rdTopics", d.topics, "value", "count"); bars("rdLangs", d.languages, "value", "count");
      var tr = d.trend || {};
      $("rdTrend").textContent = "Trend: " + (tr.status === "ok" ? "computed between earlier and later weeks (" + tr.topic_share_change.length + " topics compared)" : "insufficient data (needs " + (tr.minimum_records_per_window || 20) + " records per half-period)") +
        (d.anomalies.length ? "; anomalous weeks: " + d.anomalies.map(function (a) { return a.week; }).join(", ") : "") + ".";
      var q = d.quality;
      $("rdQuality").textContent = q ? "Quality: topic coverage " + (1 - q.unclassified).toFixed(2) + ", keywords " + q.with_keywords + ", language " + q.with_language + ". Labeller: " + d.classifier.production_labeller.classifier + " (ruleset " + d.classifier.production_labeller.ruleset_version + "), no trained model." : "No eligible records yet.";
      var e = d.learning.eligibility_from_production;
      $("lpEligibility").textContent = "Training from production data: NOT permitted. " + e.reasons.join(" ");
    }).catch(function () { $("rdMilestone").textContent = "Research overview unavailable."; });
    loadLearning();
  }
  function loadLearning() {
    api("GET", "/api/admin/ilie/learning").then(function (d) {
      var st = d.status;
      $("lpStatus").textContent = "Active classifier: " + st.active + " · automatic training: off · last evaluation: " + (st.last_evaluation ? st.last_evaluation.replace("T", " ").slice(0, 16) : "never") +
        " · datasets: training " + d.datasets.training_seed.accepted + " samples (quality " + d.datasets.training_seed.quality + "), frozen evaluation " + d.datasets.frozen_evaluation.accepted + " samples.";
      var tb = $("lpVersions"); tb.textContent = ""; var reasons = $("lpReasons"); reasons.textContent = "";
      st.versions.forEach(function (v) {
        tb.appendChild(el("tr", null, [el("td", { text: v.id }), el("td", { text: v.kind }), el("td", { text: v.status }), el("td", { text: v.macro_f1 === null ? "baseline" : v.macro_f1 }),
          el("td", { text: v.by_language_f1.en === undefined ? "–" : v.by_language_f1.en }), el("td", { text: v.by_language_f1.fa === undefined ? "–" : v.by_language_f1.fa }),
          el("td", { text: v.gate_passed === null ? "–" : (v.gate_passed ? "passed" : "failed") })]));
        (v.gate_reasons || []).filter(function (r) { return r.indexOf("FAIL") === 0; }).forEach(function (r) { reasons.appendChild(el("li", { text: v.id + ": " + r })); });
      });
      var au = $("lpAudit"); au.textContent = "";
      d.audit.slice(0, 12).forEach(function (a) { au.appendChild(el("li", { text: a.ts.replace("T", " ").slice(0, 16) + " · " + a.actor + " · " + a.action + (a.version ? " · " + a.version : "") })); });
    }).catch(function () { $("lpStatus").textContent = "Learning status unavailable."; });
  }
  function learnAction(path, body, ok) {
    api("POST", path, body).then(function (r) { toast(ok(r)); loadLearning(); }).catch(function (e) { toast(e.message); });
  }
  function loadMilestone(){
    api("GET","/api/admin/ilie/milestone").then(function(d){
      $("ilieMilestone").textContent=(d.ready?"Archive ready for analysis — ":"")+d.eligible_records+" eligible records. Next milestone: "+d.next_milestone+".";
      $("ilieNotice").textContent=d.smtp_configured?"Email alert requires the server notifier to be scheduled.":"Dashboard notification only — SMTP is not configured.";
    }).catch(function(){ $("ilieMilestone").textContent="Archive status unavailable."; });
  }
  function loadFeedback(){
    api("GET","/api/admin/feedback").then(function(d){
      var box=$("feedbackItems"); box.textContent="";
      if(!d.items.length){box.textContent="No feedback yet.";return;}
      d.items.forEach(function(f){
        var select=el("select",{"aria-label":"Feedback status"}); ["New","Reviewed","Resolved"].forEach(function(s){select.appendChild(el("option",{value:s,text:s}));}); select.value=f.status;
        select.addEventListener("change",function(){api("POST","/api/admin/feedback/"+f.id+"/status",{status:select.value}).then(loadFeedback).catch(function(e){toast(e.message);loadFeedback();});});
        function field(label,value){
          var p=el("p",null,[el("strong",{text:label+": "}),el("span",{text:value})]);
          p.style.overflowWrap="anywhere";return p;
        }
        var dt=new Date(f.created_at), dateLabel=isNaN(dt.getTime())?f.created_at:dt.toLocaleString("en-US",{year:"numeric",month:"short",day:"numeric",hour:"numeric",minute:"2-digit",timeZoneName:"short"});
        var message=field("Message",f.message);message.style.whiteSpace="pre-wrap";
        var statusRow=el("p",null,[el("strong",{text:"Status: "}),select]);
        box.appendChild(el("div",{class:"card"},[
          el("h3",{text:"Feedback #"+f.id}),
          field("Name",f.name||"Not provided"),statusRow,
          field("Category",f.category),field("Date & time",dateLabel),message,
          field("Contact email",f.contact_email||"Not shared")
        ]));
      });
    }).catch(function(e){$("feedbackItems").textContent=e.message;});
  }
  document.addEventListener("DOMContentLoaded", function () {
    loadEvents(); loadInsights();
    $("lpEvalRules").addEventListener("click", function () { learnAction("/api/admin/ilie/learning/evaluate", { kind: "rules-v2" }, function (r) { return r.version + ": gate " + (r.gate.passed ? "passed" : "failed"); }); });
    $("lpEvalNb").addEventListener("click", function () { learnAction("/api/admin/ilie/learning/evaluate", { kind: "naive-bayes" }, function (r) { return r.version + ": gate " + (r.gate.passed ? "passed" : "failed"); }); });
    $("lpPromote").addEventListener("click", function () { var c = $("lpConfirm").value.trim(); learnAction("/api/admin/ilie/learning/promote", { version: c.replace(/^PROMOTE /, ""), confirm: c }, function (r) { return "Active: " + r.active; }); });
    $("lpRollback").addEventListener("click", function () { learnAction("/api/admin/ilie/learning/rollback", { confirm: $("lpConfirm").value.trim() }, function (r) { return "Active: " + r.active; }); });
    $("eventsRead").addEventListener("click",function(){ api("POST","/api/admin/events/read").then(loadEvents); });
    loadMilestone(); loadFeedback(); setInterval(function(){if(!document.hidden)loadMilestone();},300000);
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

    api("GET", "/api/admin/session").then(function (me) { csrf = me.csrf_token; });
    ["exPass", "exConfirm", "purgeConfirm"].forEach(function (id) { $(id).addEventListener("input", syncForms); });
    $("exportForm").addEventListener("submit", function (ev) {
      ev.preventDefault();
      $("exBtn").disabled = true;
      api("POST", "/api/admin/research/export", { passphrase: $("exPass").value, confirm: $("exConfirm").value.trim(),
        ilie_only: $("ilieOnly").checked, date_from: $("ilieFrom").value, date_to: $("ilieTo").value,
        language: $("ilieLanguage").value.trim(), topic: $("ilieTopic").value.trim(),
        min_views: $("ilieViews").value === "" ? null : Number($("ilieViews").value) }, true)
        .then(function (r) {
          var count = r.headers.get("X-Record-Count");
          var name = (r.headers.get("Content-Disposition") || "").replace(/.*filename="([^"]+)".*/, "$1") || "research.itrx";
          return r.blob().then(function (b) {
            var a = el("a", { href: URL.createObjectURL(b), download: name }); document.body.appendChild(a); a.click(); a.remove();
            $("actionResult").textContent = "Encrypted export downloaded: " + count + " eligible record(s).";
            $("exPass").value = ""; $("exConfirm").value = ""; syncForms(); load();
          });
        }).catch(function (e) { toast(e.message); syncForms(); });
    });
    $("purgeExpired").addEventListener("click", function () { purge("/api/admin/research/purge-expired"); });
    $("purgeUnconsented").addEventListener("click", function () { purge("/api/admin/research/purge-unconsented"); });
    load();
  });
})();
