"use strict";
/* VAX chat: one screen. Talk, and scanning runs from the chat itself. */
const $ = (id) => document.getElementById(id);
const messagesEl = $("messages");
const inputEl = $("chat-input");
const sendBtn = $("chat-send");
const history = [];
let conversationId = sessionStorage.getItem("vax_conversation_id") || null;
let token = sessionStorage.getItem("vax_access_token") || "";

function scrollDown() {
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function addMessage(role, text, extraClass) {
  const welcome = $("welcome");
  if (welcome) welcome.remove();
  const row = document.createElement("div");
  row.className = "msg " + role + (extraClass ? " " + extraClass : "");
  if (role === "assistant") {
    const img = document.createElement("img");
    img.className = "avatar";
    img.src = "/web/icon.svg?v=8";
    img.alt = "";
    row.appendChild(img);
  }
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if (extraClass === "typing") {
    const label = document.createElement("span");
    label.textContent = text;
    const dots = document.createElement("span");
    dots.className = "typing-dots";
    dots.setAttribute("aria-hidden", "true");
    dots.append(document.createElement("i"), document.createElement("i"),
      document.createElement("i"));
    bubble.append(label, dots);
  } else {
    bubble.textContent = text;
  }
  row.appendChild(bubble);
  messagesEl.appendChild(row);
  scrollDown();
  return row;
}

async function api(path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 75000);
  try {
  const res = await fetch(path, {
    signal: controller.signal,
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: "Bearer " + token } : {}),
    },
    body: JSON.stringify(body),
  });
  let data = {};
  try { data = await res.json(); } catch (e) { /* non-JSON error */ }
  return [res, data];
  } finally { clearTimeout(timer); }
}

function randomGuest() {
  const id = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const digits = String(Math.floor(1000 + Math.random() * 9000));
  return {
    email: "guest-" + id + "@example.com",
    /* Unrelated passphrase: the password policy rejects passwords
       containing the email name, so the id must not repeat here. */
    password: "Qamar-Sahara-" + digits + "!z",
  };
}

/* Open straight into chat like the phone app: a guest account is made
   silently on first visit. If registration is closed on the server,
   the small login form appears instead. */
async function ensureToken() {
  if (token) return true;
  const [res, data] = await api("/v1/auth/register", randomGuest());
  if (res.ok && data.access_token) {
    token = data.access_token;
    sessionStorage.setItem("vax_access_token", token);
    return true;
  }
  $("auth-form").hidden = false;
  return false;
}

async function auth(path) {
  const email = $("auth-email").value.trim();
  const password = $("auth-password").value;
  const [res, data] = await api(path, { email, password });
  if (res.ok && data.access_token) {
    token = data.access_token;
    sessionStorage.setItem("vax_access_token", token);
    $("auth-form").hidden = true;
    $("auth-error").textContent = "";
    addMessage("assistant", "تمام، دخلت. كلمني أو قولي «افحص».");
  } else {
    $("auth-error").textContent =
      (typeof data.detail === "string" && data.detail) ||
      "الدخول متعملش، راجع البيانات وحاول تاني.";
  }
}

$("auth-form").addEventListener("submit", (event) => {
  event.preventDefault();
  auth("/v1/auth/login");
});
$("auth-register").addEventListener("click", () => auth("/v1/auth/register"));

async function send(text) {
  const message = (text || "").trim();
  if (!message) return;
  addMessage("user", message);
  history.push({ role: "user", content: message });
  sendBtn.disabled = true;
  const typing = addMessage("assistant", "VAX بيكتب…", "typing");
  try {
    if (!(await ensureToken())) {
      typing.remove();
      addMessage("assistant", "سجل دخولك من النموذج اللي تحت الأول، وبعدها كلمني.");
      return;
    }
    const body = { messages: history.slice(-20) };
    if (conversationId) body.conversation_id = conversationId;
    let [res, data] = await api("/v1/chat", body);
    if (res.status === 401) {
      token = "";
      sessionStorage.removeItem("vax_access_token");
      conversationId = null;
      sessionStorage.removeItem("vax_conversation_id");
      if (await ensureToken()) {
        [res, data] = await api("/v1/chat", { messages: history.slice(-20) });
      }
    }
    typing.remove();
    if (res.ok && data.reply) {
      if (data.conversation_id) {
        conversationId = data.conversation_id;
        sessionStorage.setItem("vax_conversation_id", conversationId);
      }
      history.push({ role: "assistant", content: data.reply });
      addMessage("assistant", data.reply);
    } else if (res.status === 503) {
      addMessage("assistant",
        "الذكاء الاصطناعي العام مش متظبط على الخادم لسه، فمقدرش أرد " +
        "على الأسئلة العامة دلوقتي. لكن الفحص شغال من الشات: جرب " +
        "«افحص النظام» أو «افحص مختبر تدريب».");
    } else {
      addMessage("assistant",
        (typeof data.detail === "string" && data.detail) ||
        "حصلت مشكلة والرد موصلش. جرب تاني.");
    }
  } catch (e) {
    typing.remove();
    addMessage("assistant", "الرد اتأخر أو الاتصال قطع، فموصلش. دوس ابعت تاني وهيرد.");
  } finally {
    sendBtn.disabled = false;
    inputEl.focus();
  }
}

$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = inputEl.value;
  inputEl.value = "";
  inputEl.style.height = "auto";
  send(text);
});

inputEl.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $("chat-form").requestSubmit();
  }
});

inputEl.addEventListener("input", () => {
  inputEl.style.height = "auto";
  inputEl.style.height = Math.min(inputEl.scrollHeight, 140) + "px";
});

document.querySelectorAll(".chip").forEach((chip) => {
  chip.addEventListener("click", () => send(chip.dataset.send));
});

$("clear-chat").addEventListener("click", () => {
  history.length = 0;
  conversationId = null;
  sessionStorage.removeItem("vax_conversation_id");
  messagesEl.innerHTML = "";
  addMessage("assistant", "مسحت الشات. نبدأ من جديد، كلمني أو قولي «افحص».");
});

ensureToken();
inputEl.focus();
