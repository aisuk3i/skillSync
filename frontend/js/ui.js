/* SkillSync AI — общие UI-хелперы (классические скрипты, без сборки: работает и с file://) */
(function () {
  var SS = (window.SS = window.SS || { pages: {} });

  SS.esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  SS.safeUrl = function (u) {
    try { var x = new URL(u); return x.protocol === "http:" || x.protocol === "https:" ? x.href : "#"; } catch (e) { return "#"; }
  };
  SS.host = function (u) { try { return new URL(u).hostname.replace(/^www\./, ""); } catch (e) { return ""; } };
  SS.fmtKzt = function (n) { return n ? new Intl.NumberFormat(SS.locale()).format(Math.round(n)) + " ₸" : SS.t("не указана"); };
  SS.fmtNum = function (n) { return new Intl.NumberFormat(SS.locale()).format(n || 0); };
  SS.pct = function (n) { var s = (Math.round((n || 0) * 10) / 10).toString(); return (SS.lang === "en" ? s : s.replace(".", ",")) + "%"; };
  SS.fmtDate = function (iso) {
    if (!iso) return "—";
    var d = new Date(iso);
    return isNaN(d) ? String(iso) : d.toLocaleString(SS.locale(), { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
  };
  SS.fmtSize = function (b) { return b > 1048576 ? (b / 1048576).toFixed(1) + " " + SS.t("МБ") : Math.max(1, Math.round(b / 1024)) + " " + SS.t("КБ"); };
  SS.regionName = function (r) { return r === "remote" ? SS.t("Удалённо") : SS.t("Казахстан"); };

  var P = {
    home: '<path d="M3 11l9-8 9 8M5 10v10h14V10"/>',
    scan: '<path d="M4 8V5a1 1 0 011-1h3M16 4h3a1 1 0 011 1v3M20 16v3a1 1 0 01-1 1h-3M8 20H5a1 1 0 01-1-1v-3M4 12h16"/>',
    route: '<circle cx="6" cy="18" r="2"/><circle cx="18" cy="6" r="2"/><path d="M8 18h5a4 4 0 000-8h-2a4 4 0 010-4h5"/>',
    proj: '<rect x="3" y="7" width="18" height="13" rx="3"/><path d="M9 7V5a2 2 0 012-2h2a2 2 0 012 2v2"/>',
    set: '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1"/>',
    back: '<path d="M15 6l-6 6 6 6"/>', arr: '<path d="M9 6l6 6-6 6"/>',
    chk: '<path d="M5 12l5 5 9-10"/>', up: '<path d="M12 16V5M7 10l5-5 5 5M5 19h14"/>',
    doc: '<path d="M7 3h7l5 5v13H7zM14 3v5h5"/>', spark: '<path d="M12 3l2 6 6 2-6 2-2 6-2-6-6-2 6-2z"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 00-1-1H5a1 1 0 00-1 1v10a1 1 0 001 1h3"/>',
    trend: '<path d="M3 17l6-6 4 4 8-9M15 6h6v6"/>', clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    market: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>', cv: '<circle cx="12" cy="8" r="4"/><path d="M4 21c1-5 4-7 8-7s7 2 8 7"/>',
    ext: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 01-1 1H5a1 1 0 01-1-1V7a1 1 0 011-1h5"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>', dl: '<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>',
    money: '<circle cx="12" cy="12" r="9"/><path d="M14.5 9.5A2.5 2.5 0 0012 8c-1.5 0-2.5.8-2.5 2s1 1.7 2.5 2 2.5.8 2.5 2-1 2-2.5 2a2.6 2.6 0 01-2.5-1.5M12 6v2M12 16v2"/>',
    warn: '<path d="M12 3l10 18H2zM12 10v5M12 18v.5"/>', srch: '<path d="M11 4a7 7 0 100 14 7 7 0 000-14zM20 20l-4-4"/>',
    leaf: '<path d="M5 19C5 9 11 5 20 4c0 9-4 15-13 15zM5 19l8-8"/>', play: '<path d="M8 5l11 7-11 7z"/>'
  };
  SS.ic = function (k) { return '<svg class="i" viewBox="0 0 24 24" aria-hidden="true">' + (P[k] || "") + "</svg>"; };

  SS.forest = function (id, sky) {
    sky = sky || ["#115566", "#4F93A0", "#F2C7AE"];
    var cols = ["#9BC43C", "#56992F", "#1B693C", "#E4EC81", "#F2A54A", "#56992F"], t = "";
    for (var n = 0; n < 22; n++) {
      var x = 20 + n * 38 + (n % 3) * 6, h = 70 + ((n * 37) % 50);
      t += '<path d="M' + x + " " + (330 - h) + "L" + (x - 18) + " 330H" + (x + 18) + 'Z" fill="' + cols[n % 6] + '"/>';
    }
    return '<svg viewBox="0 0 800 400" preserveAspectRatio="xMidYMax slice" width="100%" height="100%" aria-hidden="true"><defs><linearGradient id="s' + id + '" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="' + sky[0] + '"/><stop offset=".55" stop-color="' + sky[1] + '"/><stop offset="1" stop-color="' + sky[2] + '"/></linearGradient></defs><rect width="800" height="400" fill="url(#s' + id + ')"/><circle cx="560" cy="140" r="46" fill="#FAFCFD" opacity=".85"/><path d="M0 250L120 150L230 240L360 120L500 250L640 160L800 260V340H0Z" fill="#0E4350" opacity=".55"/>' + t + '<rect y="330" width="800" height="70" fill="#115566" opacity=".9"/><path d="M0 350H800M60 372H740" stroke="#F2C7AE" stroke-opacity=".4" stroke-width="3"/></svg>';
  };

  SS.ring = function (pct, color, size) {
    size = size || 150;
    var r = 60, c = 2 * Math.PI * r, v = Math.max(0, Math.min(100, pct)) / 100 * c;
    return '<div class="rg" style="width:' + size + "px;height:" + size + 'px"><svg viewBox="0 0 150 150" width="100%" height="100%"><circle cx="75" cy="75" r="60" fill="none" stroke="#E3EBE5" stroke-width="14"/><circle cx="75" cy="75" r="60" fill="none" stroke="' + (color || "#1B693C") + '" stroke-width="14" stroke-linecap="round" stroke-dasharray="' + v.toFixed(1) + " " + c.toFixed(1) + '"/></svg><b>' + Math.round(pct) + "%</b></div>";
  };
  SS.gauge = function (pct) {
    var len = Math.PI * 60, v = Math.max(0, Math.min(100, pct)) / 100 * len;
    return '<svg width="150" height="86" viewBox="0 0 140 80" aria-hidden="true"><path d="M10 70A60 60 0 0 1 130 70" fill="none" stroke="#fff" stroke-opacity=".65" stroke-width="12" stroke-linecap="round"/><path d="M10 70A60 60 0 0 1 130 70" fill="none" stroke="#F2A54A" stroke-width="12" stroke-linecap="round" stroke-dasharray="' + v.toFixed(1) + " " + len.toFixed(1) + '"/></svg>';
  };

  SS.toast = function (msg, type) {
    var box = document.getElementById("toasts"), el = document.createElement("div");
    el.className = "toast" + (type === "e" ? " e" : ""); el.textContent = msg; box.appendChild(el);
    setTimeout(function () { el.remove(); }, 3800);
  };
  SS.copy = function (text, okMsg) {
    var done = function () { SS.toast(okMsg || SS.t("Скопировано")); };
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).then(done, fallback); } else fallback();
    function fallback() {
      var ta = document.createElement("textarea"); ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); done(); } catch (e) { SS.toast(SS.t("Не удалось скопировать"), "e"); }
      ta.remove();
    }
  };
  SS.download = function (name, text, mime) {
    var a = document.createElement("a"), url = URL.createObjectURL(new Blob([text], { type: mime || "text/plain;charset=utf-8" }));
    a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(url); }, 500);
  };
  SS.highlight = function (text, kws) {
    var t = SS.esc(text);
    var list = (kws || []).filter(Boolean).map(function (k) { return SS.esc(k).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }).sort(function (a, b) { return b.length - a.length; });
    if (!list.length) return t;
    return t.replace(new RegExp("(" + list.join("|") + ")", "gi"), "<mark>$1</mark>");
  };
  SS.empty = function (icon, title, text, action) {
    return '<div class="empty"><div class="ico">' + SS.ic(icon) + '</div><h3 class="h2">' + SS.esc(title) + '</h3><p class="lead" style="max-width:420px">' + SS.esc(text) + "</p>" + (action || "") + "</div>";
  };
  SS.head = function (title, sub, right) {
    return '<div class="head"><div><h1 class="h1">' + SS.esc(title) + "</h1>" + (sub ? '<p class="sm" style="margin-top:6px;font-size:14px">' + sub + "</p>" : "") + "</div>" + (right || "") + "</div>";
  };
  SS.needReport = function () {
    return SS.empty("scan", SS.t("Отчёта пока нет"), SS.t("Загрузите силлабусы или рабочий учебный план (PDF, DOCX, XLSX), и здесь появятся результаты анализа."), '<a class="btn" href="#/">' + SS.t("Загрузить документы") + "</a>");
  };
  /* Тип и имена документов отчёта (старые отчёты из localStorage — без document_type/documents) */
  SS.isRup = function (rep) { return !!rep && rep.data.document_type === "curriculum"; };
  SS.docKind = function (rep) { return SS.isRup(rep) ? SS.t("РУП") : SS.t("Силлабус"); };
  SS.docsLabel = function (rep) {
    var d = (rep && rep.data.documents) || [];
    return d.length ? d.join(" + ") : (rep && rep.fileName) || "—";
  };
  /* Название профессии из каталога по языку интерфейса (в отчёте хранится slug или введённый текст) */
  SS.roleName = function (p) { return (SS.lang === "en" ? p.name_en : p.name_ru) || p.name_ru || p.slug; };
})();
