/* Клиент бэкенда SkillSync AI:
   GET /health, GET /api/professions, GET /api/market/status, DELETE /api/cache,
   POST /api/analyze (multipart/form-data: files[], document_type, target_role, region_mode, force_refresh). */
(function () {
  var SS = window.SS;
  function ApiError(status, code, message) { this.status = status; this.code = code; this.message = message; }
  ApiError.prototype = Object.create(Error.prototype);

  // Запасные тексты, если сервер не прислал detail
  var MSG = {
    INVALID_FILE_TYPE: "Формат не поддерживается. Загрузите PDF, Word (.docx) или Excel (.xlsx).",
    FILE_TOO_LARGE: "Файл больше 10 МБ. Сожмите его или оставьте только нужные страницы.",
    UNREADABLE_PDF: "Из документа не удалось извлечь текст. Возможно, это скан без текстового слоя.",
    AI_NOT_CONFIGURED: "На сервере не задан OPENAI_API_KEY. Обратитесь к владельцу бэкенда.",
    AI_ENGINE_ERROR: "ИИ-сервис временно недоступен. Попробуйте ещё раз через минуту."
  };
  // Для этих кодов detail сервера точнее общего текста (какой файл, что именно не так)
  var PREFER_DETAIL = { INVALID_FILE_TYPE: 1, FILE_TOO_LARGE: 1, UNREADABLE_PDF: 1, BAD_INPUT: 1, MARKET_DATA_UNAVAILABLE: 1 };

  function detailText(d) {
    if (Array.isArray(d)) return d.map(function (x) { return (x && x.msg) || JSON.stringify(x); }).join("; ");
    return typeof d === "string" ? d : "";
  }

  async function req(path, opts, timeoutMs) {
    var ctrl = new AbortController(), timer = null;
    opts = opts || {};
    if (opts.signal) opts.signal.addEventListener("abort", function () { ctrl.abort(); });
    if (timeoutMs) timer = setTimeout(function () { ctrl.abort("timeout"); }, timeoutMs);
    var res;
    try {
      res = await fetch(SS.store.apiBase() + path, Object.assign({}, opts, { signal: ctrl.signal }));
    } catch (e) {
      if (ctrl.signal.aborted && opts.signal && opts.signal.aborted) throw new ApiError(0, "ABORTED", "Запрос отменён.");
      if (ctrl.signal.aborted) throw new ApiError(0, "TIMEOUT", "Сервер отвечает слишком долго. Попробуйте ещё раз.");
      throw new ApiError(0, "NETWORK", "Не удаётся подключиться к бэкенду (" + SS.store.apiBase() + "). Проверьте, что он запущен, и адрес в разделе «Система».");
    } finally { if (timer) clearTimeout(timer); }
    var body = null;
    try { body = await res.json(); } catch (e) { /* не JSON */ }
    if (!res.ok) {
      var code = (body && body.error_code) || "HTTP_" + res.status, detail = detailText(body && body.detail);
      var msg = (PREFER_DETAIL[code] || res.status === 422) && detail ? detail : MSG[code] || detail || "Ошибка сервера (" + res.status + ").";
      throw new ApiError(res.status, code, msg);
    }
    return body;
  }

  SS.ApiError = ApiError;
  SS.api = {
    health: function () { return req("/health", {}, 6000); },
    professions: function () { return req("/api/professions", {}, 10000); },
    status: function () { return req("/api/market/status", {}, 10000); },
    clearCache: function () { return req("/api/cache", { method: "DELETE" }, 10000); },
    /* o: { files: File[], docType: "syllabus"|"curriculum", role, region, forceRefresh } */
    analyze: function (o, signal) {
      var fd = new FormData();
      (o.files || []).forEach(function (f) { fd.append("files", f, f.name); });
      fd.append("document_type", o.docType === "curriculum" ? "curriculum" : "syllabus");
      fd.append("target_role", o.role || "backend");
      fd.append("region_mode", o.region === "remote" ? "remote" : "local");
      fd.append("force_refresh", o.forceRefresh ? "true" : "false");
      return req("/api/analyze", { method: "POST", body: fd, signal: signal }, 180000);
    }
  };
})();
