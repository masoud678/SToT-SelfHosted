// Instagram link detection. Mirrors app/instagram.py classify(); the backend is authoritative.
(function (global) {
  "use strict";
  var HOSTS = ["instagram.com", "www.instagram.com", "m.instagram.com"];
  var RESERVED = ["accounts", "explore", "direct", "stories", "about", "developer", "legal", "p", "reel", "reels",
    "tv", "tags", "locations", "web", "challenge", "emails", "session", "privacy", "terms", "help", "api",
    "graphql", "oauth", "static", "invites", "ar"];
  var USERNAME = /^(?!.*\.\.)(?!\.)[A-Za-z0-9._]{1,30}$/;
  var SHORTCODE = /^[A-Za-z0-9_-]{5,64}$/;

  function okUser(s) { return USERNAME.test(s) && s.charAt(s.length - 1) !== "."; }

  function classify(raw) {
    var text = (raw || "").trim();
    if (!text) return { kind: null, code: "empty_url" };
    if (!/^https?:\/\//i.test(text)) text = "https://" + text;
    var u;
    try { u = new URL(text); } catch (e) { return { kind: null, code: "invalid_url", message: "This does not look like a valid link." }; }
    if (HOSTS.indexOf(u.hostname.toLowerCase()) < 0) {
      return { kind: null, code: "unsupported_platform", message: "Only Instagram links are supported." };
    }
    var segs = u.pathname.split("/").filter(Boolean);
    if (!segs.length) return { kind: null, code: "invalid_url", message: "Add a profile name, reel, or post to the Instagram link." };
    var first = segs[0].toLowerCase();
    if (["p", "reel", "reels", "tv"].indexOf(first) >= 0 && segs.length >= 2 && SHORTCODE.test(segs[1])) {
      return { kind: "post", label: first === "p" ? "Post" : first === "tv" ? "Video" : "Reel" };
    }
    if (segs.length >= 3 && okUser(segs[0]) && ["p", "reel", "tv"].indexOf(segs[1].toLowerCase()) >= 0 && SHORTCODE.test(segs[2])) {
      return { kind: "post", label: segs[1].toLowerCase() === "p" ? "Post" : "Reel" };
    }
    if (first === "share") {
      if ((segs.length === 2 && SHORTCODE.test(segs[1])) ||
          (segs.length === 3 && ["p", "reel"].indexOf(segs[1]) >= 0 && SHORTCODE.test(segs[2]))) {
        return { kind: "post", label: "Shared Post / Reel" };
      }
      return { kind: null, code: "invalid_url", message: "Invalid Instagram share link." };
    }
    if (first === "stories" || first === "s") {
      return { kind: null, code: "unsupported_link", message: "Stories and highlights are not supported. Use a profile, reel, or post link." };
    }
    if (RESERVED.indexOf(first) >= 0) {
      return { kind: null, code: "unsupported_link", message: "This Instagram page is not a profile, reel, or post." };
    }
    if (okUser(segs[0]) && (segs.length === 1 || ["reels", "tagged", "videos"].indexOf(segs[1].toLowerCase()) >= 0)) {
      return { kind: "profile", label: "Profile", username: segs[0].toLowerCase() };
    }
    return { kind: null, code: "invalid_url", message: "This Instagram link is not a profile, reel, or post." };
  }

  global.InstaLink = { classify: classify };
})(window);
