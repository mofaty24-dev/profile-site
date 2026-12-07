/* Portfolio assistant widget.
 * Talks to the FastAPI endpoint at /api/chat. Keeps the conversation in the
 * page (and in sessionStorage) so it survives a reload, and sends the last few
 * turns with each request so the server stays stateless.
 */
(function () {
  "use strict";

  var ENDPOINT = "/api/chat";
  var STORAGE_KEY = "mohamed-assistant-history";
  var MAX_TURNS = 8;

  var history = [];
  try {
    history = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || "[]") || [];
  } catch (err) {
    history = [];
  }

  var sessionId = (function () {
    var key = "mohamed-assistant-session";
    var existing = sessionStorage.getItem(key);
    if (existing) return existing;
    var fresh = "s-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
    sessionStorage.setItem(key, fresh);
    return fresh;
  })();

  var css = [
    ".pa-root{position:fixed;right:20px;bottom:20px;z-index:60;font-family:'IBM Plex Sans',system-ui,sans-serif}",
    ".pa-toggle{display:flex;align-items:center;gap:8px;background:#040705;color:#e8f5ee;border:1px solid #1d3a2b;border-radius:999px;padding:12px 18px;font-size:14px;cursor:pointer;box-shadow:0 8px 30px rgba(0,0,0,.45)}",
    ".pa-toggle:hover{border-color:#35f48a}",
    ".pa-dot{width:8px;height:8px;border-radius:50%;background:#35f48a;box-shadow:0 0 10px #35f48a}",
    ".pa-panel{position:fixed;right:20px;bottom:20px;width:min(380px,calc(100vw - 32px));height:min(520px,calc(100vh - 40px));background:#070d09;border:1px solid #1d3a2b;border-radius:16px;display:none;flex-direction:column;overflow:hidden;box-shadow:0 20px 60px rgba(0,0,0,.6);z-index:61}",
    ".pa-panel.open{display:flex}",
    ".pa-head{display:flex;align-items:center;justify-content:space-between;padding:14px 16px;border-bottom:1px solid #14251b}",
    ".pa-title{font-size:14px;font-weight:600;color:#e8f5ee;margin:0}",
    ".pa-sub{font-size:11px;color:#7f9a8c;margin:2px 0 0}",
    ".pa-close{background:none;border:0;color:#7f9a8c;font-size:18px;cursor:pointer;line-height:1;padding:4px}",
    ".pa-close:hover{color:#e8f5ee}",
    ".pa-log{flex:1;overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:10px}",
    ".pa-msg{max-width:85%;padding:10px 12px;border-radius:12px;font-size:13.5px;line-height:1.5;white-space:pre-wrap;word-wrap:break-word}",
    ".pa-msg.user{align-self:flex-end;background:#123524;color:#dff7e9;border:1px solid #1d5c3c}",
    ".pa-msg.bot{align-self:flex-start;background:#0c1712;color:#cfe6d9;border:1px solid #173024}",
    ".pa-msg.err{align-self:flex-start;background:#2a1414;color:#f3c9c9;border:1px solid #4a2020}",
    ".pa-form{display:flex;gap:8px;padding:12px;border-top:1px solid #14251b}",
    ".pa-input{flex:1;background:#0b1510;border:1px solid #1d3a2b;border-radius:10px;color:#e8f5ee;padding:10px 12px;font-size:13.5px;font-family:inherit}",
    ".pa-input:focus{outline:none;border-color:#35f48a}",
    ".pa-send{background:#35f48a;color:#04120b;border:0;border-radius:10px;padding:0 14px;font-weight:600;font-size:13px;cursor:pointer}",
    ".pa-send:disabled{opacity:.5;cursor:default}",
    ".pa-note{padding:0 16px 12px;font-size:11px;color:#5f7a6c}",
    ".assistant-cta{display:flex;flex-direction:column;gap:12px;align-items:flex-start}",
    ".assistant-cta-lead{margin:0;max-width:46ch}",
    ".assistant-cta-note{margin:0;font-size:13px;color:#7f9a8c}",
    "@media (max-width:640px){.pa-root{left:12px;right:12px;bottom:12px}.pa-toggle{width:100%;justify-content:center}.pa-panel{left:12px;right:12px;bottom:12px;width:auto;height:min(72vh,520px)}}",
    "@media (prefers-reduced-motion:no-preference){.pa-panel{animation:pa-in .16s ease-out}@keyframes pa-in{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}}"
  ].join("\n");

  var style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  var root = document.createElement("div");
  root.className = "pa-root";
  root.innerHTML = [
    '<button class="pa-toggle" type="button" id="pa-toggle" aria-expanded="false" aria-controls="pa-panel">',
    '<span class="pa-dot" aria-hidden="true"></span> Ask about my work',
    "</button>",
    '<section class="pa-panel" id="pa-panel" aria-label="Portfolio assistant">',
    "<div class=\"pa-head\"><div><p class=\"pa-title\">Mohamed's assistant</p>",
    '<p class="pa-sub">Answers from his CV and projects</p></div>',
    '<button class="pa-close" type="button" id="pa-close" aria-label="Close assistant">&times;</button></div>',
    '<div class="pa-log" id="pa-log" role="log" aria-live="polite"></div>',
    '<form class="pa-form" id="pa-form">',
    '<input class="pa-input" id="pa-input" type="text" maxlength="1000" placeholder="Ask about projects, skills, rates" autocomplete="off" aria-label="Your question">',
    '<button class="pa-send" id="pa-send" type="submit">Send</button>',
    "</form>",
    '<p class="pa-note">Work enquiries go straight to Mohamed.</p>',
    "</section>"
  ].join("");
  document.body.appendChild(root);

  var panel = root.querySelector("#pa-panel");
  var toggle = root.querySelector("#pa-toggle");
  var close = root.querySelector("#pa-close");
  var log = root.querySelector("#pa-log");
  var form = root.querySelector("#pa-form");
  var input = root.querySelector("#pa-input");
  var send = root.querySelector("#pa-send");

  function bubble(text, cls) {
    var el = document.createElement("div");
    el.className = "pa-msg " + cls;
    el.textContent = text;
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
    return el;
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
    log.scrollTop = log.scrollHeight;
  }

  function save() {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(history.slice(-MAX_TURNS * 2)));
    } catch (err) {
      /* storage may be disabled; the conversation still works in memory */
    }
  }

  history.forEach(function (turn) {
    bubble(turn.content, turn.role === "user" ? "user" : "bot");
  });
  if (!history.length) {
    bubble("Hi. Ask me about Mohamed's projects, skills or services, or about working with him.", "bot");
  }

  function open() {
    panel.classList.add("open");
    toggle.style.display = "none";
    toggle.setAttribute("aria-expanded", "true");
    input.focus();
  }

  function shut() {
    panel.classList.remove("open");
    toggle.style.display = "";
    toggle.setAttribute("aria-expanded", "false");
  }

  toggle.addEventListener("click", open);

  Array.prototype.forEach.call(
    document.querySelectorAll("[data-assistant-open]"),
    function (button) {
      button.addEventListener("click", function (event) {
        event.preventDefault();
        open();
      });
    }
  );
  close.addEventListener("click", shut);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && panel.classList.contains("open")) shut();
  });

  var busy = false;

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var text = input.value.trim();
    if (!text || busy) return;

    busy = true;
    send.disabled = true;
    input.value = "";
    bubble(text, "user");
    var pending = bubble("...", "bot");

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
        pending.className = "pa-msg bot";
        render(pending, reply);
        history.push({ role: "user", content: text });
        history.push({ role: "assistant", content: reply });
        save();
      })
      .catch(function () {
        pending.textContent =
          "The assistant is not reachable right now. You can email Mohamed at mofaty24@gmail.com.";
        pending.className = "pa-msg err";
      })
      .then(function () {
        busy = false;
        send.disabled = false;
        log.scrollTop = log.scrollHeight;
        input.focus();
      });
  });
})();
