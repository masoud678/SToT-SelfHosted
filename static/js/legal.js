// Renders the Markdown drafts in /legal-docs with a small, safe Markdown subset
// (headings, paragraphs, lists, tables, quotes, bold, italics, links). Raw HTML is escaped.
(function () {
  "use strict";
  var DOCS = {
    main: { title: "Privacy & Terms", files: ["PRIVACY_POLICY.md", "TERMS_OF_USE.md"] },
    aup: { title: "Acceptable Use", files: ["ACCEPTABLE_USE_POLICY.md"] },
    copyright: { title: "Copyright", files: ["COPYRIGHT_AND_CONTENT_RIGHTS.md"] },
    retention: { title: "Data Retention", files: ["DATA_RETENTION_AND_DELETION.md"] },
    telemetry: { title: "Telemetry", files: ["TELEMETRY_CONSENT.md"] },
    research: { title: "Research & Data", files: ["RESEARCH_DATA_POLICY.md"] }
  };

  function esc(s) { return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
  function inline(s) {
    s = esc(s);
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, function (_, text, href) {
      if (!/^(https:\/\/|\/(?!\/)|#|mailto:)/.test(href)) return text;
      var ext = /^https:/.test(href) ? ' target="_blank" rel="noopener"' : "";
      return '<a href="' + href + '"' + ext + ">" + text + "</a>";
    });
    return s;
  }
  function slug(t) { return t.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""); }

  function render(md) {
    var lines = md.replace(/\r/g, "").split("\n"), out = [], i = 0;
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) { i++; continue; }
      var h = /^(#{1,3})\s+(.*)$/.exec(line);
      if (h) { var lv = h[1].length; out.push("<h" + lv + ' id="' + slug(h[2]) + '">' + inline(h[2]) + "</h" + lv + ">"); i++; continue; }
      if (/^---+\s*$/.test(line)) { out.push("<hr>"); i++; continue; }
      if (/^\|/.test(line)) {
        var rows = [];
        while (i < lines.length && /^\|/.test(lines[i])) { rows.push(lines[i]); i++; }
        var cells = function (r) { return r.replace(/^\||\|$/g, "").split("|").map(function (c) { return c.trim(); }); };
        var html = "<table><thead><tr>" + cells(rows[0]).map(function (c) { return "<th>" + inline(c) + "</th>"; }).join("") + "</tr></thead><tbody>";
        rows.slice(2).forEach(function (r) { html += "<tr>" + cells(r).map(function (c) { return "<td>" + inline(c) + "</td>"; }).join("") + "</tr>"; });
        out.push(html + "</tbody></table>"); continue;
      }
      if (/^>\s?/.test(line)) {
        var q = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) { q.push(lines[i].replace(/^>\s?/, "")); i++; }
        out.push("<blockquote>" + inline(q.join(" ")) + "</blockquote>"); continue;
      }
      if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
        var ordered = /^\s*\d+\./.test(line), items = [];
        while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
          var item = lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ""); i++;
          while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*]|\d+\.)\s+/.test(lines[i])) { item += " " + lines[i].trim(); i++; }
          items.push("<li>" + inline(item) + "</li>");
        }
        out.push((ordered ? "<ol>" : "<ul>") + items.join("") + (ordered ? "</ol>" : "</ul>")); continue;
      }
      var para = [];
      while (i < lines.length && lines[i].trim() && !/^(#{1,3}\s|---|\||>|\s*([-*]|\d+\.)\s)/.test(lines[i])) { para.push(lines[i].trim()); i++; }
      out.push("<p>" + inline(para.join(" ")) + "</p>");
    }
    return out.join("\n");
  }

  var key = new URLSearchParams(location.search).get("doc") || "main";
  if (!DOCS[key]) key = "main";
  var nav = document.getElementById("legalNav");
  Object.keys(DOCS).forEach(function (k) {
    var a = document.createElement("a");
    a.href = "/legal" + (k === "main" ? "" : "?doc=" + k);
    a.textContent = DOCS[k].title;
    if (k === key) { a.className = "is-active"; a.setAttribute("aria-current", "page"); }
    nav.appendChild(a);
  });
  document.title = DOCS[key].title + " — SToT";
  Promise.all(DOCS[key].files.map(function (f) {
    return fetch("/legal-docs/" + f).then(function (r) { return r.text(); });
  })).then(function (texts) {
    document.getElementById("legalBody").innerHTML = texts.map(render).join("<hr>");
    if (location.hash) { var t = document.getElementById(location.hash.slice(1)); if (t) t.scrollIntoView(); }
  });
})();
