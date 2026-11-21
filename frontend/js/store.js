/* Локальное хранилище браузера: адрес API, история отчётов и отметки прогресса.
   Бэкенд ничего не хранит о пользователе, поэтому отчёты живут только в этом браузере. */
(function () {
  var SS = window.SS, K = { api: "ss_api", reps: "ss_reports", cur: "ss_current", prog: "ss_progress_" };
  function get(k, d) { try { var v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } }
  function set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch (e) { return false; } }
  function del(k) { try { localStorage.removeItem(k); } catch (e) {} }

  SS.store = {
    apiBase: function () {
      var same = /^https?:$/.test(location.protocol) ? location.origin : "http://localhost:8000";
      return String(get(K.api, null) || (window.SS_CONFIG && window.SS_CONFIG.API_BASE) || same).replace(/\/+$/, "");
    },
    setApiBase: function (v) { v ? set(K.api, v.trim()) : del(K.api); },
    reports: function () { return get(K.reps, []); },
    saveReport: function (rep) {
      var list = SS.store.reports().filter(function (r) { return r.id !== rep.id; });
      list.unshift(rep);
      list = list.slice(0, 8);
      while (!set(K.reps, list) && list.length > 1) list.pop(); // квота localStorage
      set(K.cur, rep.id);
    },
    removeReport: function (id) {
      set(K.reps, SS.store.reports().filter(function (r) { return r.id !== id; }));
      del(K.prog + id);
      if (get(K.cur, null) === id) { var l = SS.store.reports(); l.length ? set(K.cur, l[0].id) : del(K.cur); }
    },
    setCurrent: function (id) { set(K.cur, id); },
    current: function () {
      var id = get(K.cur, null), l = SS.store.reports();
      return l.filter(function (r) { return r.id === id; })[0] || l[0] || null;
    },
    progress: function (id) {
      var p = get(K.prog + id, null) || {};
      return { steps: p.steps || [], spec: p.spec || [] };
    },
    setProgress: function (id, p) { set(K.prog + id, p); },
    resetProgress: function (id) { del(K.prog + id); }
  };
})();
