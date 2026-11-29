/* Страница «Анализ»: загрузка силлабусов (1–10) или одного РУП (PDF/DOCX/XLSX), выбор профессии
   (/api/professions), режим региона, «без кэша», история отчётов */
(function () {
  var SS = window.SS, esc = SS.esc, t = SS.t;
  var MAX_SYLLABI = 10, MAX_BYTES = 10 * 1024 * 1024, EXT = /\.(pdf|docx|xlsx)$/i;
  var form = { files: [], docType: "syllabus", role: "", other: "", region: "local", picked: false, force: false };
  var catalog = null; // null = загружается, [] = пусто/ошибка

  function flatten(cat) {
    var out = [];
    ((cat && cat.spheres) || []).forEach(function (s) { (s.professions || []).forEach(function (p) { out.push(p); }); });
    return out;
  }
  function roleOptions() {
    var h = "";
    ((catalog && catalog.spheres) || []).forEach(function (s) {
      h += '<optgroup label="' + esc(s.sphere || t("Другое")) + '">';
      (s.professions || []).forEach(function (p) {
        h += '<option value="' + esc(p.slug) + '"' + (form.role === p.slug ? " selected" : "") + ">" + esc(SS.roleName(p)) + "</option>";
      });
      h += "</optgroup>";
    });
    return h + '<option value="__other"' + (form.role === "__other" ? " selected" : "") + ">" + t("Другая профессия…") + "</option>";
  }
  function hint() {
    if (form.role === "__other") return t("Введите название на русском, казахском или английском: опечатки допустимы.");
    var p = flatten(catalog).filter(function (x) { return x.slug === form.role; })[0];
    if (!p) return "";
    if (p.ready && p.ready[form.region]) return t("✓ Данные рынка готовы: анализ запустится сразу.");
    if (p.live_parsing) return t("Данные подтянутся с hh.kz при первом анализе: это займёт до минуты дольше.");
    return t("Данных по этому региону пока нет. Анализ может вернуть ошибку 503.");
  }
  function isRup() { return form.docType === "curriculum"; }
  function alertBox(cls, html) { return '<div class="alert ' + cls + '">' + SS.ic("warn") + "<div>" + html + "</div></div>"; }
  function whatLabel(n) { return isRup() ? t("рабочий учебный план") : n + " " + SS.tp(n, "силлабус|силлабуса|силлабусов"); }

  SS.pages.home = function (view) {
    view.innerHTML =
      SS.head(t("Анализ учебной программы"), t("ИИ сверит силлабусы или рабочий учебный план с реальными вакансиями и соберёт отчёт.")) +
      '<section class="scene"><div class="bg">' + SS.forest("h", ["#1B3F6B", "#9A6F8A", "#F2A56F"]) + '</div>' +
      '<form class="glass" id="f" novalidate><h2 class="h2" style="font-size:24px">' + t("Загрузите документы") + '</h2>' +
      '<div class="fld" style="margin-top:12px"><span class="f" style="color:#DCEBEF">' + t("Что анализируем") + '</span><div class="tg" id="dt" role="group" aria-label="' + t("Тип документа") + '"><button type="button" data-v="syllabus">' + t("Силлабусы (1–{n})", { n: MAX_SYLLABI }) + '</button><button type="button" data-v="curriculum">' + t("Рабочий учебный план") + '</button></div></div>' +
      '<p style="font-size:13px;margin:10px 0 12px;color:#DCEBEF" id="dhint"></p>' +
      '<label class="drop" id="drop" for="file"><span class="ico" style="background:rgba(255,255,255,.2);color:#fff">' + SS.ic("up") + '</span><b id="dname"></b><span class="sm" id="dsub" style="color:#DCEBEF">' + t("PDF, DOCX или XLSX · до 10 МБ каждый") + '</span></label>' +
      '<input class="sr" id="file" type="file" accept=".pdf,.docx,.xlsx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet">' +
      '<div class="flist" id="flist"></div>' +
      '<div class="fld"><label class="f" for="role">' + t("Целевая профессия") + '</label><select class="inp" id="role"></select>' +
      '<input class="inp" id="other" placeholder="' + t("Например: Data Analyst") + '" style="margin-top:8px;display:none" maxlength="80" aria-label="' + t("Название профессии") + '">' +
      '<p class="sm" id="hint" style="color:#DCEBEF;margin-top:6px"></p></div>' +
      '<div class="fld"><span class="f" style="color:#DCEBEF">' + t("Регион поиска вакансий") + '</span><div class="tg" id="reg" role="group" aria-label="' + t("Регион") + '"><button type="button" data-v="local">' + t("Мой рынок (Казахстан)") + '</button><button type="button" data-v="remote">' + t("Удалёнка") + '</button></div></div>' +
      '<label class="chkl"><input type="checkbox" id="force"> ' + t("Анализировать заново (не брать ответ из кэша)") + '</label>' +
      '<div id="err" style="margin-top:16px"></div>' +
      '<button class="btn l" type="submit" style="width:100%;margin-top:20px;padding:16px">' + SS.ic("spark") + t("Запустить анализ") + '</button></form></section>' +
      '<div class="gh"><section class="card"><h2 class="h2" style="margin-bottom:14px">' + t("Что вы получите") + '</h2>' +
      [["scan", "Рентген программы", "Темы: актуальные, устаревшие и слепые зоны"], ["route", "Роадмап с окупаемостью", "Шаги, часы и прирост соответствия рынку"], ["market", "Пульс рынка", "Вакансии, зарплаты и спрос на навыки"], ["leaf", "Советы по элективам", "Для РУП: какие дисциплины по выбору взять"], ["proj", "Пет-проект", "ТЗ проекта на стыке вуза и рынка"], ["cv", "Резюме по формуле XYZ", "Учебные работы на языке HR"]].map(function (x) {
        return '<div class="rw"><span class="ico">' + SS.ic(x[0]) + '</span><div class="t"><b>' + t(x[1]) + '</b><span class="sm">' + t(x[2]) + "</span></div></div>";
      }).join("") + '</section><section class="card" id="hist"></section></div>';

    var $ = function (id) { return view.querySelector("#" + id); };
    function paint() {
      $("role").innerHTML = roleOptions();
      if (!form.role) form.role = (flatten(catalog)[0] || {}).slug || "__other";
      $("role").value = form.role;
      if (form.role === "__other" && !form.other) form.other = "backend";
      $("other").style.display = form.role === "__other" ? "" : "none";
      $("other").value = form.other;
      $("hint").textContent = hint();
      $("force").checked = form.force;
      [["dt", form.docType], ["reg", form.region]].forEach(function (g) {
        Array.prototype.forEach.call($(g[0]).children, function (b) { b.classList.toggle("on", b.dataset.v === g[1]); b.setAttribute("aria-pressed", b.dataset.v === g[1]); });
      });
      $("dhint").textContent = isRup()
        ? t("Один файл РУП на весь срок обучения: ИИ оценит программу целиком и подскажет, какие элективы выбрать.")
        : t("Один или несколько силлабусов курсов (до {n} файлов): анализируются вместе.", { n: MAX_SYLLABI });
      $("file").multiple = !isRup();
      var n = form.files.length;
      $("drop").classList.toggle("has", n > 0);
      $("dname").textContent = n
        ? (isRup() ? t("Заменить файл") : n < MAX_SYLLABI ? t("Добавить ещё ({n} из {max})", { n: n, max: MAX_SYLLABI }) : t("Выбрано максимум файлов"))
        : (isRup() ? t("Перетащите файл РУП или нажмите, чтобы выбрать") : t("Перетащите силлабусы или нажмите, чтобы выбрать"));
      $("flist").innerHTML = form.files.map(function (f, i) {
        return '<div class="fi">' + SS.ic("doc") + "<b title=\"" + esc(f.name) + "\">" + esc(f.name) + '</b><span class="sm" style="color:#DCEBEF">' + SS.fmtSize(f.size) + '</span><button type="button" data-rm="' + i + '" aria-label="' + t("Убрать файл {name}", { name: esc(f.name) }) + '">✕</button></div>';
      }).join("");
    }
    function history() {
      var l = SS.store.reports();
      $("hist").innerHTML = '<h2 class="h2" style="margin-bottom:6px">' + t("История анализов") + '</h2><p class="sm" style="margin-bottom:10px">' + t("Хранится только в этом браузере.") + '</p>' +
        (l.length ? l.map(function (r) {
          return '<div class="rw"><span class="ico">' + SS.ic("doc") + '</span><div class="t"><b>' + (SS.isRup(r) ? '<span class="chip t" style="padding:2px 8px;margin-right:6px">' + t("РУП") + '</span>' : "") + esc(SS.docsLabel(r)) + '</b><span class="sm">' + esc(r.data.target_role) + " · " + SS.regionName(r.data.region_mode) + " · " + SS.pct(r.data.base_match_score) + " → " + SS.pct(r.data.potential_match_score) + " · " + SS.fmtDate(r.createdAt) + '</span></div><button class="btn s2" data-open="' + esc(r.id) + '">' + t("Открыть") + '</button><button class="btn s2 w" data-del="' + esc(r.id) + '" aria-label="' + t("Удалить отчёт") + '">' + SS.ic("trash") + "</button></div>";
        }).join("") : '<p class="lead" style="padding:18px 0">' + t("Пока пусто. Первый отчёт появится после анализа.") + '</p>');
    }
    history();
    paint();
    SS.api.professions().then(function (c) { catalog = c; if (!form.picked) form.role = (flatten(c)[0] || {}).slug || "__other"; paint(); }, function (e) {
      catalog = { spheres: [] }; paint();
      $("err").innerHTML = alertBox("w", t("Каталог профессий недоступен: {msg} Можно ввести профессию вручную.", { msg: esc(e.message) }));
    });

    $("role").onchange = function (e) { form.role = e.target.value; form.picked = true; paint(); };
    $("other").oninput = function (e) { form.other = e.target.value; };
    $("force").onchange = function (e) { form.force = e.target.checked; };
    $("reg").onclick = function (e) { var b = e.target.closest("button"); if (b) { form.region = b.dataset.v; paint(); } };
    $("dt").onclick = function (e) {
      var b = e.target.closest("button"); if (!b || b.dataset.v === form.docType) return;
      form.docType = b.dataset.v; $("err").innerHTML = "";
      if (isRup() && form.files.length > 1) {
        form.files = form.files.slice(0, 1);
        $("err").innerHTML = alertBox("w", t("РУП загружается одним файлом: оставлен «{name}».", { name: esc(form.files[0].name) }));
      }
      paint();
    };
    $("flist").onclick = function (e) {
      var b = e.target.closest("[data-rm]"); if (!b) return;
      form.files.splice(+b.dataset.rm, 1); $("err").innerHTML = ""; paint();
    };
    $("hist").onclick = function (e) {
      var o = e.target.closest("[data-open]"), d = e.target.closest("[data-del]");
      if (o) { SS.store.setCurrent(o.dataset.open); location.hash = "#/report"; }
      if (d && confirm(t("Удалить этот отчёт из браузера?"))) { SS.store.removeReport(d.dataset.del); history(); SS.updateTop(); }
    };

    /* Добавление файлов: проверка формата и размера, без дублей; для РУП — замена единственного файла */
    function addFiles(list) {
      var problems = [], added = 0;
      Array.prototype.forEach.call(list || [], function (f) {
        var p = { name: esc(f.name), max: MAX_SYLLABI };
        if (!EXT.test(f.name)) {
          problems.push(/\.(doc|xls)$/i.test(f.name) ? t("«{name}»: старый формат, пересохраните в .docx/.xlsx.", p) : t("«{name}»: нужен PDF, DOCX или XLSX.", p));
          return;
        }
        if (f.size > MAX_BYTES) { problems.push(t("«{name}»: больше 10 МБ.", p)); return; }
        if (!f.size) { problems.push(t("«{name}»: пустой файл.", p)); return; }
        if (isRup()) { form.files = [f]; added++; return; }
        if (form.files.some(function (x) { return x.name === f.name && x.size === f.size; })) return;
        if (form.files.length >= MAX_SYLLABI) { problems.push(t("«{name}»: не больше {max} силлабусов за раз.", p)); return; }
        form.files.push(f); added++;
      });
      if (isRup() && list && list.length > 1) problems.push(t("РУП загружается одним файлом: взят последний подходящий."));
      $("err").innerHTML = problems.length ? alertBox(added ? "w" : "e", problems.join("<br>")) : "";
      paint();
    }
    $("file").onchange = function (e) { addFiles(e.target.files); e.target.value = ""; };
    var drop = $("drop");
    ["dragenter", "dragover"].forEach(function (n) { drop.addEventListener(n, function (e) { e.preventDefault(); drop.classList.add("over"); }); });
    ["dragleave", "drop"].forEach(function (n) { drop.addEventListener(n, function (e) { e.preventDefault(); drop.classList.remove("over"); }); });
    drop.addEventListener("drop", function (e) { addFiles(e.dataTransfer.files); });

    $("f").onsubmit = function (e) {
      e.preventDefault();
      var err = $("err"), role = form.role === "__other" ? form.other.trim() : form.role;
      if (!form.files.length) { err.innerHTML = alertBox("e", isRup() ? t("Сначала выберите файл РУП.") : t("Добавьте хотя бы один силлабус.")); return; }
      if (isRup() && form.files.length !== 1) { err.innerHTML = alertBox("e", t("РУП загружается одним файлом.")); return; }
      if (!role) { err.innerHTML = alertBox("e", t("Укажите профессию.")); $("other").focus(); return; }
      err.innerHTML = "";
      run(role, err);
    };
  };

  function run(role, err) {
    var ctrl = new AbortController(), t0 = Date.now(), ov = document.createElement("div");
    var files = form.files.slice(), docType = form.docType, what = whatLabel(files.length);
    ov.className = "load"; ov.setAttribute("role", "alertdialog"); ov.setAttribute("aria-live", "polite");
    ov.innerHTML = '<div class="box"><div class="trees"><i></i><i></i><i></i><i></i></div><h2 class="h2">' + t("Анализируем {what}", { what: esc(what) }) + '</h2><p class="lead" id="lm">' + t("Отправляем файлы на сервер…") + '</p><p class="sm"><b id="le">0</b> ' + t("с") + " · " + t("обычно 15–30 секунд; если данных по профессии ещё нет — до 1,5 минуты (парсинг hh.kz). Те же файлы повторно возвращаются из кэша сразу.") + '</p><button class="btn w" id="lc" type="button">' + t("Отменить") + "</button></div>";
    document.body.appendChild(ov);
    var tick = setInterval(function () {
      var s = Math.round((Date.now() - t0) / 1000); ov.querySelector("#le").textContent = s;
      ov.querySelector("#lm").textContent = s < 8 ? t("Читаем документы и проверяем данные рынка…") : s < 40 ? t("ИИ сопоставляет темы с вакансиями…") : t("Почти готово. Новая профессия может занять до полутора минут…");
    }, 1000);
    ov.querySelector("#lc").onclick = function () { ctrl.abort(); };
    function close() { clearInterval(tick); ov.remove(); }

    SS.api.analyze({ files: files, docType: docType, role: role, region: form.region, forceRefresh: form.force }, ctrl.signal).then(function (data) {
      close();
      var names = (data.documents && data.documents.length) ? data.documents : files.map(function (f) { return f.name; });
      SS.store.saveReport({
        id: Date.now().toString(36), createdAt: new Date().toISOString(),
        fileName: names.join(" + "), files: names, docType: docType,
        fileSize: files.reduce(function (s, f) { return s + f.size; }, 0), data: data
      });
      SS.toast(t("Анализ готов"));
      SS.updateTop();
      location.hash = "#/report";
    }, function (e) {
      close();
      if (e.code === "ABORTED") { SS.toast(t("Анализ отменён")); return; }
      var hintText = e.status === 503 ? " " + t("Попробуйте позже или попросите владельца бэкенда загрузить данные рынка (scripts/data_tool.py).") : "";
      err.innerHTML = alertBox("e", "<b>" + t("Не получилось.") + "</b> " + esc(e.message) + hintText);
      SS.toast(t("Ошибка анализа"), "e");
    });
  }
})();
