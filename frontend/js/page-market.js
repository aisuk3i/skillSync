/* «Пульс рынка»: статистика вакансий, спрос на навыки и живые вакансии (market_pulse из /api/analyze) */
(function () {
  var SS = window.SS, esc = SS.esc, t = SS.t;
  var st = { q: "", city: "all", sort: "title", sq: "" };

  SS.pages.market = function (view, rep) {
    if (!rep) { view.innerHTML = SS.needReport(); return; }
    var m = rep.data.market_pulse, vac = m.live_vacancies || [], skills = m.top_skills || [];
    var cities = Array.from(new Set(vac.map(function (v) { return v.city; }).filter(Boolean))).sort();
    view.innerHTML =
      SS.head(t("Пульс рынка"), t("Профессия:") + " " + esc(m.target_role) + " · " + SS.regionName(m.region_mode) + " · " + t("источник: hh.kz (снимок в БД)"), "") +
      '<div class="g3"><div class="card stat"><span class="ico">' + SS.ic("market") + '</span><div><span class="sm">' + t("Активных вакансий") + '</span><b>' + SS.fmtNum(m.total_vacancies) + '</b></div></div>' +
      '<div class="card stat"><span class="ico">' + SS.ic("money") + '</span><div><span class="sm">' + t("Средняя зарплата") + '</span><b>' + SS.fmtKzt(m.average_salary_kzt) + "</b>" + (m.vacancies_with_salary ? '<span class="sm">' + t("по {n} {vac} с зарплатой", { n: SS.fmtNum(m.vacancies_with_salary), vac: SS.tp(m.vacancies_with_salary, "вакансии|вакансиям|вакансиям") }) + "</span>" : "") + "</div></div>" +
      '<div class="card stat"><span class="ico">' + SS.ic("spark") + '</span><div><span class="sm">' + t("Навыков в топе") + '</span><b>' + skills.length + "</b></div></div></div>" +
      '<div class="gh" style="grid-template-columns:1fr 1.4fr;align-items:start"><section><h2 class="h2" style="margin-bottom:12px">' + t("Спрос на навыки") + '</h2><div class="card"><input class="inp" id="sq" placeholder="' + t("Найти навык") + '" aria-label="' + t("Найти навык") + '" style="margin-bottom:10px"><div id="sk"></div></div></section>' +
      '<section><h2 class="h2" style="margin-bottom:12px">' + t("Живые вакансии") + '</h2><div class="tools" style="margin-bottom:12px"><input class="inp" id="q" placeholder="' + t("Поиск по названию или компании") + '" aria-label="' + t("Поиск вакансий") + '">' +
      '<select class="inp" id="city" aria-label="' + t("Город") + '" style="width:auto;flex:none"><option value="all">' + t("Все города") + '</option>' + cities.map(function (c) { return '<option value="' + esc(c) + '">' + esc(c) + "</option>"; }).join("") + '</select>' +
      '<select class="inp" id="sort" aria-label="' + t("Сортировка") + '" style="width:auto;flex:none"><option value="title">' + t("По названию") + '</option><option value="company">' + t("По компании") + '</option><option value="salary">' + t("По зарплате") + '</option></select></div>' +
      '<div class="cw" style="padding:0" id="vl"></div></section></div>';

    function paintSkills() {
      var l = skills.filter(function (s) { return s.skill.toLowerCase().indexOf(st.sq.toLowerCase()) > -1; });
      view.querySelector("#sk").innerHTML = l.length ? l.map(function (s) {
        return '<div class="skl"><span>' + esc(s.skill) + '</span><div class="bar"><i style="width:' + s.demand_percentage + '%"></i></div><b>' + Math.round(s.demand_percentage) + "%</b></div>";
      }).join("") : '<p class="lead" style="padding:12px 0">' + t("Навык не найден.") + '</p>';
    }
    function salaryNum(s) { var n = String(s).replace(/\s/g, "").match(/\d+/g); return n ? +n[0] : 0; }
    function paintVac() {
      var l = vac.filter(function (v) {
        var s = (v.title + " " + v.company).toLowerCase();
        return s.indexOf(st.q.toLowerCase()) > -1 && (st.city === "all" || v.city === st.city);
      });
      l.sort(function (a, b) { return st.sort === "salary" ? salaryNum(b.salary_range_kzt) - salaryNum(a.salary_range_kzt) : String(a[st.sort]).localeCompare(String(b[st.sort]), SS.lang); });
      view.querySelector("#vl").innerHTML = !vac.length ? SS.empty("market", t("Вакансий нет"), t("В выборке не оказалось подходящих живых вакансий.")) :
        l.length ? l.map(function (v) {
          return '<div class="vac"><div><b>' + esc(v.title) + '</b><br><span class="sm">' + esc(v.company) + '</span></div><span>' + esc(v.city) + "</span><span>" + esc(v.salary_range_kzt || t("не указана")) + '</span><span class="sm">' + esc(SS.host(v.url)) + '</span><a class="btn s2" href="' + esc(SS.safeUrl(v.url)) + '" target="_blank" rel="noopener noreferrer">' + t("Открыть") + " " + SS.ic("ext") + "</a></div>";
        }).join("") : SS.empty("srch", t("Ничего не найдено"), t("Измените запрос или фильтр города."));
    }
    paintSkills(); paintVac();
    view.querySelector("#sq").oninput = function (e) { st.sq = e.target.value; paintSkills(); };
    view.querySelector("#q").oninput = function (e) { st.q = e.target.value; paintVac(); };
    view.querySelector("#city").onchange = function (e) { st.city = e.target.value; paintVac(); };
    view.querySelector("#sort").onchange = function (e) { st.sort = e.target.value; paintVac(); };
  };
})();
