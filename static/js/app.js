// SToT front end. No dependencies; all text is inserted with textContent.
(function () {
  "use strict";

  var ICONS = "/static/img/icons.svg#";
  var $ = function (id) { return document.getElementById(id); };
  var state = { platform: "instagram", yt: null, config: null, me: null, mode: "link", model: "base", jobId: null, pollTimer: null, file: null, resendTimer: null };

  // ------------------------------------------------------------------ helpers
  function el(tag, attrs, children) {
    var n = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (k === "text") n.textContent = attrs[k];
      else if (k === "class") n.className = attrs[k];
      else if (attrs[k] !== null && attrs[k] !== undefined && attrs[k] !== false) n.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { if (c) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  function icon(name, cls) {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "ic" + (cls ? " " + cls : ""));
    svg.setAttribute("aria-hidden", "true");
    var use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", ICONS + name);
    svg.appendChild(use);
    return svg;
  }
  function diamond() { return el("img", { src: "/static/img/diamond-gold.svg", alt: "Premium", class: "diamond gem", width: 20, height: 20 }); }
  function gem(size) { return el("img", { src: "/static/img/diamond-gold.svg", alt: "Premium", class: "gem", width: size || 15, height: size || 15 }); }

  function api(method, path, body) {
    var opts = { method: method, credentials: "same-origin", headers: {} };
    if (state.me && state.me.csrf_token) opts.headers["X-CSRF-Token"] = state.me.csrf_token;
    if (body instanceof FormData) opts.body = body;
    else if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) { var e = new Error(data.message || "Request failed."); e.status = r.status; e.code = data.error; e.data = data; throw e; }
        return data;
      });
    }, function () { var e = new Error("Network error. Check your connection."); e.code = "network"; throw e; });
  }

  var toastTimer;
  function toast(msg) {
    var t = $("toast"); t.textContent = msg; t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.hidden = true; }, 3200);
  }
  function showInstagramError(code) {
    if (state.mode !== "link") return;
    var hint = $("linkHint");
    if (code === "private_account") {
      hint.className = "hint error";
      hint.textContent = "This Instagram account is private.";
    } else if (code === "post_owner_unknown" || code === "share_unavailable" || code === "post_media_unavailable" ||
               code === "post_not_on_account" || code === "post_not_recent") {
      hint.className = "hint warning";                  // the real restriction is in the job message; Upload Video is the way forward
      hint.textContent = "Instagram does not give SToT access to this post. Use Upload Video if you have the rights to the video.";
    } else if (code === "instagram_restricted" || code === "profile_unavailable") {
      hint.className = "hint warning";
      hint.textContent = "Instagram access is currently restricted. Please try an individual video link.";
    }
  }
  function fmtDur(s) {
    if (s === null || s === undefined) return "";
    s = Math.round(s); var m = Math.floor(s / 60), r = s % 60;
    return m + ":" + (r < 10 ? "0" : "") + r;
  }
  function fmtWhen(iso) {
    if (!iso) return "";
    var d = new Date(iso), now = new Date();
    var time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    var y = new Date(now); y.setDate(now.getDate() - 1);
    if (d.toDateString() === now.toDateString()) return "Today, " + time;
    if (d.toDateString() === y.toDateString()) return "Yesterday, " + time;
    return d.toLocaleDateString([], { month: "short", day: "numeric" }) + ", " + time;
  }
  // Copies a stored transcript. Safari only allows clipboard writes inside the tap itself, so the clipboard item is created
  // immediately and its content is a promise for the transcript; a previous value (e.g. a copied link) is never left behind silently.
  function copyTranscript(id) {
    var textP = api("GET", "/api/transcripts/" + id).then(function (d) { return d.text || ""; });
    var failed = function () { toast("Copy failed. Open Preview and copy the text there."); };
    if (window.ClipboardItem && navigator.clipboard && navigator.clipboard.write && window.isSecureContext) {
      var item = new ClipboardItem({ "text/plain": textP.then(function (t) { return new Blob([t], { type: "text/plain" }); }) });
      return navigator.clipboard.write([item]).then(function () { toast("Copied"); }, function () {
        return textP.then(function (t) { return copyText(t); }).catch(failed);
      });
    }
    return textP.then(function (t) { return copyText(t); }).catch(failed);
  }
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () { toast("Copied"); });
    }
    var ta = el("textarea", { readonly: "" }); ta.value = text; ta.className = "offscreen";
    document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); toast("Copied"); } catch (e) { toast("Copy failed"); }
    document.body.removeChild(ta);
    return Promise.resolve();
  }
  var signedIn = function () { return !!(state.me && state.me.signed_in); };

  // ------------------------------------------------------------------ routing
  var VIEWS = ["home", "history", "settings", "about"];
  function route() {
    var name = (location.hash || "#home").slice(1);
    if (VIEWS.indexOf(name) < 0) name = "home";
    VIEWS.forEach(function (v) { $("view-" + v).hidden = v !== name; });
    document.querySelectorAll("[data-nav]").forEach(function (a) { a.classList.toggle("is-active", a.dataset.nav === name); });
    closeDrawer();
    if (name === "history") loadHistory();
    if (name === "settings") renderSettings();
    if (name === "about") renderAbout();
    window.scrollTo(0, 0);
  }

  function openDrawer() { $("drawer").hidden = false; $("scrim").hidden = false; $("menuBtn").setAttribute("aria-expanded", "true"); }
  function closeDrawer() { $("drawer").hidden = true; $("scrim").hidden = true; $("menuBtn").setAttribute("aria-expanded", "false"); }

  // ------------------------------------------------------------------ form: tabs, link, upload
  function setMode(mode) {
    state.mode = mode;
    document.querySelectorAll(".tab").forEach(function (t) {
      var on = t.dataset.mode === mode;
      t.classList.toggle("is-active", on); t.setAttribute("aria-selected", on ? "true" : "false");
    });
    $("panel-link").hidden = mode !== "link";
    $("panel-upload").hidden = mode !== "upload";
    updateLinkUi();
  }


  // ----- Instagram batch size: 1..50, default 5; above the free count is Premium (owner included, shown with a diamond)
  function batchCfg() { return (state.config && state.config.instagram_batch) || { min: 1, max: 50, free_max: 5, quick: [5, 10, 20, 50] }; }
  function mvValue() {
    var c = batchCfg(), n = parseInt($("maxVideos").value, 10);
    if (!isFinite(n)) n = c.free_max;
    return Math.min(c.max, Math.max(c.min, n));
  }
  function syncMv(set) {
    var c = batchCfg(), n = set === undefined ? mvValue() : set;
    if (set !== undefined || document.activeElement !== $("maxVideos")) $("maxVideos").value = n;
    var prem = n > c.free_max;
    $("mvGem").hidden = !prem;
    $("mvMinus").disabled = n <= c.min; $("mvPlus").disabled = n >= c.max;
  }
  function goPremium(what) {
    toast("More than " + batchCfg().free_max + " " + (what || "videos") + " is a Premium feature. Plans are coming soon.");
    toast("This option is not available in the self-hosted edition.");
  }
  function premiumAllowed() { return ytEntitled(); }          // the owner counts as Premium without payment

  function updateLinkUi() {
    var hint = $("linkHint"), wrap = $("urlInput").parentNode;
    var r = InstaLink.classify($("urlInput").value);
    var ig = (state.config && state.config.instagram) || { links_enabled: true, profiles_enabled: true };
    var isProfile = state.mode === "link" && r.kind === "profile";
    var own = isOwnProfile(r), disc = canDiscover(r), profilesOn = ig.profiles_enabled || own || disc;
    syncMv();
    $("maxVideos").disabled = !profilesOn;
    $("maxVideosField").hidden = !isProfile;
    $("languageField").classList.toggle("solo", !isProfile);
    hint.className = "hint"; wrap.classList.remove("is-invalid");
    if (state.mode !== "link" || r.code === "empty_url") { hint.textContent = ""; return r; }
    if (!ig.links_enabled && r.kind === "post") { hint.textContent = r.label + " detected. Link transcription is currently unavailable."; hint.classList.add("error"); return r; }
    if (r.kind === "profile" && !profilesOn) {
      hint.textContent = state.ig && state.ig.connected ? "This is not your connected account. Paste individual video links."
        : (signedIn() && state.ig && state.ig.available ? "Connect Instagram to transcribe your own profile." : ig.profiles_message);
      hint.classList.add("warning"); return r;
    }
    if (r.kind === "profile") { hint.textContent = "Profile detected (@" + r.username + ")"; hint.classList.add("ok"); }
    else if (r.kind === "post") { hint.textContent = r.label + " detected. One video will be transcribed."; hint.classList.add("ok"); }
    else { hint.textContent = r.message; hint.classList.add("error"); wrap.classList.add("is-invalid"); }
    return r;
  }

  function onFile() {
    var f = $("fileInput").files[0];
    state.file = null;
    if (!f) { $("fileName").textContent = "Choose a video"; return; }
    var limitMb = state.config ? state.config.limits.upload_mb : 50;
    if (f.size > limitMb * 1048576) { $("fileName").textContent = "Choose a video"; $("fileInput").value = ""; toast("Videos must be " + limitMb + " MB or smaller."); return; }
    state.file = f;
    $("fileName").textContent = f.name + " · " + (f.size / 1048576).toFixed(1) + " MB";
  }

  // ------------------------------------------------------------------ model picker
  function renderModels() {
    var list = $("modelList"); list.textContent = "";
    state.config.models.forEach(function (m) {
      var li = el("li", { role: "option", class: "model-opt", id: "model-" + m.id, "data-id": m.id,
        "aria-selected": m.id === state.model ? "true" : "false", "aria-disabled": m.enabled ? null : "true", tabindex: "-1" });
      var slot = el("span", { class: "ic-slot" }, [m.premium ? diamond() : icon("wave", "ic-wave")]);
      var text = el("span", { class: "model-text" }, [el("span", { class: "model-tier", text: m.tier }), el("span", { class: "model-name", text: m.name })]);
      var badge = el("span", { class: "badge " + (m.enabled ? "badge-free" : "badge-soon"), text: m.enabled ? "Local" : "Not enabled" });
      li.appendChild(slot); li.appendChild(text); li.appendChild(badge);
      list.appendChild(li);
    });
    var cur = state.config.models.filter(function (m) { return m.id === state.model; })[0];
    $("modelBtnText").textContent = cur.tier + " — " + cur.name;
  }
  function toggleModelList(open) {
    var list = $("modelList"), btn = $("modelBtn");
    open = open === undefined ? list.hidden : open;
    list.hidden = !open; btn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) { var sel = list.querySelector('[aria-selected="true"]'); if (sel) sel.focus(); }
  }
  function chooseModel(id) {
    var m = state.config.models.filter(function (x) { return x.id === id; })[0];
    if (!m) return;
    if (!m.enabled) { toast(m.tier + " (" + m.name + ") is coming soon."); return; }
    state.model = id; renderModels(); toggleModelList(false); $("modelBtn").focus();
  }

  // ------------------------------------------------------------------ quota line
  function renderQuota() {
    var q = $("quotaLine");
    if (!signedIn()) {
      var l = state.config ? state.config.limits : null;
      q.textContent = l ? "Limits: " + l.requests_per_day + (l.requests_per_day === 1 ? " request" : " requests") + " and " + l.audio_minutes_per_day + " minutes of audio per day. Sign in to start." : "";
      return;
    }
    var s = state.me.quota;
    if (s.owner_unlimited) {
      q.textContent = "Owner Account - Unlimited";
      return;
    }
    var minsLeft = Math.floor(s.audio_seconds_remaining / 60);
    var reset = new Date(s.reset_at);
    // Round once to whole minutes, then split, so the text never reads "20 h 60 min".
    var totalMin = Math.max(1, Math.round((reset - new Date()) / 60000));
    var inText = totalMin >= 60 ? Math.floor(totalMin / 60) + " h " + (totalMin % 60) + " min" : totalMin + " min";
    var hh = (s.reset_hour < 10 ? "0" : "") + s.reset_hour + ":00 " + s.reset_timezone;
    q.textContent = "";
    q.appendChild(el("strong", { text: s.requests_remaining + " of " + s.requests_limit + " requests remaining today." }));
    q.appendChild(document.createTextNode(" · " + minsLeft + " of " + s.audio_minutes_limit + " min · resets in " + inText.replace(/ /g, " ")));
  }

  function refreshMe() {
    return api("GET", "/api/me").then(function (me) { state.me = me; renderQuota(); renderAccountUi(); loadYtStatus(); renderIg(); return me; });
  }

  // ------------------------------------------------------------------ start + progress
  var startPending = false;
  function start() {
    if (!signedIn()) { openAuth(); return; }
    if (!state.me.user.terms_current) { openTerms(); return; }
    if (startPending || research.deciding || state.jobId || $("startBtn").disabled || anySheetOpen()) return;
    startPending = true;
    var email = state.me.user.email;
    maybePromptResearch().then(function () {
      if (signedIn() && state.me.user.email === email && !anySheetOpen() && !state.jobId) submitJob();
    }).catch(function (e) { toast(e.message || "Please try again."); })
      .finally(function () { startPending = false; });
  }
  function submitJob() {
    if (!signedIn()) { openAuth(); return; }
    if (!state.me.user.terms_current) { openTerms(); return; }
    if (state.platform === "youtube") return submitYoutube();
    var fd = new FormData();
    fd.append("mode", state.mode);
    fd.append("language", $("language").value);
    fd.append("model", state.model);
    if ($("mediaRights").checked) fd.append("media_rights", "yes");
    if (!$("ilieRightsRow").hidden && $("ilieRights").checked) fd.append("research_rights", "yes");
    if (state.mode === "link") {
      var r = updateLinkUi();
      if (!r.kind) { toast(r.message || "Paste an Instagram profile, reel, or post link."); $("urlInput").focus(); return; }
      var igc = state.config.instagram;
      if (r.kind === "profile" && !igc.profiles_enabled && !isOwnProfile(r) && !canDiscover(r)) { toast($("linkHint").textContent || igc.profiles_message); $("urlInput").focus(); return; }
      fd.append("url", $("urlInput").value.trim());
      if (r.kind === "profile" && mvValue() > batchCfg().free_max && !premiumAllowed()) { goPremium("videos"); return; }   // Premium sizes: plans page, nothing is sent
      fd.append("max_videos", r.kind === "profile" ? String(mvValue()) : "1");
    } else {
      if (!state.file) { toast("Choose a video to upload."); return; }
      fd.append("file", state.file, state.file.name);
    }
    $("startBtn").disabled = true;
    showProgress({ status: "queued", stage: state.mode === "upload" ? "Uploading" : "Queued", current_video: 0, total_videos: 0, percent: null });
    $("linksPanel").hidden = true;
    api("POST", "/api/jobs", fd).then(function (res) {
      if (res.links_only) { $("progress").hidden = true; $("startBtn").disabled = false; renderLinks(res); return; }
      state.me.quota = res.quota; renderQuota();
      $("mediaRights").checked = false; $("mp3Notice").hidden = true;
      $("ilieRights").checked = false;
      $("results").hidden = true;
      track(res.job.id);
    }).catch(function (e) {
      $("progress").hidden = true; $("startBtn").disabled = false;
      if (e.code === "terms_required") { openTerms(); return; }
      if (e.code === "not_signed_in") { refreshMe().then(openAuth); return; }
      if (e.code === "active_job_exists") { resumeActive(); }
      if (e.code === "subscription_required") { toast("This option is not available in the self-hosted edition."); }
      showInstagramError(e.code);
      toast(e.message);
    });
  }

  function fmtCount(n) {
    if (n === null || n === undefined) return "";
    return n >= 1e6 ? (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M" : n >= 1e3 ? (n / 1e3).toFixed(1).replace(/\.0$/, "") + "K" : String(n);
  }
  function linkRow(label, sub, status) {
    return el("li", { class: "result-item link-row" }, [
      el("div", { class: "item-title", text: label }),
      sub ? el("div", { class: "item-sub", text: sub }) : null,
      el("div", { class: "item-meta" }, [icon("info", "skip"), el("span", { text: status })])
    ]);
  }
  function renderLinks(res) {
    var a = res.account || {}, p = $("linksPanel"), list = $("linksList");
    list.textContent = "";
    $("linksTitle").textContent = "@" + a.username + (a.name ? " · " + a.name : "");
    $("linksMeta").textContent = [a.followers_count != null ? fmtCount(a.followers_count) + " followers" : "", a.media_count != null ? fmtCount(a.media_count) + " posts" : ""].filter(Boolean).join(" · ");
    $("linksMsg").textContent = res.message || "";
    res.items.forEach(function (it, i) {
      var bits = [it.timestamp ? "Posted " + fmtDay(it.timestamp) : "", it.product_type === "REELS" ? "Reel" : "Video",
                  it.view_count != null ? fmtCount(it.view_count) + " views" : "", it.like_count != null ? fmtCount(it.like_count) + " likes" : ""].filter(Boolean).join(" · ");
      list.appendChild(linkRow("Video " + (i + 1) + " · " + it.permalink.replace("https://www.", ""), bits, it.media_available ? "Available" : "Video not available from Instagram"));
    });
    p.hidden = false; p.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function track(jobId) {
    state.jobId = jobId;
    clearTimeout(state.pollTimer);
    $("startBtn").disabled = true;
    poll();
  }
  function poll() {
    if (!state.jobId) return;
    api("GET", "/api/jobs/" + state.jobId).then(function (res) {
      var job = res.job;
      showProgress(job);
      if (res.quota && state.me) { state.me.quota = res.quota; renderQuota(); }
      if (job.status === "queued" || job.status === "running") {
        if (job.retry) renderResults(job);              // a batch waiting for Instagram's rate limit: show what is done so far
        state.pollTimer = setTimeout(poll, job.retry && job.status === "queued" ? 5000 : 1000);
      } else {
        state.jobId = null; $("startBtn").disabled = false;
        renderResults(job); loadRecent(); checkNotifications();
        // Research is offered on the next input, not after completion.
      }
    }).catch(function () { state.pollTimer = setTimeout(poll, 3000); });
  }

  var STAGES = ["Retrieving media", "Extracting audio", "Transcribing", "Preparing TXT", "Completed"];
  function showProgress(job) {
    var box = $("progress"), bar = $("bar"), fill = $("barFill");
    box.hidden = false;
    box.classList.toggle("is-failed", job.status === "failed");
    var title, pct = (job.percent === null || job.percent === undefined) ? null : Math.round(job.percent);
    var active = job.status === "queued" || job.status === "running";
    if (job.status === "queued" && job.next_at && job.retry) {
      var rw = Math.max(0, Math.round((new Date(job.next_at) - new Date()) / 1000));
      title = "Waiting for Instagram · retry " + job.retry.round + " of " + job.retry.of + " in " + Math.floor(rw / 60) + ":" + ("0" + (rw % 60)).slice(-2);
      pct = null;
    } else if (job.status === "queued" && job.next_at) {
      var wait = Math.max(0, Math.round((new Date(job.next_at) - new Date()) / 1000));
      title = (job.stage && job.stage.indexOf("YouTube") >= 0 ? "Waiting for YouTube" : "Next video in " + wait + " s");
      pct = null;
    } else if (job.status === "queued") {
      title = job.stage === "Uploading" ? "Uploading video…" :
        (job.queue_position ? "Queued — position " + job.queue_position : "Queued — starting soon");
      pct = null;
    } else if (job.status === "running") {
      title = job.total_videos ? "Processing video " + Math.max(1, job.current_video) + " of " + job.total_videos : "Retrieving media";
      if (pct !== null && job.total_videos) title += " — " + pct + "%";
    } else if (job.status === "completed") { title = "Completed"; pct = 100; }
    else if (job.status === "cancelled") { title = "Cancelled"; }
    else { title = "Failed"; }
    $("progressTitle").textContent = title;
    $("progressPct").textContent = "";
    bar.classList.toggle("is-indeterminate", active && pct === null);
    bar.classList.toggle("is-done", job.status === "completed");
    bar.classList.toggle("is-failed", job.status === "failed" || job.status === "cancelled");
    fill.style.width = pct === null ? "" : pct + "%";
    if (pct === null) { bar.removeAttribute("aria-valuenow"); } else { bar.setAttribute("aria-valuenow", String(pct)); }
    bar.setAttribute("aria-valuemin", "0"); bar.setAttribute("aria-valuemax", "100");
    if (!active && job.status !== "completed") fill.style.width = "100%";

    var idx = job.status === "completed" ? 4 : STAGES.indexOf(job.stage);
    document.querySelectorAll("#stages li").forEach(function (li, i) {
      li.classList.toggle("is-done", idx > i || job.status === "completed");
      li.classList.toggle("is-current", idx === i && active);
    });
    var msg = job.message || (job.status === "running" ? job.stage : "");
    if (job.status === "running" && job.total_videos > 1) {
      // Overall progress across the batch, derived from the measured per-video progress.
      var overall = Math.round(((Math.max(1, job.current_video) - 1) + (pct === null ? 0 : pct / 100)) / job.total_videos * 100);
      msg = "Overall " + overall + "% · " + (job.stage || "");
    }
    if (job.status === "queued" && job.waiting_reason) msg = "Waiting for server resources…";
    $("progressMsg").textContent = msg || "";
    $("cancelBtn").hidden = !active || !job.id;
  }

  function cancel() {
    if (!state.jobId) return;
    $("cancelBtn").disabled = true;
    api("POST", "/api/jobs/" + state.jobId + "/cancel").then(function () { toast("Cancelling…"); })
      .catch(function (e) { toast(e.message); })
      .then(function () { $("cancelBtn").disabled = false; });
  }

  function resumeActive() {
    if (!signedIn()) return;
    api("GET", "/api/jobs/active").then(function (res) { if (res.job) { showProgress(res.job); track(res.job.id); } });
  }

  // ------------------------------------------------------------------ results & lists

  // ------------------------------------------------------------------ YouTube tab
  var YT_ID = /^[A-Za-z0-9_-]{11}$/;
  function ytClassify(raw) {
    var text = (raw || "").trim();
    if (!text) return { kind: null, code: "empty" };
    if (!/^https?:\/\//i.test(text)) text = "https://" + text;
    var u;
    try { u = new URL(text); } catch (e) { return { kind: null, message: "This does not look like a valid link." }; }
    var host = u.hostname.toLowerCase();
    if (["youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"].indexOf(host) < 0) return { kind: null, message: "Only YouTube links are supported." };
    var segs = u.pathname.split("/").filter(Boolean);
    if (host === "youtu.be") return segs[0] && YT_ID.test(segs[0]) ? { kind: "video" } : { kind: null, message: "This does not look like a YouTube video link." };
    if (!segs.length) return { kind: null, message: "Add a video or channel link." };
    var first = segs[0];
    if (first === "watch") return YT_ID.test(u.searchParams.get("v") || "") ? { kind: "video" } : { kind: null, message: "This does not look like a YouTube video link." };
    if (["shorts", "live", "embed", "v"].indexOf(first) >= 0 && segs[1] && YT_ID.test(segs[1])) return { kind: "video" };
    if (first === "playlist") return { kind: null, message: "Playlists are not supported." };
    if (/^@[A-Za-z0-9._-]{1,60}$/.test(first)) return { kind: "channel" };
    if (first === "channel" && segs[1] && /^UC[A-Za-z0-9_-]{22}$/.test(segs[1])) return { kind: "channel" };
    if ((first === "c" || first === "user") && segs[1]) return { kind: "channel" };
    return { kind: null, message: "Use a video or channel link." };
  }
  function ytEntitled() { return !!(state.yt && state.yt.entitled); }
  function updateYtUi() {
    var r = ytClassify($("ytInput").value), hint = $("ytHint");
    hint.className = "hint";
    $("ytBatch").hidden = r.kind !== "channel";
    var alt = $("ytUploadAlt");
    var nt = $("ytNotice"); nt.textContent = (state.yt && state.yt.notice) || (state.config && state.config.youtube && state.config.youtube.notice) || ""; nt.hidden = !nt.textContent;
    alt.hidden = nt.hidden;                       // while YouTube retrieval is unavailable, the lawful alternative is the user's own file
    if (r.kind === "channel") {
      hint.textContent = ytEntitled() ? "Channel · Premium" : "Channel · Premium required";
      hint.classList.add(ytEntitled() ? "ok" : "warning");
    } else if (r.kind === "video") { hint.textContent = "One video at a time · Under 10 min · Free"; hint.classList.add("ok"); }
    else if (r.code === "empty") { hint.textContent = "One video at a time · Under 10 min · Free"; }
    else { hint.textContent = r.message; hint.classList.add("error"); }
    return r;
  }
  function setPlatform(p) {
    state.platform = p;
    $("formCard").dataset.platform = p;
    document.querySelectorAll(".ptab").forEach(function (t) {
      var on = t.dataset.platform === p;
      t.classList.toggle("is-active", on); t.setAttribute("aria-selected", on ? "true" : "false");
    });
    $("panel-youtube").hidden = p !== "youtube";
    var h1 = document.querySelector(".hero h1"); if (h1) h1.textContent = p === "youtube" ? "Transcribe YouTube Videos" : "Transcribe Instagram Videos";
    if (p === "instagram") setMode(state.mode); else { $("panel-link").hidden = true; $("panel-upload").hidden = true; updateYtUi(); }
  }
  function loadYtStatus() {
    if (!signedIn()) { state.yt = null; return Promise.resolve(); }
    return api("GET", "/api/youtube/status").then(function (st) { state.yt = st; if (state.platform === "youtube") updateYtUi(); }).catch(function () {});
  }
  function bindYtUpload() {
    $("ytUploadAlt").addEventListener("click", function () { setPlatform("instagram"); setMode("upload"); });
  }
  function submitYoutube() {
    var r = updateYtUi();
    if (!r.kind) { toast(r.message || "Paste a YouTube video link."); $("ytInput").focus(); return; }
    var fd = new FormData();
    fd.append("mode", "youtube"); fd.append("url", $("ytInput").value.trim());
    fd.append("language", $("language").value); fd.append("model", state.model);
    if (r.kind === "channel") {
      if (!ytEntitled()) { toast("This option is not available in the self-hosted edition."); return; }          // Premium only
      if (!$("ytRights").checked) { toast("Confirm you have permission for this channel."); return; }
      fd.append("max_videos", $("ytSize").value); fd.append("channel_rights", "yes");
    } else { fd.append("max_videos", "1"); }
    $("startBtn").disabled = true;
    showProgress({ status: "queued", stage: "Queued", current_video: 0, total_videos: 0, percent: null });
    api("POST", "/api/jobs", fd).then(function (res) {
      state.me.quota = res.quota; renderQuota(); $("results").hidden = true; track(res.job.id);
    }).catch(function (e) {
      $("progress").hidden = true; $("startBtn").disabled = false;
      if (e.code === "terms_required") { openTerms(); return; }
      if (e.code === "not_signed_in") { refreshMe().then(openAuth); return; }
      if (e.code === "active_job_exists") { resumeActive(); }
      if (e.code === "subscription_required" || e.code === "not_enough_videos") { toast("This option is not available in the self-hosted edition."); return; }
      toast(e.message);
    });
  }
  function checkNotifications() {
    if (!signedIn()) return;
    api("GET", "/api/notifications").then(function (r) {
      if (!r.items || !r.items.length) return;
      toast(r.items[0].message);
      api("POST", "/api/notifications/read").catch(function () {});
    }).catch(function () {});
  }
  // ------------------------------------------------------------------ Connect Instagram (optional)
  var IG_MESSAGES = {
    connected: "Instagram connected",
    cancelled: "Instagram connection cancelled",
    unsupported: "This Instagram account can't be connected. Only Business and Creator accounts are supported.",
    failed: "Instagram could not be connected. Please try again."
  };
  function igAvailable() {
    if (signedIn() && state.ig) return !!state.ig.available;          // per-user (owner-only testing phase)
    return !!(state.config && state.config.instagram_connect && state.config.instagram_connect.available);
  }
  function canDiscover(r) {                // another public Business/Creator profile, via the user's own authorised connection
    return !!(r && r.kind === "profile" && signedIn() && state.ig && state.ig.available && state.ig.connected && !isOwnProfile(r));
  }
  function isOwnProfile(r) {
    return !!(r && r.kind === "profile" && state.ig && state.ig.connected && state.ig.username && r.username &&
      r.username.toLowerCase() === state.ig.username.toLowerCase());
  }
  var igMsgTimer = null;
  function showIgUnavailable() {
    var m = $("igUnavailable");
    m.hidden = false;                                   // short, contextual, never permanent
    clearTimeout(igMsgTimer);
    igMsgTimer = setTimeout(function () { m.hidden = true; }, 5000);
  }
  function renderIg() {
    // The Connect Instagram button is always visible; only the connected-account panel depends on state.
    $("igConnected").hidden = true; $("igConnectBtn").hidden = false;
    if (!signedIn()) { state.ig = null; return; }
    api("GET", "/api/instagram/status").then(function (st) {
      state.ig = st; updateLinkUi();
      $("igConnected").hidden = !st.connected;
      $("igConnectBtn").hidden = !!st.connected;                 // connected: only "Connected: @name  [Disconnect]" is shown
      if (st.connected) $("igUnavailable").hidden = true;
      if (st.connected) $("igUser").textContent = "Connected: @" + st.username;
      else if (st.expired) toast("Your Instagram connection expired. Connect Instagram again.");
      var sel = $("igAccount");
      $("igAccountWrap").hidden = !(st.connected && st.accounts && st.accounts.length > 1);   // only when several accounts were shared
      sel.textContent = "";
      (st.accounts || []).forEach(function (a) { var o = el("option", { value: a.id, text: "@" + a.username }); if (a.id === st.selected_account) o.selected = true; sel.appendChild(o); });
    }).catch(function () {});
  }
  function igFromUrl() {
    var m = /[?&]ig=([a-z]+)/.exec(location.search);
    if (!m) return;
    toast(IG_MESSAGES[m[1]] || IG_MESSAGES.failed);
    history.replaceState(null, "", location.pathname + location.hash);
  }
  function bindIg() {
    $("igConnectBtn").addEventListener("click", function () {
      var cc = (state.config && state.config.instagram_connect) || {};
      if (!signedIn()) {                                         // availability depends on the account while connection is limited to authorised testers
        if (igAvailable() || cc.restricted) openAuth(); else showIgUnavailable();
        return;
      }
      if (!igAvailable()) { showIgUnavailable(); return; }      // signed in, but connection is not offered to this account
      $("igUnavailable").hidden = true;
      openSheet("igSheet");
    });
    $("igContinue").addEventListener("click", function () {
      $("igContinue").disabled = true;
      api("POST", "/api/instagram/connect").then(function (res) { window.location.href = res.url; })
        .catch(function (e) { toast(e.message); }).then(function () { $("igContinue").disabled = false; });
    });
    $("igAccount").addEventListener("change", function () {
      api("POST", "/api/instagram/account", { id: $("igAccount").value }).then(function (st) {
        $("igUser").textContent = "Connected: @" + st.username; toast("Instagram account selected");
      }).catch(function (e) { toast(e.message); renderIg(); });
    });
    $("igDisconnect").addEventListener("click", function () {
      api("POST", "/api/instagram/disconnect").then(function () { toast("Instagram disconnected"); renderIg(); })
        .catch(function (e) { toast(e.message); });
    });
  }

  // ------------------------------------------------------------------ saving a video to the device
  // The file always comes straight from the creator's CDN: this server never stores, proxies or converts it.
  function isMobileDevice() {
    return /iPhone|iPad|iPod|Android/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  }
  function setNote(note, text, clearMs) {
    if (!note) return;
    note.textContent = text || ""; note.hidden = !text;
    if (text && clearMs) setTimeout(function () { if (note.textContent === text) note.hidden = true; }, clearMs);
  }
  function plainDownload(r, note) {
    // Same-tab download: the CDN answers dl=1 with Content-Disposition: attachment, so no new window is opened.
    var a = document.createElement("a");
    a.href = r.download_url || r.url; a.download = r.filename; a.rel = "noopener";
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setNote(note, isMobileDevice()
      ? "Download started. On iPhone the file is saved in Files > Downloads: open it, tap Share, then Save Video to add it to Photos."
      : "Download started.", 14000);
  }
  function offerShare(note, file) {
    // iOS expires the tap while a large file downloads: one more tap hands the ready file to the share sheet.
    note.textContent = ""; note.hidden = false;
    var b = el("button", { class: "btn-chip", type: "button" }, [icon("download"), "Tap to save video"]);
    b.addEventListener("click", function () {
      navigator.share({ files: [file] }).then(function () { setNote(note, ""); }, function () { setNote(note, ""); });
    });
    note.appendChild(b);
  }
  function saveVideo(id, note) {
    setNote(note, "Preparing video…");
    return api("GET", "/api/transcripts/" + id + "/video-link").then(function (r) {
      if (isMobileDevice() && navigator.share && navigator.canShare && window.fetch && window.File) {
        // Preferred on phones: fetch the real file (the CDN allows it) and open the native share sheet, which has Save Video.
        return fetch(r.url, { mode: "cors" })
          .then(function (resp) { if (!resp.ok) throw new Error("fetch"); return resp.blob(); })
          .then(function (blob) {
            var file = new File([blob], r.filename, { type: blob.type || "video/mp4" });
            if (!navigator.canShare({ files: [file] })) throw new Error("nofiles");
            return navigator.share({ files: [file] }).then(function () { setNote(note, ""); }, function (e) {
              if (e && e.name === "AbortError") { setNote(note, ""); return; }
              if (e && e.name === "NotAllowedError") { offerShare(note, file); return; }
              throw e;
            });
          })
          .catch(function () { plainDownload(r, note); });
      }
      plainDownload(r, note);
    }).catch(function (e) { setNote(note, e.message, 7000); });
  }

  // One compact download control per record: a single arrow button that opens a small menu of the formats that exist for THAT record.
  var openMenu = null;
  function closeMenu() { if (openMenu) { openMenu.pop.hidden = true; openMenu.btn.setAttribute("aria-expanded", "false"); openMenu = null; } }
  function downloadOptions(t) {
    var o = [];
    if (t.status === "completed") o.push({ kind: "txt", label: "Download TXT", href: "/api/transcripts/" + t.id + "/txt" });
    if ((t.media_formats || []).indexOf("mp3") >= 0) o.push({ kind: "mp3", label: "Download MP3", href: "/api/transcripts/" + t.id + "/media/mp3" });
    if (t.can_video) o.push({ kind: "video", label: "Download Video" });
    return o;
  }
  function downloadControl(t, note) {
    var opts = downloadOptions(t);
    if (!opts.length) return document.createDocumentFragment();
    if (opts.length === 1) {           // nothing to choose from: the arrow downloads that one format directly
      if (opts[0].href) return el("a", { class: "icon-btn", href: opts[0].href, download: "", "aria-label": opts[0].label }, [icon("download")]);
      var only = el("button", { class: "icon-btn", type: "button", "aria-label": opts[0].label }, [icon("download")]);
      only.addEventListener("click", function () { saveVideo(t.id, note); });
      return only;
    }
    var wrap = el("div", { class: "dl" });
    var btn = el("button", { class: "icon-btn", type: "button", "aria-label": "Download", "aria-haspopup": "menu", "aria-expanded": "false" }, [icon("download")]);
    var pop = el("div", { class: "dl-pop", role: "menu", hidden: "" });
    opts.forEach(function (o) {
      var item = o.href
        ? el("a", { class: "dl-item", role: "menuitem", href: o.href, download: "" }, [icon("download"), o.label])
        : el("button", { class: "dl-item", role: "menuitem", type: "button" }, [icon("download"), o.label]);
      item.addEventListener("click", function () { closeMenu(); if (o.kind === "video") saveVideo(t.id, note); });
      pop.appendChild(item);
    });
    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      if (openMenu && openMenu.pop === pop) { closeMenu(); return; }
      closeMenu();
      pop.hidden = false; btn.setAttribute("aria-expanded", "true"); openMenu = { pop: pop, btn: btn };
      var r = btn.getBoundingClientRect(), h = pop.offsetHeight;        // fixed position: never clipped by a card
      pop.style.right = Math.max(8, window.innerWidth - r.right) + "px";
      pop.style.top = (r.bottom + 4 + h > window.innerHeight - 8 ? Math.max(8, r.top - h - 4) : r.bottom + 4) + "px";
      var first = pop.querySelector(".dl-item"); if (first) first.focus();
    });
    wrap.appendChild(btn); wrap.appendChild(pop);
    return wrap;
  }
  document.addEventListener("click", closeMenu);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeMenu(); });
  window.addEventListener("scroll", closeMenu, true);
  window.addEventListener("resize", closeMenu);

  function renderResults(job) {
    if (job.source_type !== "upload" && (job.source_type || "").indexOf("yt_") !== 0) showInstagramError(job.error_code);
    var done = (job.transcripts || []).filter(function (t) { return t.status === "completed"; });
    var box = $("results"), list = $("resultList");
    list.textContent = "";
    if (!job.transcripts || !job.transcripts.length) { box.hidden = true; return; }
    box.hidden = false;
    var sum = $("batchSummary");
    if (!sum) { sum = el("p", { id: "batchSummary", class: "hint", role: "status" }); box.insertBefore(sum, list); }
    var s = job.summary;
    sum.hidden = !(s && s.requested > 1);
    if (s && s.requested > 1) {
      var parts = [s.completed + " transcribed"];
      if (s.deferred) parts.push(s.deferred + " waiting for Instagram's rate limit");
      if (s.skipped) parts.push(s.skipped + " skipped");
      if (s.failed) parts.push(s.failed + " failed");
      if (s.pending) parts.push(s.pending + " pending");
      sum.textContent = "Requested " + s.requested + " · " + parts.join(" · ");
    }
    $("downloadAll").hidden = done.length < 2;
    $("downloadAll").setAttribute("href", "/api/jobs/" + job.id + "/txt");
    var isYt = (job.source_type || "").indexOf("yt_") === 0;
    job.transcripts.forEach(function (t) {
      var ok = t.status === "completed";
      var li = el("li", { class: "result-item" }, [
        el("div", { class: "item-title", text: (job.source_type === "profile" || job.source_type === "own" || job.source_type === "discover" ? "Post " : "Video ") + t.idx + " · " + t.source_label }),
        el("div", { class: "item-meta" + (t.error_code === "private_account" ? " ig-private-error" : t.error_code === "instagram_restricted" ? " ig-access-warning" : "") }, [
          statusIcon(t),
          el("span", { text: ok ? ("Completed" + (t.language ? " · " + t.language.toUpperCase() : "") + (t.duration_s ? " · " + fmtDur(t.duration_s) : "")) : failText(t.error_code, t.status) })
        ])
      ]);
      if (!ok && t.can_video) {                      // e.g. "no speech detected": the video itself can still be saved
        var vnote = el("p", { class: "hint", hidden: "" }), vact = el("div", { class: "row-actions" });
        vact.appendChild(downloadControl(t, vnote));
        li.appendChild(vnote); li.appendChild(vact);
      }
      if (ok) {
        li.appendChild(el("p", { class: "preview", dir: "auto", text: (t.preview || "(No speech detected)") + (t.chars > 400 ? "…" : "") }));
        var actions = el("div", { class: "row-actions" });
        var view = el("button", { class: "btn-secondary", type: "button" }, [icon("file"), "Preview"]);
        view.addEventListener("click", function () { openViewer(t.id); });
        var copy = el("button", { class: "btn-secondary", type: "button" }, [icon("copy"), "Copy"]);
        copy.addEventListener("click", function () { copyTranscript(t.id); });
        var note = el("p", { class: "hint", hidden: "" });
        actions.appendChild(view); actions.appendChild(copy); actions.appendChild(downloadControl(t, note));
        li.appendChild(note);
        if (job.media_exports_requested && (!t.media_formats || t.media_formats.length < 1)) {
          li.appendChild(el("p", {class: "hint", text: "Some media downloads are unavailable (source format, expiry or storage limit)."}));
        }
        li.appendChild(actions);
      }
      list.appendChild(li);
    });
  }

  function statusIcon(t) {
    if (t.status === "completed") return icon("check-circle", "ok");
    if (t.status === "skipped" || t.status === "deferred") return icon("info", "skip");
    return icon("x-circle", "bad");
  }

  function failText(code, status) {
    if (status === "deferred") return "Waiting · Instagram rate limit, retrying automatically";
    return ({
      video_too_long: "Failed · longer than " + (state.config ? state.config.limits.video_minutes : 10) + " minutes",
      daily_audio_limit: "Failed · daily processing minutes used up",
      no_audio: "Failed · no audio track",
      no_audio_track: "Failed · Instagram provided no audio",
      not_a_video: "Failed · post has no video",
      image_post: "Skipped · image post",
      carousel_post: "Skipped · carousel post (not supported yet)",
      over_180s: "Skipped · longer than 180 seconds",
      no_speech: "Skipped · no speech detected",
      media_unavailable: "Skipped · video not available from Instagram",
      provider_restricted: "Skipped · Instagram restricted access to this video",
      rate_limit_skipped: "Skipped · Instagram rate limit (not retrieved after the allowed retries)",
      no_audio_track: "Skipped · video has no audio track",
      audio_failed: "Skipped · audio could not be extracted",
      cancelled: "Skipped · cancelled",
      no_eligible_videos: "Failed · no eligible videos",
      profile_not_supported: "Failed · profile not supported",
      instagram_restricted: "Failed · Instagram restricted access",
      profile_unavailable: "Failed · profile retrieval unavailable",
      private_account: "Failed · private account",
      not_found: "Failed · video not found",
      media_too_large: "Failed · video too large",
      youtube_private: "Failed · private video", youtube_members: "Failed · members only", youtube_age: "Failed · age-restricted",
      youtube_live: "Failed · live video", youtube_region: "Failed · not available in our region", youtube_unavailable: "Failed · video unavailable",
      youtube_rate_limited: "Failed · YouTube asked us to slow down", youtube_blocked: "Failed · YouTube is unavailable from our server", youtube_failed: "Failed · could not retrieve"
    })[code] || "Failed";
  }

  function fmtDay(iso) {
    var d = new Date(iso); if (isNaN(d)) return "";
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  }
  function itemRow(t, i, withDelete) {
    var ok = t.status === "completed";
    var thumb = el("div", { class: "thumb t" + ((i % 3) + 1) }, [icon("play"), t.duration_s ? el("span", { class: "dur", text: fmtDur(t.duration_s) }) : null]);
    var note = el("p", { class: "hint item-note", hidden: "" });
    var when = (ok ? "Completed" : failText(t.error_code, t.status)) + " · " + fmtWhen(t.created_at);
    var body = el("div", { class: "item-body" }, [
      el("div", { class: "item-title", text: t.source_label }),
      el("div", { class: "item-meta" }, [statusIcon(t), el("span", { text: when })]),
      t.published_at ? el("div", { class: "item-sub", text: "Posted " + fmtDay(t.published_at) }) : null,
      note
    ]);
    var actions = el("div", { class: "item-actions" });
    if (ok) {
      var view = el("button", { class: "icon-btn", type: "button", "aria-label": "Preview transcript" }, [icon("file")]);
      view.addEventListener("click", function () { openViewer(t.id); });
      var cp = el("button", { class: "icon-btn", type: "button", "aria-label": "Copy text" }, [icon("copy")]);
      cp.addEventListener("click", function () { copyTranscript(t.id); });
      actions.appendChild(view); actions.appendChild(cp); actions.appendChild(downloadControl(t, note));
    } else if (t.can_video) {
      actions.appendChild(downloadControl(t, note));
    }
    if (withDelete) {
      var del = el("button", { class: "icon-btn", type: "button", "aria-label": "Delete" }, [icon("trash")]);
      del.addEventListener("click", function () {
        api("DELETE", "/api/transcripts/" + t.id).then(function () { toast("Deleted"); loadHistory(); loadRecent(); }).catch(function (e) { toast(e.message); });
      });
      actions.appendChild(del);
    }
    return el("li", { class: "item" }, [thumb, body, actions]);
  }

  function loadRecent() {
    var list = $("recentList");
    if (!signedIn()) { list.textContent = ""; list.appendChild(el("li", { class: "empty", text: "Your transcripts will appear here." })); return; }
    api("GET", "/api/history?limit=3").then(function (res) {
      list.textContent = "";
      if (!res.items.length) { list.appendChild(el("li", { class: "empty", text: "No transcriptions yet." })); return; }
      res.items.forEach(function (t, i) { list.appendChild(itemRow(t, i, false)); });
    }).catch(function () {});
  }

  var searchTimer;
  function loadHistory() {
    var list = $("historyList");
    if (!signedIn()) { list.textContent = ""; list.appendChild(el("li", { class: "empty", text: "Sign in to see your history." })); return; }
    var q = $("historySearch").value.trim();
    api("GET", "/api/history?limit=100&q=" + encodeURIComponent(q)).then(function (res) {
      list.textContent = "";
      if (!res.items.length) { list.appendChild(el("li", { class: "empty", text: q ? "No matches." : "No transcriptions yet." })); return; }
      res.items.forEach(function (t, i) { list.appendChild(itemRow(t, i, true)); });
    }).catch(function (e) { toast(e.message); });
  }

  // ------------------------------------------------------------------ viewer
  // Each line becomes its own paragraph with dir="auto": a right-to-left line (Persian, Arabic) and a left-to-right line (English, numbers)
  // each get the right direction, and mixed lines keep their natural bidi order. The stored text itself is never altered.
  function renderTranscript(box, text) {
    box.textContent = "";
    String(text).split("\n").forEach(function (line) {
      box.appendChild(el("p", { dir: "auto", text: line === "" ? "\u00a0" : line }));
    });
  }
  var viewerText = "";
  function openViewer(id) {
    api("GET", "/api/transcripts/" + id).then(function (t) {
      viewerText = t.text || "";
      $("viewerTitle").textContent = t.source_label;
      // Measured on real speech: the Standard model is noticeably less accurate for these languages (docs/MULTILINGUAL_BENCHMARK_REPORT.md).
      var limited = { fa: 1, hi: 1, zh: 1 }[t.language] ? "Accuracy is limited for this language with the Standard model" : "";
      $("viewerMeta").textContent = [t.language ? "Language: " + t.language.toUpperCase() : "", t.duration_s ? "Duration: " + fmtDur(t.duration_s) : "", fmtWhen(t.created_at), limited].filter(Boolean).join(" · ");
      renderTranscript($("viewerText"), viewerText || "(No speech detected)");
      $("viewerDownload").setAttribute("href", "/api/transcripts/" + id + "/txt");
      openSheet("viewerSheet");
    }).catch(function (e) { toast(e.message); });
  }

  // ------------------------------------------------------------------ sheets
  var lastFocus = null;
  function openSheet(id) { lastFocus = document.activeElement; $(id).hidden = false; document.body.style.overflow = "hidden"; var f = $(id).querySelector("input,button:not([data-close])"); if (f) f.focus(); }
  function closeSheet(id) { $(id).hidden = true; document.body.style.overflow = ""; if (lastFocus && lastFocus.focus) lastFocus.focus(); }

  function openAuth() {
    $("authForm").hidden = false; $("authSent").hidden = true; $("authError").hidden = true;
    syncAuthButtons();
    openSheet("authSheet");
  }
  function syncAuthButtons() {
    var accepted = $("acceptTerms").checked;
    var googleOk = state.me && state.me.google_available;
    var emailOk = state.me && state.me.email_available;
    var local = !!(state.me && state.me.selfhosted);
    $("localForm").hidden = !local;
    $("remoteAuth").hidden = local && !googleOk;       // self-hosted: password sign-in; Google only if this instance configured it
    $("googleBtn").disabled = !accepted || !googleOk;
    $("googleHint").hidden = !!googleOk;
    $("emailBtn").disabled = !accepted || !emailOk;
    $("emailHint").hidden = !!emailOk;                 // the button is inert when the server has no mail delivery: say why
    $("termsHint").hidden = accepted;
  }
  function googleSignIn() {
    if (!$("acceptTerms").checked) { syncAuthButtons(); return; }
    location.href = "/auth/google/start?accept_terms=1&telemetry=" + ($("optTelemetry").checked ? "1" : "0");
  }
  function localSignIn(ev) {
    if (ev) ev.preventDefault();
    if (!$("acceptTerms").checked) { syncAuthButtons(); return; }
    var email = $("localEmail").value.trim(), pw = $("localPass").value;
    if (!email || !pw) { showAuthError("Enter your email and password."); return; }
    $("localBtn").disabled = true;
    api("POST", "/api/local/login", { email: email, password: pw, accept_terms: true, telemetry: $("optTelemetry").checked })
      .then(function () { $("localPass").value = ""; closeSheet("authSheet"); return refreshMe(); })
      .catch(function (e) { showAuthError(e.message); })
      .then(function () { $("localBtn").disabled = false; });
  }
  var lastEmail = "";
  function emailSignIn(ev) {
    if (ev) ev.preventDefault();
    if (!$("acceptTerms").checked) { syncAuthButtons(); return; }
    var email = $("emailInput").value.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { showAuthError("Enter a valid email address."); return; }
    lastEmail = email;
    sendLink();
  }
  function sendLink() {
    $("emailBtn").disabled = true; $("resendBtn").disabled = true;
    api("POST", "/api/auth/email/start", { email: lastEmail, accept_terms: $("acceptTerms").checked, telemetry: $("optTelemetry").checked })
      .then(function (res) {
        $("authForm").hidden = true; $("authSent").hidden = false;
        $("sentTo").textContent = lastEmail; $("sentMinutes").textContent = res.expires_minutes;
        $("devOutboxHint").hidden = !res.dev_outbox;
        cooldown(res.cooldown_s);
      })
      .catch(function (e) {
        if (!$("authSent").hidden) { toast(e.message); cooldown((e.data && e.data.retry_after) || 60); }
        else showAuthError(e.message);
      })
      .then(syncAuthButtons);
  }
  function cooldown(secs) {
    clearInterval(state.resendTimer);
    var left = secs, btn = $("resendBtn");
    btn.disabled = true;
    var tick = function () {
      if (left <= 0) { clearInterval(state.resendTimer); btn.disabled = false; btn.textContent = "Resend link"; return; }
      btn.textContent = "Resend link in " + left + "s"; left -= 1;
    };
    tick(); state.resendTimer = setInterval(tick, 1000);
  }
  function showAuthError(msg) { var e = $("authError"); e.textContent = msg; e.hidden = false; }

  function openTerms() { $("reacceptTerms").checked = false; $("reacceptBtn").disabled = true; openSheet("termsSheet"); }

  // ------------------------------------------------------------------ account UI
  function renderAccountUi() {
    var box = $("drawerAccount"); box.textContent = "";
    $("ilieRightsRow").hidden = true;
    $("ilieRights").checked = false;
    if (signedIn()) {
      box.appendChild(el("div", { text: "Signed in as " + state.me.user.email }));
      var out = el("button", { class: "btn-secondary", type: "button", text: "Sign out" });
      out.addEventListener("click", logout);
      box.appendChild(out);
    } else {
      var inb = el("button", { class: "btn-primary small", type: "button", text: "Sign in" });
      inb.addEventListener("click", function () { closeDrawer(); openAuth(); });
      box.appendChild(inb);
    }
  }

  // ------------------------------------------------------------------ research participation
  var research = { mode: null, status: null };

  function loadResearch() {
    return api("GET", "/api/research").then(function (st) { research.status = st; return st; });
  }

  function anySheetOpen() {
    return ["authSheet", "termsSheet", "viewerSheet", "researchSheet", "feedbackSheet"].some(function (id) { return !$(id).hidden; });
  }

  // Offer once, before the next request, after one successful job.
  var promptPending = null;
  function validResearchInput() {
    if (state.platform === "youtube") return !!ytClassify($("ytInput").value).kind;
    if (state.mode === "upload") return !!state.file;
    if (!state.config) return false;
    var r = InstaLink.classify($("urlInput").value);
    return (r.kind === "post" && state.config.instagram.links_enabled) ||
      (r.kind === "profile" && state.config.instagram.profiles_enabled);
  }
  function maybePromptResearch() {
    if (promptPending) return promptPending;
    if (!signedIn() || !state.me.user.terms_current || !state.me.research_program_enabled ||
        state.jobId || $("startBtn").disabled || anySheetOpen() || !validResearchInput()) return Promise.resolve();
    var email = state.me.user.email;
    function stillEligible() {
      return signedIn() && state.me.user.email === email && !state.jobId &&
        !anySheetOpen() && validResearchInput();
    }
    promptPending = loadResearch().then(function (st) {
      if (!st.prompt_due || !stillEligible()) return;
      return api("POST", "/api/research/prompt-shown").then(function (r) {
        if (r.ok && signedIn() && state.me.user.email === email && !anySheetOpen()) openResearch("prompt");
      });
    }).catch(function () { /* Optional research must not block the service. */ })
      .finally(function () { promptPending = null; });
    return promptPending;
  }

  function openResearch(mode) {
    research.mode = mode;
    $("researchStep1").hidden = false;
    $("researchStep2").hidden = true;
    var bd = $("researchSheet");
    lastFocus = document.activeElement;
    bd.hidden = false;
    document.body.style.overflow = "hidden";
    requestAnimationFrame(function () { requestAnimationFrame(function () { bd.classList.add("is-open"); }); });
    setTimeout(function () { var f = bd.querySelector("#researchAllow"); if (f) f.focus(); }, 60);
  }

  function closeResearch() {
    var bd = $("researchSheet");
    bd.classList.remove("is-open");
    setTimeout(function () { bd.hidden = true; document.body.style.overflow = ""; if (lastFocus && lastFocus.focus) lastFocus.focus(); }, 230);
  }

  // Closing the popup without choosing is recorded as "dismissed" — never as consent.
  function dismissResearch() {
    if (research.deciding) return;
    if (research.mode === "prompt") api("POST", "/api/research/consent", { decision: "dismissed" }).catch(function () {});
    closeResearch();
  }

  function renderResearchCats() {
    var st = research.status, list = $("researchCatList");
    var current = (st.consent && st.consent.status === "granted") ? st.consent.categories : [];
    list.textContent = "";
    st.categories_available.forEach(function (c) {
      var box = el("input", { type: "checkbox", value: c.id, "data-rights": c.requires_rights ? "1" : null });
      box.checked = current.indexOf(c.id) >= 0;
      box.addEventListener("change", syncResearchSave);
      list.appendChild(el("li", null, [el("label", { class: "check" }, [box,
        el("span", null, [el("strong", { text: c.label }), el("span", { class: "cat-desc", text: c.description })])])]));
    });
    $("researchRights").checked = !!(st.consent && st.consent.rights_confirmed && st.consent.status === "granted");
    $("researchStep2Title").textContent = research.mode === "manage" ? "Research data you share" : "Choose what to share";
    syncResearchSave();
  }

  function chosenCats() {
    return Array.prototype.slice.call(document.querySelectorAll("#researchCatList input:checked")).map(function (b) { return b.value; });
  }

  function syncResearchSave() {
    var needsRights = !!document.querySelector('#researchCatList input[data-rights="1"]:checked');
    $("researchRightsRow").hidden = !needsRights;
    $("researchSave").disabled = chosenCats().length === 0 || (needsRights && !$("researchRights").checked);
  }

  function saveResearch() {
    if (research.deciding) return;
    research.deciding = true;
    $("researchAllow").disabled = $("researchDecline").disabled = true;
    api("POST", "/api/research/consent", { decision: "granted", categories: ["ilie_education_insights"], rights_confirmed: false })
      .then(function (st) { research.status = st; closeResearch(); renderResearchSettings(); toast("Thank you. Your research choices are saved."); })
      .catch(function (e) { toast(e.message); })
      .finally(function () { research.deciding = false; $("researchAllow").disabled = $("researchDecline").disabled = false; });
  }

  function declineResearch() {
    if (research.deciding) return;
    research.deciding = true;
    $("researchAllow").disabled = $("researchDecline").disabled = true;
    api("POST", "/api/research/consent", { decision: "declined" })
      .then(function (st) { research.status = st; closeResearch(); renderResearchSettings(); toast("No problem. Nothing will be shared for research."); })
      .catch(function (e) { toast(e.message); })
      .finally(function () { research.deciding = false; $("researchAllow").disabled = $("researchDecline").disabled = false; });
  }

  var deleteArmed = false;
  function renderResearchSettings() {
    var on = !!(state.me && state.me.research_program_enabled);
    $("researchOffRow").hidden = on;
    $("researchSection").hidden = !on;
    if (!on || !research.status) return;
    var st = research.status, c = st.consent, granted = c && c.status === "granted" && c.policy_version === st.policy_version && c.categories.indexOf("ilie_education_insights") >= 0;
    var labels = {};
    st.categories_available.forEach(function (x) { labels[x.id] = x.label; });
    var text = granted ? "You are participating (since " + new Date(c.granted_at).toLocaleDateString() + ", policy v" + c.policy_version + ")."
      : c && c.status === "withdrawn" ? "You withdrew your consent on " + new Date(c.withdrawn_at).toLocaleDateString() + ". Nothing is collected."
      : "You are not participating. Nothing is collected.";
    if (granted && !st.collection_enabled) text += " Research collection is not active yet, so nothing is being collected.";
    $("researchStatus").textContent = text;
    $("researchCatsSummary").textContent = granted ? "Sharing: " + c.categories.map(function (id) { return labels[id] || id; }).join(", ") + "." : "";
    $("researchManage").textContent = granted ? "Review participation" : "Join research";
    $("researchWithdraw").hidden = !granted;
    $("researchDelete").hidden = st.contributions === 0;
    deleteArmed = false;
    $("researchDelete").textContent = "Delete my research contributions (" + st.contributions + ")";
  }

  function renderSettings() {
    $("settingsSignedOut").hidden = signedIn();
    $("settingsSignedIn").hidden = !signedIn();
    if (!signedIn()) return;
    var u = state.me.user, q = state.me.quota;
    $("acctEmail").textContent = u.email;
    $("acctCreated").textContent = new Date(u.created_at).toLocaleDateString();
    $("acctTerms").textContent = u.terms_accepted_at ? new Date(u.terms_accepted_at).toLocaleString() + " (v" + state.me.terms_version + ")" : "Not accepted";
    $("telemetryToggle").checked = !!u.telemetry_consent;
    renderResearchSettings();
    if (state.me.research_program_enabled) loadResearch().then(renderResearchSettings).catch(function () {});
    $("usageDetail").textContent = q.owner_unlimited ? "Owner Account - Unlimited personal daily usage. Server protection limits still apply." : q.requests_remaining + " of " + q.requests_limit + " requests and " + Math.floor(q.audio_seconds_remaining / 60) + " of " + q.audio_minutes_limit +
      " processing minutes remaining. Up to " + q.max_videos_per_request + " videos per request, " + q.max_video_minutes + " minutes per video, " + q.max_upload_mb + " MB per upload. Resets " + new Date(q.reset_at).toLocaleString() + ".";
  }

  function renderAbout() {
    if (!state.config) return;
    var ul = $("aboutModels"); ul.textContent = "";
    state.config.models.forEach(function (m) {
      ul.appendChild(el("li", null, [m.premium ? diamond() : icon("wave", "ic-wave"),
        el("span", { text: m.tier + " — " + m.name + " — " + (m.enabled ? "Local, free" : "Not enabled (see ENABLED_MODELS)") })]));
    });
    var l = state.config.limits;
    $("aboutLimits").textContent = l.requests_per_day + " requests and " + l.audio_minutes_per_day + " minutes of audio per day; up to " + l.videos_per_request +
      " videos per request; " + l.video_minutes + " minutes per video; " + l.upload_mb + " MB per upload; one active request at a time.";
    $("appVersion").textContent = state.config.version;
    $("appBuild").textContent = state.config.build || "";
  }

  function logout() {
    api("POST", "/api/auth/logout").catch(function () {}).then(function () {
      state.jobId = null; clearTimeout(state.pollTimer);
      return refreshMe();
    }).then(function () { $("progress").hidden = true; $("results").hidden = true; $("startBtn").disabled = false; loadRecent(); location.hash = "#home"; toast("Signed out"); });
  }

  // ------------------------------------------------------------------ init
  function bind() {
    $("shareAppBtn").addEventListener("click", async function () {
      var url = location.origin + "/";
      if (navigator.share) {
        try { await navigator.share({title: "SToT", url: url}); return; }
        catch (e) { if (e.name === "AbortError") return; }
      }
      try { await navigator.clipboard.writeText(url); toast("App link copied"); }
      catch (e) { window.prompt("Copy app link", url); }
    });
    $("menuBtn").addEventListener("click", openDrawer);
    $("feedbackNav").addEventListener("click", function(e) {
      e.preventDefault(); closeDrawer(); if (!signedIn()) { openAuth(); return; } openSheet("feedbackSheet");
    });
    $("feedbackForm").addEventListener("submit", function(e) {
      e.preventDefault(); $("feedbackSend").disabled=true;
      api("POST", "/api/feedback", {name:$("feedbackName").value,category:$("feedbackCategory").value,message:$("feedbackMessage").value,allow_contact:$("feedbackContact").checked})
        .then(function(){ $("feedbackForm").reset(); closeSheet("feedbackSheet"); toast("Thank you for your feedback."); })
        .catch(function(e){toast(e.message);}).finally(function(){ $("feedbackSend").disabled=false; });
    });
    $("drawerClose").addEventListener("click", closeDrawer);
    $("scrim").addEventListener("click", closeDrawer);
    document.querySelectorAll(".tab").forEach(function (t) { t.addEventListener("click", function () { setMode(t.dataset.mode); }); });
    $("urlInput").addEventListener("input", function (e) {
      updateLinkUi();
      if (e.inputType === "insertFromPaste") maybePromptResearch();
    });
    // Fallback for browsers that do not report insertFromPaste on input.
    $("urlInput").addEventListener("paste", function () { setTimeout(maybePromptResearch, 0); });
    $("fileInput").addEventListener("change", function () { onFile(); maybePromptResearch(); });
    document.querySelector("label.drop").addEventListener("click", function (e) {     // a tap anywhere in the zone opens the picker
      if (e.target !== $("fileInput")) { e.preventDefault(); $("fileInput").click(); }
    });
    $("startBtn").addEventListener("click", start);
    document.querySelectorAll(".ptab").forEach(function (t) { t.addEventListener("click", function () { setPlatform(t.dataset.platform); }); });
    $("ytInput").addEventListener("input", updateYtUi);
    $("ytInput").addEventListener("paste", function () { setTimeout(maybePromptResearch, 0); });
    $("mediaRights").addEventListener("change", function () { $("mp3Notice").hidden = !$("mediaRights").checked; });   // shown only when relevant
    $("cancelBtn").addEventListener("click", cancel);

    $("modelBtn").addEventListener("click", function () { toggleModelList(); });
    $("modelList").addEventListener("click", function (e) { var li = e.target.closest(".model-opt"); if (li) chooseModel(li.dataset.id); });
    $("modelList").addEventListener("keydown", function (e) {
      var opts = Array.prototype.slice.call(document.querySelectorAll(".model-opt"));
      var i = opts.indexOf(document.activeElement);
      if (e.key === "ArrowDown") { e.preventDefault(); opts[Math.min(opts.length - 1, i + 1)].focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); opts[Math.max(0, i - 1)].focus(); }
      else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (i >= 0) chooseModel(opts[i].dataset.id); }
      else if (e.key === "Escape") { toggleModelList(false); $("modelBtn").focus(); }
    });
    document.addEventListener("click", function (e) { if (!$("modelSelect").contains(e.target)) toggleModelList(false); });

    document.querySelectorAll(".sheet-backdrop").forEach(function (bd) {
      bd.addEventListener("click", function (e) { if (e.target === bd || e.target.closest("[data-close]")) { if (bd.id !== "termsSheet") closeSheet(bd.id); } });
    });
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      if (!$("researchSheet").hidden) { dismissResearch(); return; }
      ["authSheet", "viewerSheet", "feedbackSheet"].forEach(function (id) { if (!$(id).hidden) closeSheet(id); });
      closeDrawer();
    });
    document.querySelectorAll('[data-action="signin"]').forEach(function (b) { b.addEventListener("click", openAuth); });

    $("acceptTerms").addEventListener("change", syncAuthButtons);
    $("localForm").addEventListener("submit", localSignIn);
    $("googleBtn").addEventListener("click", googleSignIn);
    $("emailForm").addEventListener("submit", emailSignIn);
    $("resendBtn").addEventListener("click", sendLink);
    $("changeEmail").addEventListener("click", function () { $("authSent").hidden = true; $("authForm").hidden = false; syncAuthButtons(); });

    $("reacceptTerms").addEventListener("change", function () { $("reacceptBtn").disabled = !$("reacceptTerms").checked; });
    $("reacceptBtn").addEventListener("click", function () {
      api("POST", "/api/consent/terms", { accept_terms: true }).then(refreshMe).then(function () { closeSheet("termsSheet"); toast("Thank you"); })
        .catch(function (e) { toast(e.message); });
    });

    $("viewerCopy").addEventListener("click", function () { copyText(viewerText); });
    $("historySearch").addEventListener("input", function () { clearTimeout(searchTimer); searchTimer = setTimeout(loadHistory, 250); });

    $("telemetryToggle").addEventListener("change", function () {
      var on = $("telemetryToggle").checked;
      api("POST", "/api/settings/telemetry", { enabled: on }).then(function () {
        state.me.user.telemetry_consent = on; toast(on ? "Thank you — anonymous performance data is on." : "Consent withdrawn. No further data will be collected.");
      }).catch(function (e) { $("telemetryToggle").checked = !on; toast(e.message); });
    });
    $("logoutBtn").addEventListener("click", logout);
    $("deleteConfirm").addEventListener("input", function () { $("deleteBtn").disabled = $("deleteConfirm").value.trim() !== "DELETE"; });
    $("deleteBtn").addEventListener("click", function () {
      api("POST", "/api/account/delete", { confirm: $("deleteConfirm").value.trim() }).then(function () {
        $("deleteConfirm").value = ""; $("deleteBtn").disabled = true;
        return refreshMe();
      }).then(function () { loadRecent(); location.hash = "#home"; toast("Your account and data were deleted."); })
        .catch(function (e) { toast(e.message); });
    });

    window.addEventListener("hashchange", route);

    $("researchAllow").addEventListener("click", saveResearch);
    $("researchDecline").addEventListener("click", declineResearch);
    $("researchClose").addEventListener("click", dismissResearch);
    $("researchSheet").addEventListener("click", function (e) { if (e.target === $("researchSheet")) dismissResearch(); });
    $("researchRights").addEventListener("change", syncResearchSave);
    $("researchSave").addEventListener("click", saveResearch);
    $("researchBack").addEventListener("click", function () {
      if (research.mode === "prompt") { $("researchStep2").hidden = true; $("researchStep1").hidden = false; }
      else closeResearch();
    });
    $("researchManage").addEventListener("click", function () { loadResearch().then(function () { openResearch("manage"); }); });
    $("researchWithdraw").addEventListener("click", function () {
      api("POST", "/api/research/withdraw").then(function (st) { research.status = st; renderResearchSettings(); toast("Consent withdrawn. Research collection has stopped."); })
        .catch(function (e) { toast(e.message); });
    });
    $("researchDelete").addEventListener("click", function () {
      if (!deleteArmed) { deleteArmed = true; $("researchDelete").textContent = "Tap again to permanently delete"; return; }
      api("POST", "/api/research/delete-contributions").then(function (st) { research.status = st; renderResearchSettings(); toast("Your research contributions were deleted."); })
        .catch(function (e) { toast(e.message); });
    });
  }

  function authErrorFromUrl() {
    var p = new URLSearchParams(location.search), code = p.get("auth_error");
    if (!code) return;
    history.replaceState(null, "", location.pathname + location.hash);
    toast(({
      terms_required: "Please accept the Privacy Policy & Terms of Use to continue.",
      google_unavailable: "Google sign-in is not configured yet.",
      google_cancelled: "Google sign-in was cancelled.",
      google_failed: "Google sign-in failed. Please try again.",
      rate_limited: "Too many attempts. Please wait and try again."
    })[code] || "Sign-in failed.");
  }

  function init() {
    bind(); bindIg(); bindYtUpload();
    Promise.all([api("GET", "/api/config"), api("GET", "/api/me")]).then(function (r) {
      state.config = r[0]; state.me = r[1];
      var mvIn = $("maxVideos");
      mvIn.addEventListener("input", function () { var n = parseInt(mvIn.value, 10); if (isFinite(n)) { syncMv(Math.min(batchCfg().max, Math.max(batchCfg().min, n))); updateLinkUi(); } });
      mvIn.addEventListener("blur", function () { syncMv(mvValue()); updateLinkUi(); });
      $("mvMinus").addEventListener("click", function () { syncMv(mvValue() - 1); updateLinkUi(); });
      $("mvPlus").addEventListener("click", function () { syncMv(mvValue() + 1); updateLinkUi(); });
      syncMv(batchCfg().default || 5);
      var yc = $("ytChips");
      (state.config.youtube.sizes || [10, 20, 50, 100]).forEach(function (n) {
        var b = el("button", { type: "button", class: "chip" + (n === 10 ? " is-on" : ""), "data-n": String(n) }, [String(n), gem(14)]);
        b.addEventListener("click", function () {
          $("ytSize").value = String(n);
          yc.querySelectorAll(".chip").forEach(function (x) { x.classList.toggle("is-on", x === b); });
        });
        yc.appendChild(b);
      });
      var lang = $("language"); lang.textContent = "";
      state.config.languages.forEach(function (l) { lang.appendChild(el("option", { value: l.code, text: l.name })); });
      var lim = state.config.limits;
      $("fileLimits").textContent = "MP4, MOV, WEBM · up to " + lim.upload_mb + " MB · " + lim.video_minutes + " min";
      renderModels(); renderQuota(); renderAccountUi(); updateLinkUi(); route(); loadRecent(); authErrorFromUrl(); igFromUrl(); renderIg(); loadYtStatus(); checkNotifications();
      if (signedIn()) {
        if (!state.me.user.terms_current) openTerms();
        resumeActive();
      }
    }).catch(function (e) { toast(e.message); });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
