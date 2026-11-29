/* Оболочка приложения и роутер (hash-маршруты: работает без сервера и сборки) */
(function () {
  var SS = window.SS, t = SS.t;
  // [путь, подпись в меню, иконка, заголовок раздела, нужен отчёт]; тексты переводятся при отрисовке
  var NAV = [
    ["/", "АНАЛИЗ", "home", "Анализ программы", false], ["/report", "ОБЗОР", "trend", "Обзор отчёта", true],
    ["/xray", "РЕНТГЕН", "scan", "Рентген программы", true], ["/roadmap", "РОАДМАП", "route", "Роадмап", true],
    ["/electives", "ЭЛЕКТИВЫ", "leaf", "Советы по элективам", true],
    ["/market", "РЫНОК", "market", "Пульс рынка", true], ["/project", "ПРОЕКТ", "proj", "Пет-проект", true],
    ["/resume", "РЕЗЮМЕ", "cv", "Резюме XYZ", true], ["/system", "СИСТЕМА", "set", "Система", false]
  ];
  var online = null;

  function shell() {
    var rail = NAV.map(function (n, i) {
      var sp = n[0] === "/system" ? '<div class="sp"></div>' : "";
      return sp + '<a class="nv" href="#' + n[0] + '" data-r="' + n[0] + '"><i>' + SS.ic(n[2]) + "</i>" + t(n[1]) + "</a>";
    }).join("");
    var lang = ["ru", "en"].map(function (l) {
      return '<button type="button" data-l="' + l + '" class="' + (SS.lang === l ? "on" : "") + '" aria-pressed="' + (SS.lang === l) + '">' + l.toUpperCase() + "</button>";
    }).join("");
    document.getElementById("app").innerHTML =
      '<div class="app"><nav class="rail" aria-label="' + t("Разделы") + '"><a class="logo" href="#/"><span class="leaf"></span>SkillSync</a>' + rail + "</nav>" +
      '<div class="main"><header class="top"><div class="l"><button class="back" id="back" aria-label="' + t("Назад") + '">' + SS.ic("back") + '</button><span class="crumb" id="crumb"></span><span id="ctx"></span></div><div class="l"><div class="lang" id="lang" role="group" aria-label="Language">' + lang + '</div><span class="pill" id="st"><i></i><span>' + t("Проверяем бэкенд…") + "</span></span></div></header>" +
      '<main class="panel" id="panel"></main></div></div>';
    document.getElementById("back").onclick = function () { history.length > 1 ? history.back() : (location.hash = "#/"); };
    document.getElementById("lang").onclick = function (e) { var b = e.target.closest("[data-l]"); if (b) SS.setLang(b.dataset.l); };
  }

  SS.setStatus = function (ok) {
    online = ok;
    var el = document.getElementById("st"); if (!el) return;
    el.className = "pill " + (ok ? "ok" : "bad");
    el.innerHTML = "<i></i><span>" + (ok ? t("Бэкенд: онлайн") : t("Бэкенд: недоступен")) + "</span>";
    el.title = SS.store.apiBase();
  };
  function ping() { SS.api.health().then(function () { SS.setStatus(true); }, function () { SS.setStatus(false); }); }

  SS.updateTop = function () {
    var rep = SS.store.current(), el = document.getElementById("ctx");
    if (!el) return;
    el.innerHTML = rep ? '<span class="pill">' + (SS.isRup(rep) ? t("РУП") + " · " : "") + SS.esc(rep.data.target_role) + " · " + SS.regionName(rep.data.region_mode) + "</span>" : "";
    Array.prototype.forEach.call(document.querySelectorAll(".rail a.nv"), function (a) {
      var n = NAV.filter(function (x) { return x[0] === a.dataset.r; })[0];
      a.style.opacity = (n[4] && !rep) || (n[0] === "/electives" && !SS.isRup(rep)) ? ".45" : "";
    });
  };

  function route() {
    var path = (location.hash.replace(/^#/, "") || "/").split("?")[0];
    if (path === "") path = "/";
    var n = NAV.filter(function (x) { return x[0] === path; })[0] || NAV[0];
    var key = n[0] === "/" ? "home" : n[0].slice(1);
    Array.prototype.forEach.call(document.querySelectorAll(".rail a.nv"), function (a) {
      var on = a.dataset.r === n[0]; a.classList.toggle("on", on); on ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
    });
    document.getElementById("crumb").textContent = t(n[3]);
    document.title = t(n[3]) + " · SkillSync AI";
    var panel = document.getElementById("panel"), view = document.createElement("div");
    view.className = "view"; panel.replaceChildren(view);
    SS.updateTop();
    try { SS.pages[key](view, SS.store.current()); }
    catch (e) {
      console.error(e);
      view.innerHTML = '<div class="alert e">' + SS.ic("warn") + "<div><b>" + t("Не удалось показать страницу.") + "</b> " + t("Возможно, отчёт повреждён: удалите его в истории и запустите анализ заново.") + "</div></div>" + '<a class="btn" href="#/">' + t("К анализу") + "</a>";
    }
    window.scrollTo(0, 0);
    if (online === null) ping();
  }

  /* Смена языка: перерисовать оболочку и текущий раздел, сохранив прокрутку и статус бэкенда */
  SS.rerender = function () {
    var y = window.scrollY;
    shell();
    if (online !== null) SS.setStatus(online);
    route();
    window.scrollTo({ top: y, left: 0, behavior: "instant" }); // в CSS включена плавная прокрутка, а route() только что сбросил её к 0
  };

  shell();
  window.addEventListener("hashchange", route);
  route();
  setInterval(ping, 30000);
})();
