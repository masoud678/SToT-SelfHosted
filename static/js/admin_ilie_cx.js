// ILIE Content Intelligence dashboard (admin only). All authorization is on the server; every value is inserted with textContent.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  if (!$("cxDash")) return;
  var BASE = "/api/admin/ilie/cx", csrf = null, polling = null;

  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === "text") n.textContent = attrs[k]; else if (k === "class") n.className = attrs[k]; else n.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (c) { n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  function api(method, path, body, raw) {
    var o = { method: method, credentials: "same-origin", headers: {} };
    if (csrf) o.headers["X-CSRF-Token"] = csrf;
    if (body) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(body); }
    return fetch(BASE + path, o).then(function (r) {
      if (raw && r.ok) return r;
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.message || "Request failed") + (d.errors ? " (" + d.errors.slice(0, 3).join("; ") + ")" : ""));
        return d;
      });
    });
  }
  function v(x, suffix) { return x === null || x === undefined ? "–" : (typeof x === "number" ? Number(x).toLocaleString() : String(x)) + (suffix || ""); }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function row(tb, cells) { var tr = el("tr"); cells.forEach(function (c) { tr.appendChild(el("td", { text: v(c) })); }); tb.appendChild(tr); }
  function bar(parent, label, pct, note) {
    var fill = el("span", { class: "cx-fill" });
    fill.style.width = Math.max(0, Math.min(100, pct || 0)) + "%";           // CSSOM (allowed by the page CSP); no inline style attribute
    parent.appendChild(el("div", { class: "cx-bar small" }, [el("span", { class: "cx-label", text: label }), el("span", { class: "cx-track" }, [fill]), el("span", { class: "cx-note", text: note })]));
  }
  function say(id, m) { $(id).textContent = m; }

  function filters() {
    return { account: $("cxfAccount").value, date_from: $("cxfFrom").value, date_to: $("cxfTo").value, topic: $("cxfTopic").value, subtopic: $("cxfSub").value,
             language: $("cxfLang").value, hook_type: $("cxfHook").value, content_format: $("cxfFormat").value, performance_tier: $("cxfTier").value,
             min_duration_s: $("cxfMin").value ? Number($("cxfMin").value) : null, max_duration_s: $("cxfMax").value ? Number($("cxfMax").value) : null };
  }
  function qs(o) { return Object.keys(o).filter(function (k) { return o[k] !== "" && o[k] !== null; }).map(function (k) { return encodeURIComponent(k) + "=" + encodeURIComponent(o[k]); }).join("&"); }

  function loadPosts() {
    return api("GET", "/posts?" + qs(filters())).then(function (d) {
      say("cxPostsInfo", d.total + " unique posts match (showing " + d.items.length + "). Metric observations are counted separately.");
      var tb = $("cxPosts"); clear(tb);
      d.items.forEach(function (p) { row(tb, [p.username, (p.published_at || "").slice(0, 10), p.topic, p.hook_type, p.format, p.duration_s ? Math.round(p.duration_s) + " s" : null, p.views, p.percentile, p.tier, p.observations]); });
    }).catch(function (e) { say("cxPostsInfo", e.message); });
  }

  function evText(x) { return x.unique_posts + " posts · " + x.unique_accounts + " acc. · mean " + x.mean_percentile + " (" + (x.uplift_vs_other_values >= 0 ? "+" : "") + x.uplift_vs_other_values + ") · " + x.evidence_strength; }
  function renderOverview(o) {
    var c = o.counts, t = $("cxTiles"); clear(t);
    [["Accounts", c.accounts], ["Unique posts", c.unique_posts], ["Metric observations", c.metric_observations], ["Posts seen more than once", c.posts_multi_observed],
     ["Research records (separate)", o.research_records.count], ["Classified posts", c.classified_posts], ["Ranked posts", c.ranked_posts],
     ["Learning", o.learning.validated ? "validated" : "not validated"]].forEach(function (x) {
      t.appendChild(el("div", { class: "tile" }, [el("span", { class: "tile-label", text: x[0] }), el("span", { class: "tile-value", text: v(x[1]) })]));
    });
    var q = o.data_quality, ul = $("cxQuality"); clear(ul);
    [["Classification coverage", q.classification_coverage !== null ? Math.round(q.classification_coverage * 100) + "%" : "–"], ["Unknown-topic share", q.unknown_topic_share !== null ? Math.round(q.unknown_topic_share * 100) + "%" : "–"],
     ["Posts with a peer percentile", q.posts_with_peer_percentile], ["Posts with duration", q.posts_with_duration], ["Posts with caption analysis", q.posts_with_caption_analysis],
     ["Learning readiness", o.learning.readiness.ranked_unique_posts + " ranked unique posts of " + o.learning.readiness.min_posts_required + " required (" + (o.learning.readiness.ready ? "ready" : "not ready") + ")"],
     ["Learning claim", o.learning.claim], ["Refresh", o.refresh.state.running ? "running" : (o.refresh.last ? "last finished " + o.refresh.last.finished_at : "never run")]].forEach(function (x) { ul.appendChild(el("li", { text: x[0] + ": " + x[1] })); });
    var bars = $("cxBars"); clear(bars);
    [["Hook type", o.performance.by_hook], ["Video duration", o.performance.by_duration], ["Content format", o.performance.by_format], ["Topic", o.performance.by_topic]].forEach(function (g) {
      bars.appendChild(el("p", { class: "small", text: g[0] + (g[1].length ? "" : ": not enough ranked posts") }));
      g[1].slice(0, 8).forEach(function (x) { bar(bars, x.value, x.mean_percentile, evText(x)); });
    });
    var tb = $("cxViral"); clear(tb);
    o.virality_top.forEach(function (r) { row(tb, [r.username, r.topic, r.hook_type, r.views, r.percentile, r.tier]); });
    if (!o.virality_top.length) row(tb, ["No post has a ranking yet (groups need at least 5 comparable posts)", "", "", "", "", ""]);
    tb = $("cxAccounts"); clear(tb);
    o.account_comparison.forEach(function (a) { row(tb, [a.username, a.followers, a.analyzed_posts, a.median_views, a.median_engagement_rate, a.derived_category, a.main_topics.map(function (m) { return m.topic + " (" + m.posts + ")"; }).join(", ")]); });
    var tr = o.trends;
    say("cxTrends", tr.status === "ok" ? "Emerging: " + tr.emerging.map(function (x) { return x.topic + " " + (x.change >= 0 ? "+" : "") + x.change; }).join(", ") + " · Declining: " + tr.declining.map(function (x) { return x.topic + " " + x.change; }).join(", ")
      : "Trends unavailable: " + (tr.reason || tr.status));
    var w = $("cxWeekly"); clear(w);
    var mx = Math.max.apply(null, o.weekly_publication.map(function (x) { return x.posts; }).concat([1]));
    o.weekly_publication.forEach(function (x) { bar(w, x.week, 100 * x.posts / mx, x.posts + " posts" + (x.median_percentile !== null ? " · median percentile " + x.median_percentile : "")); });
    var b = o.brand_strategy;
    say("cxBrand", b.brand + " (" + b.profile_version + "): " + b.positioning + " · Recommendations: " + o.recommendation_counts.evidence_supported + " evidence-supported, " + o.recommendation_counts.exploratory + " exploratory.");
    var ot = o.owner_tracking;
    say("cxOwner", ot.status === "ok" ? "Owner account tracked: " + ot.account.coverage.analyzed_posts + " posts." : ot.reason);
    renderExps(ot.experiments || []);
    renderLearning(o.learning);
  }
  function renderExps(list) {
    var ul = $("cxExps"); clear(ul);
    if (!list.length) ul.appendChild(el("li", { text: "No experiments recorded." }));
    list.forEach(function (e) { ul.appendChild(el("li", { text: e.exp_id + " · " + e.hypothesis + " · " + (e.controlled ? "controlled" : "observational") + " · " + e.status + (e.result ? " · " + e.result.verdict : "") })); });
  }
  function renderLearning(l) {
    say("cxLearn", l.method + ". " + l.claim);
    var tb = $("cxVersions"); clear(tb);
    l.versions.slice(0, 12).forEach(function (x) { row(tb, [x.id, x.kind, x.status, x.unique_posts, x.gate_passed ? "gate passed" : (x.reasons[0] || "rejected")]); });
  }
  function renderRecs() {
    return api("GET", "/strategy").then(function (s) {
      var r = s.recommendations, box = $("cxRecs"); clear(box);
      [["Evidence-supported", r.evidence_supported], ["Exploratory ideas (no sufficient evidence yet)", r.exploratory]].forEach(function (g) {
        var d = el("details", {}, [el("summary", { class: "small", text: g[0] + " (" + g[1].length + ")" })]);
        g[1].forEach(function (x) {
          d.appendChild(el("p", { class: "small", text: "[" + x.category + "] " + x.title + " — " + x.detail + " · n=" + x.sample_count + " · confidence " + x.confidence + " · " + x.reasoning }));
        });
        box.appendChild(d);
      });
    }).catch(function () {});
  }
  function refresh() {
    return api("GET", "/overview").then(renderOverview).then(renderRecs).then(loadPosts).catch(function (e) { say("cxRefreshState", e.message); });
  }
  function poll() {
    clearInterval(polling);
    polling = setInterval(function () {
      api("GET", "/refresh").then(function (s) {
        say("cxRefreshState", s.running ? "Updating analysis…" : (s.error ? "Error: " + s.error : "Up to date."));
        if (!s.running) { clearInterval(polling); refresh(); }
      });
    }, 2000);
  }
  function exportBody(confirm) {
    var b = filters();
    b.mode = $("cxMode").value; b.format = $("cxFmt").value; b.shortcode = $("cxShort").value; b.username = $("cxUser").value; b.job_id = $("cxJob").value;
    b.since = $("cxSince").value; b.confirm = confirm || "";
    if (b.min_duration_s === null) delete b.min_duration_s; if (b.max_duration_s === null) delete b.max_duration_s;
    return b;
  }
  function download() {
    say("cxExportStatus", "Preparing…");
    api("POST", "/export/download", exportBody($("cxConfirm").value), true).then(function (r) {
      var n = r.headers.get("X-Record-Count"), st = r.headers.get("X-Export-Status");
      var name = (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "") || [0, "ILIE_export.json"])[1];
      return r.blob().then(function (b) {
        var a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = name;
        document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 1500);
        say("cxExportStatus", "Downloaded " + name + " · " + n + " unique posts · status " + st);
      });
    }).catch(function (e) { say("cxExportStatus", e.message); });
  }
  function preview() {
    say("cxExportStatus", "Checking…");
    api("POST", "/export/preview", exportBody("")).then(function (d) {
      say("cxExportStatus", "Status: " + d.status + " · " + d.unique_posts + " unique posts · " + d.metric_observations + " observations · schema " + d.schema_version + " · " + d.filename +
        (d.errors.length ? " · errors: " + d.errors.slice(0, 3).join("; ") : ""));
    }).catch(function (e) { say("cxExportStatus", e.message); });
  }
  function learn(path, body, msg) {
    return api("POST", path, body).then(function (r) { say("cxLearn", msg + (r.status ? " → " + r.status + (r.gate && r.gate.reasons && r.gate.reasons.length ? ": " + r.gate.reasons[0] : "") : "")); return api("GET", "/learning").then(renderLearning); })
      .catch(function (e) { say("cxLearn", e.message); });
  }

  $("cxRefresh").addEventListener("click", function () { api("POST", "/refresh", {}).then(function () { say("cxRefreshState", "Updating analysis…"); poll(); }).catch(function (e) { say("cxRefreshState", e.message); }); });
  $("cxApply").addEventListener("click", loadPosts);
  $("cxPreview").addEventListener("click", preview);
  $("cxDownload").addEventListener("click", download);
  $("cxEvalPat").addEventListener("click", function () { learn("/learning/evaluate", { kind: "pattern" }, "Pattern candidate evaluated"); });
  $("cxEvalTax").addEventListener("click", function () { learn("/learning/evaluate", { kind: "taxonomy" }, "Taxonomy candidate evaluated"); });
  $("cxPromote").addEventListener("click", function () {
    var c = $("cxLConfirm").value, ver = c.indexOf("PROMOTE ") === 0 ? c.slice(8).trim() : "", kind = ver.indexOf("cxt-") === 0 ? "taxonomy" : "pattern";
    learn("/learning/promote", { kind: kind, version: ver, confirm: c }, "Promote");
  });
  $("cxRollback").addEventListener("click", function () {
    var vv = ($("cxLConfirm").value || "").split(" ");
    learn("/learning/rollback", { kind: vv[1] === "taxonomy" ? "taxonomy" : "pattern", confirm: "ROLLBACK" }, "Rollback (type: ROLLBACK or ROLLBACK taxonomy)");
  });
  $("cxExpAdd").addEventListener("click", function () {
    var split = function (s) { return s.split(",").map(function (x) { return x.trim(); }).filter(Boolean); };
    api("POST", "/experiments", { hypothesis: $("cxExpHyp").value, variable: $("cxExpVar").value, controlled: $("cxExpCtl").checked, variant_a: split($("cxExpA").value), variant_b: split($("cxExpB").value) })
      .then(function () { return api("GET", "/experiments").then(function (d) { renderExps(d.items); }); }).catch(function (e) { say("cxOwner", e.message); });
  });

  fetch("/api/admin/session", { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (me) {
    csrf = me.csrf_token;
    api("GET", "/batches").then(function (d) {
      var s = $("cxJob");
      d.items.forEach(function (j) { var o = el("option", { value: j.job_id, text: (j.source || "") + " · " + j.requested + " requested · " + j.processed + " done · " + (j.created_at || "").slice(0, 10) }); s.appendChild(o); });
    });
    refresh();
  }).catch(function () {});
})();
