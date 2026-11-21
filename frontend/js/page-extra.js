/* Пет-проект (bridge_project), резюме XYZ (resume_bullets) и статус системы (/health, /api/market/status) */
(function () {
  var SS = window.SS, esc = SS.esc;

  /* ---------- Пет-проект ---------- */
  SS.pages.project = function (view, rep) {
    if (!rep) { view.innerHTML = SS.needReport(); return; }
    var bp = rep.data.bridge_project;
    if (!bp) {
      view.innerHTML = SS.head("Пет-проект под вакансию", "", "") + SS.empty("proj", "Пет-проект не сгенерирован", "ИИ не смог составить валидное ТЗ в этот раз. Остальные разделы отчёта готовы. Запустите анализ повторно.", '<a class="btn" href="#/">Повторить анализ</a>');
      return;
    }
    var spec = bp.technical_specification || [];
    function md() {
      return "# " + bp.project_title + "\n\n" + bp.concept_summary + "\n\n**Оценка:** ~" + bp.estimated_hours + " ч\n\n## Стек\n" + bp.tech_stack.map(function (t) { return "- " + t; }).join("\n") +
        "\n\n## Навыки из вуза\n" + bp.bridged_academic_skills.map(function (t) { return "- " + t; }).join("\n") + "\n\n## Новые навыки рынка\n" + bp.new_market_skills.map(function (t) { return "- " + t; }).join("\n") +
        "\n\n## Техническое задание\n" + spec.map(function (t, i) { return (i + 1) + ". " + t; }).join("\n") + "\n";
    }
    function chips(a, c) { return (a || []).map(function (t) { return '<span class="chip ' + c + '">' + esc(t) + "</span>"; }).join(" ") || '<span class="sm">—</span>'; }
    function render() {
      var p = SS.store.progress(rep.id), done = spec.filter(function (_, i) { return p.spec.indexOf(i) > -1; }).length;
      view.innerHTML =
        SS.head("Пет-проект под вакансию", "Соединяет то, что вы знаете из вуза, с навыками рынка.", '<div style="display:flex;gap:10px;flex-wrap:wrap"><button class="btn w s2" id="cp">' + SS.ic("copy") + 'Копировать ТЗ</button><button class="btn s2" id="dl">' + SS.ic("dl") + "Скачать .md</button></div>") +
        '<section class="hero" style="min-height:0;background:linear-gradient(135deg,#1B693C,#115566)"><div class="tx" style="max-width:100%"><span class="chip">Bridge Project · ~' + bp.estimated_hours + ' ч</span><h2 style="font:800 28px/1.2 Manrope,Inter,system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:14px 0 10px">' + esc(bp.project_title) + '</h2><p style="line-height:1.65;max-width:760px;opacity:.95">' + esc(bp.concept_summary) + "</p></div></section>" +
        '<div class="gh"><section class="card"><h3 class="h3" style="margin-bottom:10px">Основа из вуза</h3><div style="display:flex;gap:8px;flex-wrap:wrap">' + chips(bp.bridged_academic_skills, "g") + '</div><h3 class="h3" style="margin:18px 0 10px">Новое с рынка</h3><div style="display:flex;gap:8px;flex-wrap:wrap">' + chips(bp.new_market_skills, "a") + '</div><h3 class="h3" style="margin:18px 0 10px">Стек</h3><div style="display:flex;gap:8px;flex-wrap:wrap">' + chips(bp.tech_stack, "s") + "</div></section>" +
        '<section class="card"><div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px"><h3 class="h3">Техническое задание</h3><span class="chip g">' + done + " из " + spec.length + '</span></div><div class="bar" style="margin-bottom:8px"><i style="width:' + (spec.length ? done / spec.length * 100 : 0) + '%"></i></div>' +
        spec.map(function (t, i) {
          var y = p.spec.indexOf(i) > -1;
          return '<div class="rw" style="align-items:flex-start"><button class="ck' + (y ? " y" : "") + '" data-i="' + i + '" role="checkbox" aria-checked="' + y + '" aria-label="Отметить пункт ' + (i + 1) + '">' + (y ? SS.ic("chk") : "") + '</button><div class="t" style="' + (y ? "text-decoration:line-through;color:var(--mu)" : "") + '">' + esc(t) + "</div></div>";
        }).join("") + "</section></div>";
      view.querySelector("#cp").onclick = function () { SS.copy(md(), "ТЗ скопировано"); };
      view.querySelector("#dl").onclick = function () { SS.download("project-spec.md", md(), "text/markdown;charset=utf-8"); };
    }
    render();
    view.onclick = function (e) {
      var b = e.target.closest(".ck"); if (!b) return;
      var i = +b.dataset.i, p = SS.store.progress(rep.id), k = p.spec.indexOf(i);
      k > -1 ? p.spec.splice(k, 1) : p.spec.push(i); SS.store.setProgress(rep.id, p); render();
    };
  };

  /* ---------- Резюме ---------- */
  SS.pages.resume = function (view, rep) {
    if (!rep) { view.innerHTML = SS.needReport(); return; }
    var rb = rep.data.resume_bullets || [];
    var kws = Array.from(new Set(rb.reduce(function (a, b) { return a.concat(b.highlighted_keywords || []); }, [])));
    view.innerHTML = SS.head("Переводчик в язык HR", "Учебные работы из силлабуса, переписанные по формуле XYZ для hh.kz.", rb.length ? '<button class="btn s2" id="all">' + SS.ic("copy") + "Копировать всё</button>" : "") +
      (rb.length ? rb.map(function (b, i) {
        return '<article class="cmp"><div class="was"><span class="sm"><b>Было · из силлабуса</b></span><p style="margin-top:8px;line-height:1.55;color:var(--mu)">' + esc(b.academic_activity) + '</p></div><div class="now"><span class="sm" style="color:var(--ink)"><b>Стало · для резюме</b></span><p style="margin-top:8px;line-height:1.6;font-weight:600">' + SS.highlight(b.xyz_bullet, b.highlighted_keywords) + '</p><div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:14px;flex-wrap:wrap"><div style="display:flex;gap:6px;flex-wrap:wrap">' + (b.highlighted_keywords || []).map(function (k) { return '<span class="chip t">' + esc(k) + "</span>"; }).join("") + '</div><button class="btn w s2" data-c="' + i + '">' + SS.ic("copy") + "Копировать</button></div></div></article>";
      }).join("") + (kws.length ? '<div class="alert i">' + SS.ic("spark") + "<div><b>ATS-ключи для резюме:</b> " + kws.map(esc).join(", ") + ".</div></div>" : "") : SS.empty("cv", "Строк для резюме нет", "ИИ не нашёл в силлабусе учебных работ для перевода. Попробуйте силлабус с лабораторными или курсовыми."));
    view.onclick = function (e) {
      var c = e.target.closest("[data-c]"), a = e.target.closest("#all");
      if (c) SS.copy(rb[+c.dataset.c].xyz_bullet, "Строка скопирована");
      if (a) SS.copy(rb.map(function (b) { return "• " + b.xyz_bullet; }).join("\n"), "Все строки скопированы");
    };
  };

  /* ---------- Система ---------- */
  SS.pages.system = function (view) {
    view.innerHTML = SS.head("Система", "Подключение к бэкенду и состояние данных рынка.", '<button class="btn w s2" id="cc">' + SS.ic("trash") + "Очистить кэш анализа</button>") +
      '<section class="card"><h2 class="h2" style="margin-bottom:12px">Адрес бэкенда</h2><div class="tools"><input class="inp" id="api" value="' + esc(SS.store.apiBase()) + '" aria-label="Адрес API" placeholder="http://localhost:8000"><button class="btn" id="sv">Сохранить и проверить</button></div><p class="sm" style="margin-top:8px">Сохраняется в этом браузере. Пустое поле — адрес из config.js или сервер, отдавший страницу.</p></section><div id="st"><div class="skel" style="height:120px"></div></div>';
    function load() {
      var box = view.querySelector("#st"); box.innerHTML = '<div class="skel" style="height:120px"></div>';
      Promise.all([SS.api.health(), SS.api.status()]).then(function (r) {
        var h = r[0], s = r[1], ds = s.datasets || [], snaps = (s.hh && s.hh.snapshots) || [];
        SS.setStatus(true);
        box.innerHTML = '<div class="g4"><div class="card stat"><span class="ico">' + SS.ic("chk") + '</span><div><span class="sm">Сервис</span><b>' + esc(h.status) + '</b></div></div>' +
          '<div class="card stat"><span class="ico">' + SS.ic("market") + '</span><div><span class="sm">База данных</span><b>' + (s.database_ok ? "ОК" : "Ошибка") + '</b></div></div>' +
          '<div class="card stat"><span class="ico">' + SS.ic("spark") + '</span><div><span class="sm">ИИ-модель</span><b style="font-size:17px">' + (s.llm && s.llm.api_key_set ? esc(s.llm.model) : "ключ не задан") + '</b></div></div>' +
          '<div class="card stat"><span class="ico">' + SS.ic("leaf") + '</span><div><span class="sm">Профессий · ресурсов</span><b>' + s.professions + " · " + s.free_resources + "</b></div></div></div>" +
          (s.database_ok ? "" : '<div class="alert e">' + SS.ic("warn") + "<div>" + esc(s.error) + "</div></div>") +
          (s.llm && !s.llm.api_key_set ? '<div class="alert w">' + SS.ic("warn") + "<div>На сервере не задан OPENAI_API_KEY: анализ вернёт ошибку.</div></div>" : "") +
          '<section><h2 class="h2" style="margin:6px 0 12px">Данные рынка (нужно навыков: ' + s.min_skills_required + ')</h2>' +
          (ds.length ? '<div class="tbl"><table><thead><tr><th>Профессия</th><th>Регион</th><th>Вакансий</th><th>Навыков</th><th>Готовность</th></tr></thead><tbody>' + ds.map(function (r) { return "<tr><td>" + esc(r.role) + "</td><td>" + SS.regionName(r.region_mode) + "</td><td>" + SS.fmtNum(r.vacancies) + "</td><td>" + r.skills + '</td><td><span class="chip ' + (r.ready ? "g" : "o") + '">' + (r.ready ? "Готово" : "Мало данных") + "</span></td></tr>"; }).join("") + "</tbody></table></div>" : SS.empty("market", "Данных рынка нет", "Дата-инженер должен загрузить вакансии (scripts.data_tool import) или включить HH_ENABLED.")) + "</section>" +
          '<section><h2 class="h2" style="margin:6px 0 12px">hh.kz: ' + (s.hh && s.hh.enabled ? "включён" : "выключен") + (s.hh ? " · TTL " + s.hh.ttl_hours + " ч" : "") + "</h2>" +
          (snaps.length ? '<div class="tbl"><table><thead><tr><th>Профессия</th><th>Регион</th><th>Статус</th><th>Вакансий</th><th>Обновлено</th><th>Ошибка</th></tr></thead><tbody>' + snaps.map(function (r) { return "<tr><td>" + esc(r.role) + "</td><td>" + SS.regionName(r.region_mode) + '</td><td><span class="chip ' + (r.status === "ok" ? "g" : "a") + '">' + esc(r.status) + "</span></td><td>" + (r.vacancies_count == null ? "—" : r.vacancies_count) + "</td><td>" + SS.fmtDate(r.fetched_at) + "</td><td>" + esc(r.error || "—") + "</td></tr>"; }).join("") + "</tbody></table></div>" : '<p class="lead">Снимков hh пока нет.</p>') + "</section>";
      }, function (e) {
        SS.setStatus(false);
        box.innerHTML = '<div class="alert e">' + SS.ic("warn") + "<div><b>Бэкенд недоступен.</b> " + esc(e.message) + "</div></div>";
      });
    }
    view.querySelector("#cc").onclick = function () {
      if (!confirm("Удалить сохранённые на сервере ответы анализа? Следующий анализ тех же файлов пройдёт заново. Данные рынка не затрагиваются.")) return;
      SS.api.clearCache().then(function (r) { SS.toast("Кэш очищен: удалено записей " + (r.removed || 0)); }, function (e) { SS.toast(e.message, "e"); });
    };
    view.querySelector("#sv").onclick = function () {
      var v = view.querySelector("#api").value.trim();
      if (v && !/^https?:\/\//i.test(v)) { SS.toast("Адрес должен начинаться с http:// или https://", "e"); return; }
      SS.store.setApiBase(v); SS.toast("Адрес сохранён"); load();
    };
    load();
  };
})();
