/* Локализация интерфейса (ru / en). Ключ перевода — сам русский текст: SS.t("Загрузите документы").
   Английские строки — в SS.dict.en (js/i18n-en.js). Нет перевода — показывается русский оригинал.
   Параметры подставляются в {имя}; значения вставляются как есть (HTML-экранирование — на вызывающей стороне).
   Язык хранится в localStorage (ss_lang); ?lang=en в адресе включает английский и запоминает выбор. */
(function () {
  var SS = (window.SS = window.SS || { pages: {} });
  var LANGS = ["ru", "en"], KEY = "ss_lang";
  SS.dict = SS.dict || {};

  function readLang() {
    try {
      var q = /[?&]lang=(ru|en)(?:&|#|$)/.exec(location.search);
      if (q) { localStorage.setItem(KEY, q[1]); return q[1]; }
      var v = localStorage.getItem(KEY);
      return LANGS.indexOf(v) > -1 ? v : "ru";
    } catch (e) { return "ru"; }
  }
  SS.lang = readLang();
  SS.locale = function () { return SS.lang === "en" ? "en-GB" : "ru-RU"; };

  function fill(s, p) {
    return p ? s.replace(/\{(\w+)\}/g, function (m, k) { return p[k] == null ? m : p[k]; }) : s;
  }
  SS.t = function (ru, params) {
    var d = SS.dict[SS.lang];
    return fill(d && Object.prototype.hasOwnProperty.call(d, ru) ? d[ru] : ru, params);
  };
  /* Склонение по числу. Ключ — три русские формы через «|» ("силлабус|силлабуса|силлабусов");
     английский перевод — "syllabus|syllabi" (форма для 1 и «остальное»). */
  SS.tp = function (n, forms) {
    var d = SS.dict[SS.lang], f = (d && Object.prototype.hasOwnProperty.call(d, forms) ? d[forms] : forms).split("|");
    var a = n % 10, b = n % 100;
    var i = SS.lang === "en" ? (n === 1 ? 0 : 1) : a === 1 && b !== 11 ? 0 : a >= 2 && a <= 4 && (b < 12 || b > 14) ? 1 : 2;
    return f[Math.min(i, f.length - 1)];
  };

  /* <html lang>, заголовок и описание страницы (заголовок раздела выставляет роутер) */
  SS.applyLang = function () {
    document.documentElement.lang = SS.lang;
    document.title = SS.t("SkillSync AI — от учебной программы до первой работы");
    var m = document.querySelector('meta[name="description"]');
    if (m) m.setAttribute("content", SS.t("ИИ сравнивает силлабусы или рабочий учебный план с реальными вакансиями Казахстана и строит роадмап с бесплатными ресурсами."));
  };
  SS.setLang = function (l) {
    if (LANGS.indexOf(l) < 0 || l === SS.lang) return;
    SS.lang = l;
    try { localStorage.setItem(KEY, l); } catch (e) { /* без хранилища выбор живёт до перезагрузки */ }
    SS.applyLang();
    if (SS.rerender) SS.rerender();
  };
  SS.applyLang();
})();
