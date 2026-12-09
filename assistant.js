/* Portfolio assistant.
 * One conversation, two mounts: a big inline panel in the Contact section and
 * a floating pill for the rest of the page. Both talk to /api/chat and share
 * the same history, so scrolling between them never loses the thread.
 */
(function () {
  "use strict";

  var ENDPOINT = "/api/chat";
  var HANDOFF_ENDPOINT = "/api/handoff";
  var STORAGE_KEY = "mohamed-assistant-history";
  var SESSION_KEY = "mohamed-assistant-session";
  var SHOWN_KEY = "mohamed-assistant-answer-shown";
  var MAX_TURNS = 8;
  var POLL_MS = 15000;
  var POLL_MAX_MS = 40 * 60 * 1000;

  /* The session id has to outlive the tab: Mohamed's answer is stored on the
   * server against this id, and a visitor who closes the page and comes back
   * on the same browser should still find it. localStorage does that;
   * sessionStorage is only the fallback when storage is blocked. */
  var store = (function () {
    try {
      var probe = "mohamed-assistant-probe";
      localStorage.setItem(probe, "1");
      localStorage.removeItem(probe);
      return localStorage;
    } catch (err) {
      return sessionStorage;
    }
  })();

  var history = [];
  try {
    history = JSON.parse(store.getItem(STORAGE_KEY) || "[]") || [];
  } catch (err) {
    history = [];
  }

  var sessionId = (function () {
    var existing = store.getItem(SESSION_KEY);
    if (existing) return existing;
    var fresh = "s-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
    try {
      store.setItem(SESSION_KEY, fresh);
    } catch (err) {
      /* storage may be disabled; the conversation still works in memory */
    }
    return fresh;
  })();

  var css = [
    ".pa-root{position:fixed;right:20px;bottom:20px;z-index:60;font-family:'IBM Plex Sans',system-ui,sans-serif}",
    ".pa-root.pa-hidden{display:none}",
    ".pa-toggle{display:flex;align-items:center;gap:8px;background:#040705;color:#e8f5ee;border:1px solid #1d3a2b;border-radius:999px;padding:12px 18px;font-size:14px;cursor:pointer;box-shadow:0 8px 30px rgba(0,0,0,.45)}",
    ".pa-toggle:hover{border-color:#35f48a}",
    ".pa-dot{width:8px;height:8px;border-radius:50%;background:#35f48a;box-shadow:0 0 10px #35f48a}",
    ".pa-panel{background:#070d09;border:1px solid #1d3a2b;border-radius:16px;display:flex;flex-direction:column;overflow:hidden}",
    ".pa-float{position:fixed;right:20px;bottom:20px;width:min(380px,calc(100vw - 32px));height:min(520px,calc(100vh - 40px));display:none;box-shadow:0 20px 60px rgba(0,0,0,.6);z-index:61}",
    ".pa-float.open{display:flex}",
    ".pa-inline{width:100%;height:560px}",
    ".pa-head{display:flex;align-items:center;justify-content:space-between;padding:16px 18px;border-bottom:1px solid #14251b;gap:12px}",
    ".pa-title{font-size:14.5px;font-weight:600;color:#e8f5ee;margin:0}",
    ".pa-sub{font-size:11px;color:#7f9a8c;margin:2px 0 0}",
    ".pa-close{background:none;border:0;color:#7f9a8c;font-size:18px;cursor:pointer;line-height:1;padding:4px}",
    ".pa-close:hover{color:#e8f5ee}",
    ".pa-log{flex:1;overflow-y:auto;padding:18px;display:flex;flex-direction:column;gap:10px}",
    ".pa-inline .pa-log{min-height:0}",
    ".pa-msg{max-width:85%;padding:10px 13px;border-radius:12px;font-size:13.5px;line-height:1.55;white-space:pre-wrap;word-wrap:break-word}",
    ".pa-inline .pa-msg{max-width:78%;font-size:14px}",
    ".pa-msg.user{align-self:flex-end;background:#123524;color:#dff7e9;border:1px solid #1d5c3c}",
    ".pa-msg.bot{align-self:flex-start;background:#0c1712;color:#cfe6d9;border:1px solid #173024}",
    ".pa-msg.err{align-self:flex-start;background:#2a1414;color:#f3c9c9;border:1px solid #4a2020}",
    ".pa-form{display:flex;gap:8px;padding:14px;border-top:1px solid #14251b}",
    ".pa-input{flex:1;background:#0b1510;border:1px solid #1d3a2b;border-radius:10px;color:#e8f5ee;padding:12px 13px;font-size:14px;font-family:inherit;min-width:0}",
    ".pa-input:focus{outline:none;border-color:#35f48a}",
    ".pa-send{background:#35f48a;color:#04120b;border:0;border-radius:10px;padding:0 18px;font-weight:600;font-size:13.5px;cursor:pointer;font-family:inherit}",
    ".pa-send:disabled{opacity:.5;cursor:default}",
    ".pa-note{padding:0 16px 14px;font-size:11px;color:#5f7a6c}",
    ".assistant-email{margin:14px 0 0;font-size:12.5px;color:#5f7a6c}",
    "@media (max-width:640px){.pa-root{left:12px;right:12px;bottom:12px}.pa-toggle{width:100%;justify-content:center}.pa-float{left:12px;right:12px;bottom:12px;width:auto;height:min(72vh,520px)}.pa-inline{height:min(72vh,520px)}.pa-inline .pa-log{min-height:0}.pa-inline .pa-msg{max-width:88%}}",
    "@media (prefers-reduced-motion:no-preference){.pa-float{animation:pa-in .16s ease-out}@keyframes pa-in{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}}"
  ].join("\n");

  var style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  function chatMarkup(variant) {
    var closable = variant === "float";
    return [
      '<div class="pa-head"><div><p class="pa-title">Mohamed\'s assistant</p>',
      '<p class="pa-sub">Answers from his CV and projects</p></div>',
      closable
        ? '<button class="pa-close" type="button" data-pa-close aria-label="Close assistant">&times;</button>'
        : "",
      "</div>",
      '<div class="pa-log" role="log" aria-live="polite"></div>',
      '<form class="pa-form">',
      '<input class="pa-input" type="text" maxlength="1000" placeholder="Ask about projects, skills, or working with me" autocomplete="off" aria-label="Your question">',
      '<button class="pa-send" type="submit">Send</button>',
      "</form>",
      '<p class="pa-note">Work enquiries go straight to Mohamed.</p>'
    ].join("");
  }

  var chats = []; // every mounted panel: {root, log, form, input, send}

  function mount(rootEl, variant) {
    rootEl.classList.add("pa-panel", variant === "float" ? "pa-float" : "pa-inline");
    rootEl.innerHTML = chatMarkup(variant);
    var chat = {
      root: rootEl,
      log: rootEl.querySelector(".pa-log"),
      form: rootEl.querySelector(".pa-form"),
      input: rootEl.querySelector(".pa-input"),
      send: rootEl.querySelector(".pa-send")
    };
    chat.form.addEventListener("submit", function (event) {
      event.preventDefault();
      ask(chat.input.value.trim());
    });
    chats.push(chat);
    return chat;
  }

  function bubbleIn(chat, text, cls) {
    var el = document.createElement("div");
    el.className = "pa-msg " + cls;
    el.textContent = text;
    chat.log.appendChild(el);
    chat.log.scrollTop = chat.log.scrollHeight;
    return el;
  }

  function bubbleAll(text, cls) {
    chats.forEach(function (chat) {
      bubbleIn(chat, text, cls);
    });
  }

  // Minimal markdown: **bold**, *italic*, "- " bullets and "1." numbers.
  // Built with DOM nodes so model output can never inject HTML.
  function render(el, text) {
    el.textContent = "";
    String(text).split(/\r?\n/).forEach(function (line) {
      if (!line.trim()) {
        el.appendChild(document.createElement("br"));
        return;
      }
      var row = document.createElement("div");
      var bullet = line.match(/^\s*[-*]\s+(.*)$/);
      var numbered = line.match(/^\s*(\d+)\.\s+(.*)$/);
      if (bullet) {
        row.textContent = "\u2022 " + bullet[1];
      } else if (numbered) {
        row.textContent = numbered[1] + ". " + numbered[2];
      } else {
        row.textContent = line;
      }
      el.appendChild(row);
    });
    el.innerHTML = el.innerHTML
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  }

  function save() {
    try {
      store.setItem(STORAGE_KEY, JSON.stringify(history.slice(-MAX_TURNS * 2)));
    } catch (err) {
      /* storage may be disabled; the conversation still works in memory */
    }
  }

  // --- the inline panel in the Contact section -----------------------------
  var inlineHost = document.getElementById("assistant-inline");
  var inlineChat = inlineHost ? mount(inlineHost, "inline") : null;

  // --- the floating pill for the rest of the page --------------------------
  var root = document.createElement("div");
  root.className = "pa-root";
  root.innerHTML = [
    '<button class="pa-toggle" type="button" aria-expanded="false" aria-controls="pa-panel">',
    '<span class="pa-dot" aria-hidden="true"></span> Ask about my work',
    "</button>"
  ].join("");
  document.body.appendChild(root);

  var floatRoot = document.createElement("section");
  floatRoot.id = "pa-panel";
  document.body.appendChild(floatRoot);
  var floatChat = mount(floatRoot, "float");

  var toggle = root.querySelector(".pa-toggle");
  var closeBtn = floatChat.root.querySelector("[data-pa-close]");

  function openFloat() {
    floatChat.root.classList.add("open");
    toggle.style.display = "none";
    toggle.setAttribute("aria-expanded", "true");
    floatChat.input.focus();
  }

  function shutFloat() {
    floatChat.root.classList.remove("open");
    toggle.style.display = "";
    toggle.setAttribute("aria-expanded", "false");
  }

  toggle.addEventListener("click", openFloat);
  if (closeBtn) closeBtn.addEventListener("click", shutFloat);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && floatChat.root.classList.contains("open")) shutFloat();
  });

  // On the Contact section the inline panel is the chat: no second pill there.
  if (inlineChat && "IntersectionObserver" in window) {
    var io = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            root.classList.add("pa-hidden");
            if (floatChat.root.classList.contains("open")) shutFloat();
          } else {
            root.classList.remove("pa-hidden");
          }
        });
      },
      { threshold: 0.2 }
    );
    io.observe(inlineChat.root);
  }

  /* --- waiting on Mohamed ------------------------------------------------
   * While a question is with him the page polls for the answer, which lives
   * on the server. The poll also gives the server its chance to nudge him
   * once if the question has waited too long. */
  var pollTimer = null;
  var pollStarted = 0;

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function shownAnswer() {
    try {
      return store.getItem(SHOWN_KEY) || "";
    } catch (err) {
      return "";
    }
  }

  function markShown(id) {
    try {
      store.setItem(SHOWN_KEY, id || "");
    } catch (err) {
      /* not fatal */
    }
  }

  function setNote(contactSaved) {
    chats.forEach(function (chat) {
      var note = chat.root.querySelector(".pa-note");
      if (!note) return;
      note.textContent = contactSaved
        ? "Mohamed has your question and your contact details."
        : "Mohamed has your question. His answer appears here.";
    });
  }

  function showAnswer(state) {
    if (!state || !state.answer) return;
    if (state.id && shownAnswer() === state.id) return;
    var text = state.answer_text || state.answer;
    bubbleAll(text, "bot");
    history.push({ role: "assistant", content: text });
    save();
    if (state.id) markShown(state.id);
    chats.forEach(function (chat) {
      var note = chat.root.querySelector('.pa-note');
      if (note) note.textContent = 'Mohamed answered. Ask me anything else about his work.';
    });
    stopPolling();
  }

  function applyHandoff(state) {
    if (!state || !state.status) return;
    if (state.status === "answered" || state.status === "delivered") showAnswer(state);
    else if (state.status === "open" || state.status === "waiting") {
      setNote(state.contact_saved);
      startPolling();
    }
  }

  function poll() {
    if (Date.now() - pollStarted > POLL_MAX_MS) {
      stopPolling();
      return;
    }
    fetch(HANDOFF_ENDPOINT + "?session_id=" + encodeURIComponent(sessionId))
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(applyHandoff)
      .catch(function () {
        /* a dropped poll is not an error: the answer is on the server */
      });
  }

  function startPolling() {
    if (pollTimer) return;
    pollStarted = Date.now();
    pollTimer = setInterval(poll, POLL_MS);
  }

  history.forEach(function (turn) {
    bubbleAll(turn.content, turn.role === "user" ? "user" : "bot");
  });
  if (!history.length) {
    bubbleAll(
      "Hi. Ask me about Mohamed's projects, skills or services, or tell me what you want to build and I will pass it to him.",
      "bot"
    );
  }

  /* A returning visitor, or one who reloaded while a question was open. */
  fetch(HANDOFF_ENDPOINT + "?session_id=" + encodeURIComponent(sessionId))
    .then(function (response) {
      return response.ok ? response.json() : null;
    })
    .then(applyHandoff)
    .catch(function () {});

  var busy = false;

  function setBusy(state) {
    busy = state;
    chats.forEach(function (chat) {
      chat.send.disabled = state;
    });
  }

  function ask(text) {
    if (!text || busy) return;

    setBusy(true);
    chats.forEach(function (chat) {
      chat.input.value = "";
    });
    bubbleAll(text, "user");
    var pendings = chats.map(function (chat) {
      return bubbleIn(chat, "...", "bot");
    });

    var payload = {
      message: text,
      session_id: sessionId,
      history: history.slice(-MAX_TURNS * 2)
    };

    fetch(ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    })
      .then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (data) {
        var reply = (data && data.reply) || "Sorry, I could not answer that.";
        pendings.forEach(function (el) {
          el.className = "pa-msg bot";
          render(el, reply);
        });
        history.push({ role: "user", content: text });
        history.push({ role: "assistant", content: reply });
        save();
        if (data && data.handoff) applyHandoff(data.handoff);
      })
      .catch(function () {
        pendings.forEach(function (el) {
          el.textContent =
            "The assistant is not reachable right now. You can email Mohamed at mofaty24@gmail.com.";
          el.className = "pa-msg err";
        });
      })
      .then(function () {
        setBusy(false);
        chats.forEach(function (chat) {
          chat.log.scrollTop = chat.log.scrollHeight;
        });
      });
  }
})();
