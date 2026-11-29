/* «Советы по элективам» — elective_recommendations из ответа /api/analyze (только для РУП) */
(function () {
  var SS = window.SS, esc = SS.esc, t = SS.t;

  function skills(list) {
    return (list || []).map(function (s) {
      return '<span class="chip s">' + esc(s.skill) + " · " + Math.round(s.demand_percentage) + "%</span>";
    }).join(" ");
  }

  SS.pages.electives = function (view, rep) {
    if (!rep) { view.innerHTML = SS.needReport(); return; }
    if (!SS.isRup(rep)) {
      view.innerHTML = SS.head(t("Советы по элективам"), esc(SS.docsLabel(rep)), "") +
        SS.empty("leaf", t("Только для рабочего учебного плана"), t("Этот отчёт построен по силлабусам. Загрузите РУП, и ИИ подскажет, какие дисциплины по выбору закрывают пробелы для профессии."), '<a class="btn" href="#/">' + t("Загрузить РУП") + "</a>");
      return;
    }
    var list = rep.data.elective_recommendations || [];
    view.innerHTML = SS.head(t("Советы по элективам"), t("РУП") + ": " + esc(SS.docsLabel(rep)) + " · " + t("профессия:") + " " + esc(rep.data.target_role),
      '<span class="chip g">' + list.length + " " + SS.tp(list.length, "совет|совета|советов") + "</span>") +
      (list.length ? '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px">' + list.map(function (el) {
        var head = (el.semester ? t("{n} семестр", { n: esc(el.semester) }) + " · " : "") + esc(el.group_name);
        var body = el.kind === "slot"
          ? '<p class="sm">' + t("Что искать в каталоге элективов") + '</p><h3 class="h3">' + esc(el.focus || "—") + "</h3>"
          : '<p class="sm">' + t("Рекомендуем") + '</p><h3 class="h3">' + esc(el.recommended) + '</h3><p class="opts">' + t("Варианты:") + " " + (el.options || []).map(function (o) {
              return o === el.recommended ? "<b>" + esc(o) + "</b>" : esc(o);
            }).join(" / ") + "</p>";
        return '<article class="card elc"><div style="display:flex;justify-content:space-between;gap:8px;align-items:center;flex-wrap:wrap"><span class="chip t">' + head + '</span><span class="sm">' + (el.kind === "slot" ? t("дисциплина по выбору") : t("выбор из вариантов")) + "</span></div>" +
          body + '<p class="lead" style="font-size:14px">' + esc(el.reason) + "</p>" +
          (el.market_skills && el.market_skills.length ? '<div style="display:flex;gap:6px;flex-wrap:wrap">' + skills(el.market_skills) + "</div>" : "") + "</article>";
      }).join("") + "</div>" +
      '<div class="alert i" style="margin-top:16px">' + SS.ic("market") + "<div>" + t("Процент у навыка — доля вакансий hh.kz по профессии, где он требуется.") + "</div></div>"
      : SS.empty("leaf", t("Советов нет"), t("В РУП не нашлось групп выбора, которые закрывают пробелы по этой профессии.")));
  };
})();
