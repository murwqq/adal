/* Экран тестирования: таймер, навигация без перезагрузки, сохранение ответов
   и фиксация нарушений. Браузер не может полностью запретить списывание,
   поэтому задача скрипта — сделать уход с теста заметным для преподавателя,
   а решения (время, баллы, лимит нарушений) принимает сервер. */
(function () {
  "use strict";
  var E = window.EXAM;
  var $ = function (id) { return document.getElementById(id); };
  var body = document.body;
  var started = false, finishing = false, lastReport = 0, current = 1;
  var deadline = Date.now() + JSON.parse($("seconds-left").textContent) * 1000;
  var DEBOUNCE_MS = 2500, PING_MS = 15000;

  function post(url, data) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-CSRFToken": E.csrf, "Accept": "application/json"},
      body: JSON.stringify(data || {})
    }).then(function (r) { return r.json().then(function (j) { j._status = r.status; return j; }); });
  }

  function goResult() {
    finishing = true;
    window.location.href = E.urls.result;
  }

  // ---------- Таймер ----------
  function fmt(s) {
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    var mm = (h ? (m < 10 ? "0" : "") : "") + m;
    return (h ? h + ":" : "") + mm + ":" + (r < 10 ? "0" : "") + r;
  }
  // На 5 и 1 минуте время объявляется вслух: цвет таймера видят не все.
  var announced = {};
  function tick() {
    var left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
    $("timer-value").textContent = fmt(left);
    var t = $("timer");
    t.classList.toggle("low", left <= 300 && left > 60);
    t.classList.toggle("critical", left <= 60);
    [[300, E.t.fiveMin], [60, E.t.oneMin]].forEach(function (p) {
      if (left <= p[0] && left > p[0] - 30 && !announced[p[0]]) { announced[p[0]] = true; $("timer-status").textContent = p[1]; }
    });
    if (left === 0 && !finishing) finish();
  }
  setInterval(tick, 250); tick();

  // ---------- Полноэкранный режим ----------
  function enterFullscreen() {
    var el = document.documentElement;
    var req = el.requestFullscreen || el.webkitRequestFullscreen;
    if (!req) return Promise.resolve();
    // Некоторые встроенные браузеры не отвечают на запрос — не ждём дольше секунды.
    var timeout = new Promise(function (resolve) { setTimeout(resolve, 1000); });
    var request;
    try { request = Promise.resolve(req.call(el)).catch(function () {}); }
    catch (err) { request = Promise.resolve(); }
    return Promise.race([request, timeout]);
  }
  function isFullscreen() { return !!(document.fullscreenElement || document.webkitFullscreenElement); }
  function unlock() { body.classList.remove("locked"); closeGuard("guard-start"); closeGuard("guard-back"); }

  // ---------- Окна поверх теста ----------
  // Пока окно открыто, всё под ним недоступно (inert), фокус внутри окна;
  // после закрытия фокус возвращается туда, где был.
  var BEHIND = [".skip-link", ".exam-bar", ".palette-box", "#sheet"], opener = null;
  function behind(off) {
    BEHIND.forEach(function (s) { var el = document.querySelector(s); if (el) el.inert = off; });
  }
  function shownGuard() { return document.querySelector(".guard.show"); }
  // В окне с необратимым действием фокус встаёт на безопасную кнопку (data-autofocus).
  function focusGuard(g) { var f = g.querySelector("[data-autofocus]") || g.querySelector("button, a[href]"); if (f) f.focus(); }
  function openGuard(id) {
    var g = $(id);
    if (!shownGuard()) opener = document.activeElement;
    g.classList.add("show");
    behind(true);
    focusGuard(g);
  }
  function closeGuard(id) {
    var g = $(id);
    if (!g.classList.contains("show")) return;
    g.classList.remove("show");
    var other = shownGuard();
    if (other) { focusGuard(other); return; }
    behind(false);
    var back = opener && opener !== document.body && document.contains(opener) ? opener
      : $("question").querySelector("input, select, button");
    if (back) back.focus({preventScroll: true});
    opener = null;
  }
  if (shownGuard()) { behind(true); focusGuard(shownGuard()); }

  $("btn-enter").addEventListener("click", function () {
    if (E.requireGuard && !guard.version) { showGuardNeed(); return; }
    enterFullscreen().then(function () { started = true; unlock(); });
  });

  // ---------- Расширение Адал Guard ----------
  // Расширение блокирует ИИ-сервисы и новые вкладки и сообщает о попытках сюда.
  var guard = {version: document.documentElement.getAttribute("data-adal-guard"), last: Date.now(), lost: false};
  function toGuard(msg) { msg.source = "adal-page"; window.postMessage(msg, window.location.origin); }
  function showGuardNeed() { body.classList.add("locked"); openGuard("guard-need"); }
  window.addEventListener("message", function (e) {
    if (e.source !== window || !e.data || e.data.source !== "adal-guard") return;
    var d = e.data;
    if (d.type === "hello" || d.type === "pong") {
      guard.version = d.version; guard.last = Date.now();
      if ($("guard-need").classList.contains("show")) { closeGuard("guard-need"); toGuard({type: "exam-start", attempt: E.attempt, seconds: Math.round((deadline - Date.now()) / 1000)}); }
    } else if (d.type === "violation") {
      report(d.kind, d.kind === "ai_site", d.detail);
    }
  });
  function guardStart() { toGuard({type: "exam-start", attempt: E.attempt, seconds: Math.round((deadline - Date.now()) / 1000)}); }
  guardStart();
  setTimeout(function () {
    if (guard.version) return;
    if (E.requireGuard) { showGuardNeed(); report("guard_missing", false); }
  }, 2000);
  setInterval(function () {
    if (finishing || !guard.version) return;
    toGuard({type: "ping"});
    if (!guard.lost && Date.now() - guard.last > 25000) {
      guard.lost = true;
      report("guard_lost", true);
      if (E.requireGuard) showGuardNeed();
    }
  }, 5000);
  $("btn-return").addEventListener("click", function () {
    enterFullscreen().then(unlock);
  });

  // ---------- Нарушения ----------
  function updateStrikes(n) {
    var s = $("strikes"), dots = s.querySelectorAll("i");
    for (var i = 0; i < dots.length; i++) dots[i].classList.toggle("on", i < n);
    s.setAttribute("aria-label", E.t.strikes.replace("NN", n));
    s.title = s.getAttribute("aria-label");
  }
  function report(kind, showGuard, detail) {
    if (finishing) return;
    // События расширения приходят и до нажатия «Начать»: браузер уже заблокирован.
    if (!started && kind.indexOf("guard") < 0 && kind !== "ai_extension" && kind !== "new_tab" && kind !== "ai_site") return;
    if (showGuard) {
      body.classList.add("locked");
      openGuard("guard-back");
    }
    var now = Date.now();
    var noted = kind === "new_tab" || kind === "ai_extension" || kind === "guard_missing";
    if (!noted) {
      if (now - lastReport < DEBOUNCE_MS) return;
      lastReport = now;
    }
    post(E.urls.event, {kind: kind, detail: detail || ""}).then(function (r) {
      if (r.terminated) { goResult(); return; }
      if (r.paused) { finishing = true; window.location.reload(); return; }
      if (typeof r.violations === "number") {
        updateStrikes(r.violations);
        var left = r.limit - r.violations;
        $("gb-text").textContent = E.t.recorded + " " +
          (left > 0 ? E.t.leftBeforeStop + " " + left + "." : "");
      }
    }).catch(function () {});
  }

  // Когда студент возвращается на страницу, преподаватель видит, сколько его не было.
  var leftAt = 0;
  function left() { if (started && !finishing && !leftAt) leftAt = Date.now(); }
  function back() {
    if (!leftAt) return;
    var away = Math.round((Date.now() - leftAt) / 1000);
    leftAt = 0;
    if (away >= 1) post(E.urls.event, {kind: "returned", detail: String(away)}).catch(function () {});
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { left(); report("tab_hidden", true); } else back();
  });
  window.addEventListener("blur", function () { left(); report("window_blur", true); });
  window.addEventListener("focus", back);
  document.addEventListener("fullscreenchange", function () {
    if (!isFullscreen()) report("fullscreen_exit", true);
  });
  document.addEventListener("webkitfullscreenchange", function () {
    if (!isFullscreen()) report("fullscreen_exit", true);
  });
  // Правая кнопка ведёт к «Спросить Gemini» и переводчикам в Chrome, поэтому
  // меню просто не открывается. Нарушением это не считается: студент мог
  // нажать случайно. То же с копированием, вставкой и инструментами разработчика.
  // Нарушения дают только уход со страницы и выход из полноэкранного режима.
  function block(e) { e.preventDefault(); }
  ["contextmenu", "copy", "cut", "paste", "selectstart", "dragstart"].forEach(function (t) {
    document.addEventListener(t, block);
  });
  document.addEventListener("keydown", function (e) {
    var k = (e.key || "").toLowerCase(), mod = e.ctrlKey || e.metaKey;
    if (e.key === "F12" || e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) { e.preventDefault(); return; }
    if (mod && e.shiftKey && ["i", "j", "c"].indexOf(k) >= 0) { e.preventDefault(); return; }
    if (mod && ["a", "c", "f", "p", "s", "u", "v", "x"].indexOf(k) >= 0) { e.preventDefault(); }
  });
  document.addEventListener("keyup", function (e) {
    if (e.key === "PrintScreen" && navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText("").catch(function () {});
    }
  });
  window.addEventListener("beforeunload", function (e) {
    if (!finishing) { e.preventDefault(); e.returnValue = ""; }
  });

  // ---------- Вопросы и ответы ----------
  function markPalette() {
    var buttons = $("palette").querySelectorAll("button");
    for (var i = 0; i < buttons.length; i++) {
      var on = +buttons[i].dataset.go === current;
      buttons[i].classList.toggle("current", on);
      if (on) buttons[i].setAttribute("aria-current", "step"); else buttons[i].removeAttribute("aria-current");
    }
  }
  function answeredCount() { return $("palette").querySelectorAll("button.done").length; }

  function loadQuestion(n) {
    if (n < 1 || n > E.total || n === current) return;
    fetch(E.urls.question.replace("/q/0/", "/q/" + n + "/"), {credentials: "same-origin"})
      .then(function (r) {
        if (r.status === 409) { goResult(); throw new Error("closed"); }
        return r.text();
      })
      .then(function (html) {
        $("question").innerHTML = html;
        current = n;
        markPalette();
        if (window.renderMath) window.renderMath($("question"));
        var first = $("question").querySelector("input[name=answer]");
        if (first) first.focus({preventScroll: true});
        window.scrollTo({top: 0});
      }).catch(function () {});
  }

  document.addEventListener("click", function (e) {
    var go = e.target.closest("[data-go]");
    if (go && !go.disabled) { loadQuestion(+go.dataset.go); return; }
    if (e.target.closest("[data-finish]")) askFinish();
  });

  // Ответ отправляется как место варианта на экране студента (idx), а не номер из базы.
  function payloadFor(target) {
    var q = $("question");
    if (target.name === "answer-text") return {text: target.value};
    if (target.hasAttribute && target.hasAttribute("data-match")) {
      return {idx: [].map.call(q.querySelectorAll("select[data-match]"), function (s) { return s.value === "" ? null : +s.value; })};
    }
    if (target.closest && target.closest("[data-order]")) {
      return {idx: [].map.call(q.querySelectorAll("[data-order] li"), function (li) { return +li.dataset.n; })};
    }
    if (target.type === "checkbox") {
      // Несколько верных ответов: отправляем все отмеченные варианты.
      return {idx: [].map.call(q.querySelectorAll("input[name=answer]:checked"), function (el) { return +el.value; })};
    }
    return {idx: +target.value};
  }
  function isEmpty(payload) {
    if ("text" in payload) return !payload.text.trim();
    if (Array.isArray(payload.idx)) return !payload.idx.some(function (v) { return v !== null; });
    return payload.idx === null;
  }
  function answerChanged(target) {
    var state = $("saved-state");
    state.textContent = E.t.saving;
    var pos = current;
    var payload = payloadFor(target);
    markDone(pos, isEmpty(payload));
    sendAnswer(pos, payload).then(function (r) {
      if (!r.ok) {
        if (r.status && r.status !== "active") { goResult(); return; }
        state.textContent = r.error || E.t.notSaved;
        return;
      }
      state.textContent = E.t.saved;
    }).catch(function () { state.textContent = E.t.offline; });
  }
  document.addEventListener("change", function (e) {
    var t = e.target;
    if (t.name === "answer" || t.name === "answer-text" || (t.hasAttribute && t.hasAttribute("data-match"))) answerChanged(t);
  });
  // Порядок: кнопки ↑ и ↓ переставляют элемент, ответ сохраняется сразу.
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-move]");
    if (!b) return;
    var li = b.closest("li"), list = li.parentNode;
    if (+b.dataset.move < 0 && li.previousElementSibling) list.insertBefore(li, li.previousElementSibling);
    else if (+b.dataset.move > 0 && li.nextElementSibling) list.insertBefore(li.nextElementSibling, li);
    b.focus();
    answerChanged(li);
  });
  // Числовой и текстовый ответ: сохраняем и пока студент печатает, с паузой.
  var typingTimer = null;
  document.addEventListener("input", function (e) {
    if (e.target.name !== "answer-text") return;
    clearTimeout(typingTimer);
    var t = e.target;
    typingTimer = setTimeout(function () { answerChanged(t); }, 800);
  });

  function markDone(pos, empty) {
    var btn = $("palette").querySelector('[data-go="' + pos + '"]');
    if (btn) {
      btn.classList.toggle("done", !empty);
      btn.setAttribute("aria-label", E.t.question + " " + pos + (empty ? "" : ", " + E.t.answered));
    }
    $("answered-count").textContent = answeredCount();
  }

  // ---------- Ответы при обрыве связи ----------
  // Если сеть пропала, ответ сохраняется в браузере и досылается, когда связь вернётся.
  // Что засчитать, по-прежнему решает сервер: он проверит время и сам ответ.
  var PENDING = "adal-pending-" + E.attempt;
  function pending() { try { return JSON.parse(localStorage.getItem(PENDING) || "{}"); } catch (e) { return {}; } }
  function setPending(p) { try { localStorage.setItem(PENDING, JSON.stringify(p)); } catch (e) {} }
  function sendAnswer(pos, payload) {
    var p = pending(); p[pos] = payload; setPending(p);
    var body = {position: pos};
    for (var k in payload) body[k] = payload[k];
    return post(E.urls.answer, body).then(function (r) {
      var q = pending();
      if (JSON.stringify(q[pos]) === JSON.stringify(payload)) { delete q[pos]; setPending(q); }
      return r;
    });
  }
  function flushPending() {
    var p = pending(), keys = Object.keys(p);
    if (!keys.length) return Promise.resolve();
    $("saved-state").textContent = E.t.saving;
    return keys.reduce(function (chain, pos) {
      return chain.then(function () { return sendAnswer(+pos, p[pos]); });
    }, Promise.resolve()).then(function () { $("saved-state").textContent = E.t.saved; })
      .catch(function () { $("saved-state").textContent = E.t.offline; });
  }
  window.addEventListener("online", flushPending);
  flushPending();

  // ---------- Завершение ----------
  function askFinish() {
    var left = E.total - answeredCount();
    $("gf-text").textContent = left
      ? E.t.unanswered + " " + left + ". " + E.t.noChanges
      : E.t.allAnswered + " " + E.t.noChanges;
    openGuard("guard-finish");
  }
  $("btn-finish-no").addEventListener("click", function () { closeGuard("guard-finish"); });
  $("btn-finish-yes").addEventListener("click", finish);

  function finish() {
    finishing = true;
    toGuard({type: "exam-end"});
    flushPending().then(function () { return post(E.urls.finish, {}); }).then(function (r) {
      try { localStorage.removeItem(PENDING); } catch (e) {}
      if (document.exitFullscreen && isFullscreen()) document.exitFullscreen().catch(function () {});
      window.location.href = r.redirect || E.urls.result;
    }).catch(goResult);
  }

  // ---------- Связь с сервером ----------
  // Первый пинг уходит со случайной задержкой: сотни студентов, открывших тест одновременно,
  // не стучатся на сервер в одну и ту же секунду. 15 секунд хватает: «нет связи»
  // преподаватель видит после 45 секунд тишины, то есть после трёх пропущенных пингов.
  function ping() {
    if (finishing) return;
    if (Object.keys(pending()).length) flushPending();
    post(E.urls.ping, {guard: guard.version || ""}).then(function (r) {
      if (r.status === "other_session" || r.status === "paused") { finishing = true; window.location.reload(); return; }
      if (r.status !== "active") { goResult(); return; }
      deadline = Date.now() + r.seconds_left * 1000;
      updateStrikes(r.violations);
    }).catch(function () {});
  }
  setTimeout(function () { ping(); setInterval(ping, PING_MS); }, Math.floor(Math.random() * PING_MS));
})();
