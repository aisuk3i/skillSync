/* Обзор отчёта, «Рентген силлабуса» и «Роадмап с окупаемостью» — данные из ответа POST /api/analyze */
(function () {
  var SS = window.SS, esc = SS.esc, t = SS.t;

  /* Текущая готовность = базовая + сумма roi_boost отмеченных шагов (не выше потенциальной и 100). */
  SS.liveScore = function (rep) {
    var d = rep.data, p = SS.store.progress(rep.id), add = 0, hours = 0;
    (d.roi_roadmap || []).forEach(function (s) {
      if (p.steps.indexOf(s.step_number) > -1) { add += s.roi_boost; hours += s.hours_required; }
    });
    var cap = Math.min(100, Math.max(d.potential_match_score, d.base_match_score));
    return { score: Math.min(cap, d.base_match_score + add), hours: hours, done: p.steps.length };
  };

  function regionAdvice(d) {
    if (!d.region_advice) return "";
    return '<div class="alert i">' + SS.ic("leaf") + "<div><b>" + (d.region_mode === "remote" ? t("Совет для удалённой работы") : t("Совет для работы в Казахстане")) + ":</b> " + esc(d.region_advice) + "</div></div>";
  }
  function programTitle(rep) {
    return SS.isRup(rep) ? t("Учебный план") : ((rep.data.documents || []).length > 1 ? t("Силлабусы") : t("Силлабус"));
  }
  /* «РУП: » перед именами документов в подзаголовках */
  function docPrefix(rep) { return SS.isRup(rep) ? t("РУП") + ": " : ""; }

  /* ---------- Обзор ---------- */
  SS.pages.report = function (view, rep) {
    if (!rep) { view.innerHTML = SS.needReport(); return; }
    var d = rep.data, m = d.market_pulse, live = SS.liveScore(rep), xr = d.syllabus_xray;
    var steps = (d.roi_roadmap || []), p = SS.store.progress(rep.id);
    var next = steps.filter(function (s) { return p.steps.indexOf(s.step_number) < 0; }).slice(0, 3);
    var top = (m.top_skills || []).slice(0, 5);
    var total = xr.matched_topics.length + xr.outdated_topics.length + xr.blind_spots.length;
    view.innerHTML =
      SS.head(t("Ваш отчёт"), docPrefix(rep) + esc(SS.docsLabel(rep)) + " · " + esc(d.target_role) + " · " + SS.regionName(d.region_mode), '<a class="btn w" href="#/">' + SS.ic("up") + t("Новый анализ") + "</a>") +
      (d.summary ? '<div class="alert i">' + SS.ic("spark") + "<div><b>" + t("Вердикт:") + "</b> " + esc(d.summary) + "</div></div>" : "") +
      (SS.isRup(rep) ? '<div class="alert w">' + SS.ic("leaf") + "<div>" + t("Советы по элективам: {n}.", { n: "<b>" + (d.elective_recommendations || []).length + "</b>" }) + " <a href=\"#/electives\" style=\"font-weight:700\">" + t("Открыть раздел «Элективы» ›") + "</a></div></div>" : "") +
      '<div class="g2"><section class="hero"><div class="tx"><p style="font-weight:600;opacity:.92">' + t("Соответствие рынку сейчас") + '</p><div class="num" style="font-size:96px;margin:8px 0 18px">' + Math.round(d.base_match_score) + '<span style="font-size:44px">%</span></div>' +
      '<div style="display:flex;gap:24px;flex-wrap:wrap"><div class="stat"><span class="mic">' + SS.ic("clock") + "</span><div><span class=\"sm\" style=\"color:#E3F0EF\">" + t("До цели") + "</span><b>" + SS.fmtNum(d.total_roadmap_hours) + " " + t("ч") + '</b></div></div>' +
      '<div class="stat"><span class="mic">' + SS.ic("chk") + '</span><div><span class="sm" style="color:#E3F0EF">' + t("Шагов выполнено") + "</span><b>" + t("{done} из {total}", { done: live.done, total: steps.length }) + "</b></div></div></div></div>" +
      '<div class="art">' + SS.forest("r") + '</div><a class="ct" href="#/roadmap">' + t("ОТКРЫТЬ РОАДМАП ›") + '</a></section>' +
      '<section class="peach"><p style="font-weight:700">' + t("Прогноз после роадмапа") + '</p><div style="display:flex;align-items:center;gap:14px"><span class="num" style="font-size:76px">' + Math.round(d.potential_match_score) + "</span>" + SS.gauge(d.potential_match_score) + '</div>' +
      '<p class="sm" style="color:#5B3B2A">' + t("С учётом ваших отметок готовность уже {pct}.", { pct: "<b>" + SS.pct(live.score) + "</b>" }) + '</p><div class="bar" style="background:rgba(255,255,255,.6)"><i style="width:' + live.score + '%"></i></div>' +
      '<a class="btn" href="#/roadmap" style="margin-top:auto">' + t("Отметить пройденное") + '</a></section></div>' +
      '<div class="g4"><div class="card stat"><span class="ico">' + SS.ic("market") + '</span><div><span class="sm">' + t("Вакансий в выборке") + '</span><b>' + SS.fmtNum(m.total_vacancies) + '</b></div></div>' +
      '<div class="card stat"><span class="ico">' + SS.ic("money") + '</span><div><span class="sm">' + t("Средняя зарплата") + '</span><b>' + SS.fmtKzt(m.average_salary_kzt) + '</b></div></div>' +
      '<div class="card stat"><span class="ico">' + SS.ic("scan") + '</span><div><span class="sm">' + t("Тем в программе") + '</span><b>' + total + '</b></div></div>' +
      '<div class="card stat"><span class="ico">' + SS.ic("trend") + '</span><div><span class="sm">' + t("Потенциал роста") + '</span><b>+' + SS.pct(Math.max(0, d.potential_match_score - d.base_match_score)) + "</b></div></div></div>" +
      regionAdvice(d) +
      '<div class="g3"><section><h2 class="h2" style="margin-bottom:12px">' + programTitle(rep) + '</h2><div class="card">' +
      [[t("Актуально"), xr.matched_topics.length, "g", "var(--gr)"], [t("Слепые зоны"), xr.blind_spots.length, "a", "var(--am)"], [t("Устарело"), xr.outdated_topics.length, "o", "var(--co)"]].map(function (x) {
        return '<div class="rw"><div class="t"><b>' + x[0] + '</b><div class="bar" style="margin-top:8px"><i style="width:' + (total ? x[1] / total * 100 : 0) + "%;background:" + x[3] + '"></i></div></div><span class="chip ' + x[2] + '">' + x[1] + "</span></div>";
      }).join("") + '<a class="btn w s2" href="#/xray" style="margin-top:12px">' + t("Открыть рентген") + '</a></div></section>' +
      '<section><h2 class="h2" style="margin-bottom:12px">' + t("Дальше по плану") + '</h2><div class="card">' +
      (next.length ? next.map(function (s) { return '<div class="rw"><span class="ico">' + SS.ic("route") + '</span><div class="t"><b>' + esc(s.skill_name) + '</b><span class="sm">' + s.hours_required + " " + t("ч") + " · " + t("бесплатно") + "</span></div><span class=\"chip g\">+" + SS.pct(s.roi_boost) + "</span></div>"; }).join("") : '<p class="lead" style="padding:14px 0">' + t("Все шаги выполнены. Откройте пет-проект.") + '</p>') + "</div></section>" +
      '<section><h2 class="h2" style="margin-bottom:12px">' + t("Спрос на навыки") + '</h2><div class="card">' +
      (top.length ? top.map(function (s) { return '<div class="skl" style="grid-template-columns:110px 1fr 46px"><span>' + esc(s.skill) + '</span><div class="bar"><i style="width:' + s.demand_percentage + '%"></i></div><b>' + Math.round(s.demand_percentage) + "%</b></div>"; }).join("") : '<p class="lead">' + t("Нет данных.") + '</p>') + '<a class="btn w s2" href="#/market" style="margin-top:12px">' + t("Пульс рынка") + '</a></div></section></div>';
  };

  /* ---------- Рентген силлабуса ---------- */
  var xf = "all", xq = "";
  SS.pages.xray = function (view, rep) {
    if (!rep) { view.innerHTML = SS.needReport(); return; }
    var d = rep.data, x = d.syllabus_xray;
    var all = [].concat(
      x.matched_topics.map(function (s) { return { t: s, c: "m" }; }),
      x.outdated_topics.map(function (s) { return { t: s, c: "o" }; }),
      x.blind_spots.map(function (s) { return { t: s, c: "b" }; }));
    var meta = { m: [t("Актуально"), "g", "✓", t("Есть в силлабусе и востребовано")], o: [t("Устарело"), "o", "✕", t("Редко встречается в вакансиях")], b: [t("Слепая зона"), "a", "!", t("Нужно на работе, но нет в программе")] };
    view.innerHTML =
      SS.head(t("Рентген программы"), docPrefix(rep) + esc(SS.docsLabel(rep)) + " · " + t("сравнение с рынком:") + " " + esc(d.target_role), "") +
      '<div class="gs"><div><div style="display:flex;align-items:center;gap:16px;margin-bottom:20px">' + SS.ring(d.base_match_score, "#1B693C", 120) + '<div><h2 class="h2">' + t("Совпадение") + '</h2><p class="sm">' + t("с требованиями вакансий") + '</p></div></div><div id="leg"></div>' +
      '<div class="alert i" style="margin-top:6px">' + SS.ic("leaf") + "<div>" + t("Переучиваться с нуля не нужно: база из вуза уже закрывает {pct} требований. Осталось закрыть слепые зоны.", { pct: SS.pct(d.base_match_score) }) + "</div></div></div>" +
      '<div><div class="tools" style="margin-bottom:16px"><div class="tg" id="flt"></div><input class="inp" id="q" placeholder="' + t("Поиск по темам") + '" aria-label="' + t("Поиск по темам") + '" style="max-width:280px"></div><div class="g3" id="tiles" style="grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:14px"></div></div></div>';
    function paint() {
      var cnt = { m: x.matched_topics.length, o: x.outdated_topics.length, b: x.blind_spots.length };
      view.querySelector("#leg").innerHTML = ["m", "b", "o"].map(function (k) {
        return '<button class="leg' + (xf === k ? " on" : "") + '" data-k="' + k + '"><span class="chip ' + meta[k][1] + '">' + meta[k][2] + '</span><span style="flex:1"><b style="font:700 14px Manrope,Inter,system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif">' + meta[k][0] + '</b><br><span class="sm">' + meta[k][3] + '</span></span><b style="font:800 20px Manrope,Inter,system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif">' + cnt[k] + "</b></button>";
      }).join("");
      view.querySelector("#flt").innerHTML = [["all", t("Все {n}", { n: all.length })], ["m", t("Актуально")], ["o", t("Устарело")], ["b", t("Слепые зоны")]].map(function (f) { return '<button class="' + (xf === f[0] ? "on" : "") + '" data-k="' + f[0] + '">' + f[1] + "</button>"; }).join("");
      var list = all.filter(function (i) { return (xf === "all" || i.c === xf) && i.t.toLowerCase().indexOf(xq.toLowerCase()) > -1; });
      view.querySelector("#tiles").innerHTML = list.length ? list.map(function (i) {
        var mt = meta[i.c];
        return '<div class="tile ' + (i.c === "m" ? "" : i.c) + '"><span class="chip ' + mt[1] + '" style="align-self:flex-start">' + mt[2] + " " + mt[0] + "</span><b>" + esc(i.t) + "</b></div>";
      }).join("") : '<div style="grid-column:1/-1">' + SS.empty("scan", t("Ничего не найдено"), t("Измените фильтр или поисковый запрос.")) + "</div>";
    }
    paint();
    view.onclick = function (e) {
      var b = e.target.closest("[data-k]"); if (!b) return;
      xf = b.dataset.k === xf && b.classList.contains("leg") ? "all" : b.dataset.k; paint();
    };
    view.querySelector("#q").oninput = function (e) { xq = e.target.value; paint(); };
  };

  /* ---------- Роадмап ---------- */
  var sortBy = "plan";
  SS.pages.roadmap = function (view, rep) {
    if (!rep) { view.innerHTML = SS.needReport(); return; }
    var d = rep.data, steps = d.roi_roadmap || [], tops = (d.market_pulse.top_skills || []);
    function tok(s) { return String(s).toLowerCase().split(/[^a-zа-я0-9+#.]+/).filter(Boolean); }
    function demand(name) {
      var n = name.toLowerCase().trim(), nt = tok(name), hit = null;
      tops.forEach(function (s) {
        if (hit) return;
        var k = s.skill.toLowerCase().trim(), kt = tok(s.skill);
        if (k === n) hit = s;
      });
      if (!hit) tops.forEach(function (s) {
        if (hit) return;
        var kt = tok(s.skill);
        if (kt.length && kt.every(function (w) { return nt.indexOf(w) > -1; })) hit = s;
      });
      return hit ? hit.demand_percentage : null;
    }
    function render() {
      var p = SS.store.progress(rep.id), live = SS.liveScore(rep);
      var list = steps.slice();
      if (sortBy === "roi") list.sort(function (a, b) { return b.roi_boost / b.hours_required - a.roi_boost / a.hours_required; });
      if (sortBy === "hours") list.sort(function (a, b) { return a.hours_required - b.hours_required; });
      var left = steps.reduce(function (s, x) { return s + (p.steps.indexOf(x.step_number) < 0 ? x.hours_required : 0); }, 0);
      view.innerHTML =
        SS.head(t("Роадмап с окупаемостью времени"), t("Отмечайте пройденные шаги: индекс готовности пересчитывается сразу."), '<button class="btn w s2" id="rs">' + t("Сбросить отметки") + '</button>') +
        regionAdvice(d) +
        '<div class="g2"><section class="card" style="display:flex;gap:22px;align-items:center;flex-wrap:wrap">' + SS.ring(live.score, "#1B693C", 130) +
        '<div style="flex:1;min-width:200px"><p class="sm">' + t("Готовность к рынку") + '</p><p><b class="h1" style="font-size:34px">' + SS.pct(d.base_match_score) + "</b> <span class=\"sm\">" + t("было") + "</span> &nbsp;→&nbsp; <b class=\"h1\" style=\"font-size:34px;color:var(--dg)\">" + SS.pct(d.potential_match_score) + '</b> <span class="sm">' + t("цель") + '</span></p>' +
        '<div class="bar" style="margin:12px 0 6px;position:relative"><i style="position:absolute;left:0;width:' + d.potential_match_score + '%;background:#CFE8B0"></i><i style="position:absolute;left:0;width:' + live.score + '%"></i></div>' +
        '<p class="sm">' + t("Сейчас {pct} с учётом ваших отметок · осталось {left} ч из {total} ч", { pct: "<b>" + SS.pct(live.score) + "</b>", left: left, total: d.total_roadmap_hours }) + "</p></div></section>" +
        '<section class="card"><label class="f" for="srt">' + t("Порядок шагов") + '</label><select class="inp" id="srt"><option value="plan"' + (sortBy === "plan" ? " selected" : "") + '>' + t("По плану ИИ") + '</option><option value="roi"' + (sortBy === "roi" ? " selected" : "") + '>' + t("Выгода за час (ROI)") + '</option><option value="hours"' + (sortBy === "hours" ? " selected" : "") + '>' + t("Сначала короткие") + '</option></select><p class="sm" style="margin-top:10px">' + t("Все ресурсы в роадмапе бесплатные. Ссылки проверяет бэкенд.") + '</p></section></div>' +
        '<div class="path">' + (list.length ? list.map(function (s) {
          var done = p.steps.indexOf(s.step_number) > -1, dm = demand(s.skill_name), res = s.free_resources || [];
          return '<article class="step' + (done ? " done" : "") + '"><button class="ck' + (done ? " y" : "") + '" data-n="' + s.step_number + '" role="checkbox" aria-checked="' + done + '" aria-label="' + t("Отметить: {name}", { name: esc(s.skill_name) }) + '">' + (done ? SS.ic("chk") : "") + "</button>" +
            '<div><div class="sm">' + t("Шаг {n}", { n: s.step_number }) + '</div><h3 class="st">' + esc(s.skill_name) + '</h3><p class="lead" style="margin-top:6px">' + esc(s.why_needed) + "</p>" +
            (dm != null ? '<p class="sm" style="margin-top:8px"><b>' + t("Пульс рынка:") + "</b> " + t("навык нужен в {pct} вакансий выборки.", { pct: SS.pct(dm) }) + "</p>" : "") +
            "<details><summary>" + t("Бесплатные ресурсы ({n})", { n: res.length }) + "</summary>" + (res.length ? res.map(function (r) {
              return '<a class="res" href="' + esc(SS.safeUrl(r.url)) + '" target="_blank" rel="noopener noreferrer"><span class="ico" style="width:34px;height:34px">' + SS.ic("ext") + '</span><span style="flex:1;min-width:0"><b style="font:700 14px Manrope,Inter,system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif">' + esc(r.title) + '</b><br><span class="sm">' + esc(r.platform) + "</span></span><span class=\"chip s\">" + esc(r.language) + "</span></a>";
            }).join("") : '<p class="sm">' + t("Ресурсы для этого шага не найдены.") + '</p>') + "</details></div>" +
            '<div class="r" style="text-align:right;display:flex;flex-direction:column;gap:6px;align-items:flex-end"><span class="chip g">+' + SS.pct(s.roi_boost) + '</span><span class="chip n">' + s.hours_required + " " + t("ч") + '</span></div></article>';
        }).join("") : SS.empty("route", t("Роадмап пуст"), t("ИИ не нашёл пробелов для закрытия. Попробуйте другую профессию."))) + "</div>";
      view.querySelector("#srt").onchange = function (e) { sortBy = e.target.value; render(); };
      view.querySelector("#rs").onclick = function () { SS.store.resetProgress(rep.id); render(); };
    }
    render();
    view.onclick = function (e) {
      var b = e.target.closest(".ck"); if (!b) return;
      var n = +b.dataset.n, p = SS.store.progress(rep.id), i = p.steps.indexOf(n);
      i > -1 ? p.steps.splice(i, 1) : p.steps.push(n);
      SS.store.setProgress(rep.id, p); render();
    };
  };
})();
