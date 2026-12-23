"use strict";
/* VAX chat: one screen. Talk, and scanning runs from the chat itself.
   Bottom nav, search, menu, chips, attach and emoji are all wired to
   real behaviour: vault and conversations come from the server,
   settings change this device, nothing is a dead decoration. */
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

function clock(date) {
  const d = date ? new Date(date) : new Date();
  return d.toLocaleTimeString("ar-EG", { hour: "numeric", minute: "2-digit" });
}
$("date-pill").textContent = "اليوم";

function addMessage(role, text, extraClass, when) {
  const welcome = $("welcome");
  if (welcome) welcome.remove();
  const row = document.createElement("div");
  row.className = "msg " + role + (extraClass ? " " + extraClass : "");
  if (role === "assistant") {
    const img = document.createElement("span");
    img.className = "avatar sparkle-avatar";
    img.textContent = "✦";
    img.setAttribute("aria-hidden", "true");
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
    const body = document.createElement("span");
    body.textContent = text;
    const meta = document.createElement("span");
    meta.className = "msg-meta";
    const time = document.createElement("span");
    time.textContent = clock(when);
    meta.appendChild(time);
    if (role === "user") {
      const checks = document.createElement("span");
      checks.className = "checks";
      checks.textContent = "✓✓";
      checks.setAttribute("aria-label", "اتسلمت");
      meta.appendChild(checks);
    }
    bubble.append(body, meta);
    if (role === "assistant") {
      const actions = document.createElement("span");
      actions.className = "msg-actions";
      const mk = (label, glyph, fn) => {
        const b = document.createElement("button");
        b.type = "button"; b.textContent = glyph;
        b.setAttribute("aria-label", label); b.title = label;
        b.addEventListener("click", () => fn(b));
        return b;
      };
      actions.append(
        mk("انسخ الرد", "⧉", (b) => {
          if (navigator.clipboard) navigator.clipboard.writeText(text);
          b.textContent = "✓"; setTimeout(() => { b.textContent = "⧉"; }, 1200);
        }),
        mk("عجبني", "👍", (b) => b.classList.toggle("on")),
        mk("ما عجبنيش", "👎", (b) => b.classList.toggle("on")),
        mk("اسمع الرد", "🔊", () => {
          if ("speechSynthesis" in window) {
            speechSynthesis.cancel();
            const u = new SpeechSynthesisUtterance(text);
            u.lang = "ar-EG"; speechSynthesis.speak(u);
          }
        }));
      bubble.appendChild(actions);
    }
  }
  row.appendChild(bubble);
  messagesEl.appendChild(row);
  scrollDown();
  return row;
}

async function api(path, body, method) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 75000);
  try {
    const res = await fetch(path, {
      signal: controller.signal,
      method: method || (body === undefined ? "GET" : "POST"),
      headers: {
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        ...(token ? { Authorization: "Bearer " + token } : {}),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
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

/* Open straight into chat: a guest account is made silently on first
   visit. If registration is closed, the small login form appears. */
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
      if (message.includes("ترمكس") && data.reply.includes("بعت")) {
        for (let i = 0; i < 12; i++) {
          await new Promise(r => setTimeout(r, 3000));
          const [r2, d2] = await api("/v1/termux/commands/latest");
          if (r2.ok && d2.status === "done") {
            addMessage("assistant", "نتيجة Termux:\n" + d2.result);
            break;
          }
        }
      }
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
  $("emoji-row").hidden = true;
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

/* ---- sheet shared by menu, vault, groups, settings, search ---- */
const backdrop = $("sheet-backdrop");
const sheetBody = $("sheet-body");

function openSheet(title) {
  $("sheet-title").textContent = title;
  sheetBody.innerHTML = "";
  backdrop.hidden = false;
  return sheetBody;
}
function closeSheet() {
  backdrop.hidden = true;
  setActiveNav("chat");
  inputEl.focus();
}
$("sheet-close").addEventListener("click", closeSheet);
backdrop.addEventListener("click", (event) => {
  if (event.target === backdrop) closeSheet();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !backdrop.hidden) closeSheet();
});

function sheetText(text) {
  const p = document.createElement("p");
  p.textContent = text;
  sheetBody.appendChild(p);
  return p;
}
function sheetItem(label, small, onClick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "sheet-item";
  const span = document.createElement("span");
  span.textContent = label;
  if (small) {
    const sub = document.createElement("small");
    sub.textContent = small;
    span.appendChild(sub);
  }
  btn.appendChild(span);
  btn.addEventListener("click", onClick);
  sheetBody.appendChild(btn);
  return btn;
}
function sheetStat(label, value) {
  const row = document.createElement("div");
  row.className = "sheet-stat";
  const name = document.createElement("span");
  name.textContent = label;
  const val = document.createElement("b");
  val.textContent = value;
  row.append(name, val);
  sheetBody.appendChild(row);
}

function clearChat(announce) {
  history.length = 0;
  conversationId = null;
  sessionStorage.removeItem("vax_conversation_id");
  messagesEl.querySelectorAll(".msg").forEach((row) => row.remove());
  if (announce) {
    addMessage("assistant", "مسحت الشات. نبدأ من جديد، كلمني أو قولي «افحص».");
  }
}

/* ---- menu ---- */
$("menu-btn").addEventListener("click", () => {
  openSheet("قائمة VAX");
  sheetItem("افحص النظام", "حالة الأنظمة السبعة من الشات", () => {
    closeSheet(); send("افحص النظام");
  });
  sheetItem("افحص مختبر تدريب", "فحص تدريبي آمن مع تقرير", () => {
    closeSheet(); send("افحص مختبر تدريب");
  });
  [["حالة الأنظمة", "كل الأنظمة السبعة وأوامرها"],
   ["شغل الرادار", "مسح صحة الخادم والتنبيهات"],
   ["الخصوصية", "نظام التخفي وتنقيح البيانات"],
   ["حالة التشفير", "تشفير وفك تشفير من الشات"],
   ["حالة الخزنة", "مفاتيحك المحفوظة بأمان"],
   ["عرض الكود", "ملفات المشروع للقراءة فقط"],
   ["حالة التجربة", "نظام التجربة والعد التنازلي"],
   ["ذاكرتك", "اللي VAX فاكره عنك"],
   ["الأدوات", "أدوات VAX المسجلة"],
   ["مهامي", "مهامك المحفوظة"],
   ["إشعاراتي", "تنبيهاتك"],
  ].forEach(([label, small]) => sheetItem(label, small, () => {
    closeSheet(); send(label);
  }));
  sheetItem("بتقدر تعمل إيه؟", "قدرات VAX الحالية بصراحة", () => {
    closeSheet(); send("ايه الحاجات اللي بتقدر تعملها دلوقتي؟");
  });
  sheetItem("ابحث في محادثاتك", "بحث حقيقي في محادثات حسابك", () => {
    closeSheet();
    const bar = $("search-bar"); bar.hidden = false; $("search-input").focus();
  });
  sheetItem("الخزنة الآمنة", "مفاتيحك المشفرة وحالتها", () => {
    closeSheet(); openVault();
  });
  sheetItem("محادثة جديدة", "يبدأ محادثة نظيفة من غير ما يمسح القديمة", () => {
    closeSheet(); clearChat(true);
  });
  sheetItem("امسح الشات من الشاشة", "يمسح اللي شايفه هنا بس", () => {
    closeSheet(); clearChat(true);
  });
});

/* ---- search: real server search over this account's chats ---- */
$("search-btn")?.addEventListener("click", () => {
  const bar = $("search-bar");
  bar.hidden = !bar.hidden;
  if (!bar.hidden) $("search-input").focus();
});
async function runSearch() {
  const q = $("search-input").value.trim();
  if (!q) return;
  openSheet("نتائج البحث عن «" + q + "»");
  sheetText("بدور في محادثاتك…");
  if (!(await ensureToken())) {
    sheetBody.innerHTML = "";
    sheetText("سجل دخولك الأول عشان أبحث في محادثاتك.");
    return;
  }
  const [res, data] = await api(
    "/v1/conversations/search?q=" + encodeURIComponent(q));
  sheetBody.innerHTML = "";
  if (!res.ok || !Array.isArray(data.hits) || !data.hits.length) {
    sheetText("ملقيتش حاجة مطابقة في محادثاتك. جرب كلمة تانية.");
    return;
  }
  data.hits.forEach((hit) => {
    sheetItem(hit.title || "محادثة", hit.snippet || "", () => {
      loadConversation(hit.conversation_id);
    });
  });
}
$("search-go").addEventListener("click", runSearch);
$("search-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter") runSearch();
});

async function loadConversation(id) {
  closeSheet();
  if (!(await ensureToken())) return;
  const [res, data] = await api("/v1/conversations/" + id + "/messages");
  if (!res.ok || !Array.isArray(data)) {
    addMessage("assistant", "معرفتش أفتح المحادثة دي. جرب تاني.");
    return;
  }
  clearChat(false);
  conversationId = id;
  sessionStorage.setItem("vax_conversation_id", id);
  data.forEach((row) => {
    if (row.role === "user" || row.role === "assistant") {
      history.push({ role: row.role, content: row.content });
      addMessage(row.role, row.content, "", row.created_at);
    }
  });
  if (!data.length) addMessage("assistant", "المحادثة دي فاضية. كلمني ونبدأ.");
  scrollDown();
}

/* ---- bottom nav ---- */
function setActiveNav(name) {
  document.querySelectorAll(".nav-item").forEach((item) => {
    item.classList.toggle("active", item.dataset.nav === name);
  });
}

async function openVault() {
  openSheet("الخزنة الآمنة");
  sheetText("مفاتيحك بتتخزن مشفّرة على الخادم، وقيمها عمرها ما بتظهر " +
    "في أي رد. دي حالة خزنتك الحقيقية دلوقتي:");
  if (!(await ensureToken())) {
    sheetText("سجل دخولك الأول عشان تشوف خزنتك.");
    return;
  }
  const [healthRes, health] = await api("/v1/vault/health");
  const [listRes, secrets] = await api("/v1/vault/secrets");
  if (healthRes.ok && health.counts) {
    sheetStat("الخزنة متظبطة على الخادم",
      health.vault_configured ? "أيوه" : "لسه");
    sheetStat("مفاتيح محفوظة", String(health.counts.total || 0));
    sheetStat("مفاتيح شغالة", String(health.counts.active || 0));
    sheetStat("محتاجة تدوير قريب",
      String((health.counts.due_soon || 0) + (health.counts.overdue || 0)));
  }
  if (listRes.ok && Array.isArray(secrets) && secrets.length) {
    secrets.forEach((secret) => {
      sheetStat((secret.provider || "مفتاح") + " · " + (secret.label || ""),
        secret.is_active ? "شغال" : "ملغي");
    });
  } else if (listRes.ok) {
    sheetText("لسه مفيش مفاتيح محفوظة في خزنتك.");
  }
  sheetItem("إزاي أؤمّن مفاتيحي؟", "اسأل VAX في الشات", () => {
    closeSheet();
    send("كيف أؤمّن ملفاتي ومفاتيحي؟ اشرح لي خطوات عملية بسيطة.");
  });
}

async function openGroups() {
  openSheet("المجموعات");
  sheetText("لسه مفيش مجموعات في VAX، فمش همثّل إنها موجودة. " +
    "دي محادثاتك الحقيقية المحفوظة، دوس على أي واحدة تفتحها:");
  if (!(await ensureToken())) {
    sheetText("سجل دخولك الأول عشان تشوف محادثاتك.");
    return;
  }
  const [res, data] = await api("/v1/conversations?limit=30");
  if (!res.ok || !Array.isArray(data) || !data.length) {
    sheetText("لسه مفيش محادثات محفوظة. كلمني وهتظهر هنا.");
    return;
  }
  data.forEach((row) => {
    const when = row.updated_at ? clock(row.updated_at) : "";
    const count = row.message_count != null
      ? row.message_count + " رسالة" : "";
    sheetItem(row.title || "محادثة",
      [count, when].filter(Boolean).join(" · "),
      () => loadConversation(row.id));
  });
}

function openSettings() {
  openSheet("الإعدادات");
  const big = document.body.classList.contains("big-text");
  sheetItem(big ? "خط الشات: كبير" : "خط الشات: عادي",
    "دوس للتبديل، بيتحفظ على موبايلك", () => {
      const on = document.body.classList.toggle("big-text");
      localStorage.setItem("vax_big_text", on ? "1" : "");
      openSettings();
    });
  sheetItem("محادثة جديدة", "يبدأ من نظيف من غير مسح القديمة", () => {
    closeSheet(); clearChat(true);
  });
  sheetItem("تسجيل خروج", "يمسح جلسة الموبايل ده ويرجع كضيف", () => {
    token = "";
    sessionStorage.removeItem("vax_access_token");
    clearChat(false);
    closeSheet();
    addMessage("assistant", "خرجت من الجلسة. كلمني وهعملك جلسة ضيف جديدة.");
    ensureToken();
  });
  sheetItem("حالة الخادم", "يفحص VAX نفسه ويرد بالتقرير في الشات", () => {
    closeSheet(); send("افحص النظام");
  });
}

document.querySelectorAll(".nav-item").forEach((item) => {
  item.addEventListener("click", () => {
    setActiveNav(item.dataset.nav);
    if (item.dataset.nav === "chat") {
      backdrop.hidden = true;
      scrollDown();
      inputEl.focus();
    } else if (item.dataset.nav === "vault") {
      openVault();
    } else if (item.dataset.nav === "groups") {
      openGroups();
    } else if (item.dataset.nav === "settings") {
      openSettings();
    }
  });
});

/* ---- attach: images VAX can see, text files into the composer ---- */
$("attach-btn").addEventListener("click", () => $("attach-input").click());

function addImageMessage(dataUrl, caption) {
  const welcome = $("welcome");
  if (welcome) welcome.remove();
  const row = document.createElement("div");
  row.className = "msg user";
  const bubble = document.createElement("div");
  bubble.className = "bubble image-bubble";
  const img = document.createElement("img");
  img.src = dataUrl;
  img.alt = "الصورة اللي بعتها";
  bubble.appendChild(img);
  if (caption) {
    const cap = document.createElement("span");
    cap.textContent = caption;
    bubble.appendChild(cap);
  }
  const meta = document.createElement("span");
  meta.className = "msg-meta";
  meta.textContent = clock() + " ✓✓";
  bubble.appendChild(meta);
  row.appendChild(bubble);
  messagesEl.appendChild(row);
  scrollDown();
}

/* Compress on the phone first: max 1024px, JPEG, so upload is fast
   and the server limit is never hit by a camera photo. */
async function compressImage(file) {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, 1024 / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", 0.82);
}

async function sendImage(file) {
  if (file.size > 15 * 1024 * 1024) {
    addMessage("assistant", "الصورة أكبر من 15 ميجا، جرب صورة أصغر.");
    return;
  }
  let dataUrl;
  try {
    dataUrl = await compressImage(file);
  } catch (e) {
    addMessage("assistant", "معرفتش أفتح الصورة دي على موبايلك، جرب صورة تانية.");
    return;
  }
  const question = inputEl.value.trim();
  inputEl.value = "";
  addImageMessage(dataUrl, question);
  history.push({ role: "user", content: "[صورة] " + (question || "اوصف الصورة دي") });
  sendBtn.disabled = true;
  const typing = addMessage("assistant", "VAX بيشوف الصورة…", "typing");
  try {
    if (!(await ensureToken())) {
      typing.remove();
      addMessage("assistant", "سجل دخولك من النموذج اللي تحت الأول، وبعدها ابعت الصورة.");
      return;
    }
    const body = { image_base64: dataUrl.split(",")[1], question };
    if (conversationId) body.conversation_id = conversationId;
    const [res, data] = await api("/v1/chat/image", body);
    typing.remove();
    if (res.ok && data.reply) {
      if (data.conversation_id) {
        conversationId = data.conversation_id;
        sessionStorage.setItem("vax_conversation_id", conversationId);
      }
      history.push({ role: "assistant", content: data.reply });
      addMessage("assistant", data.reply);
    } else {
      addMessage("assistant",
        (typeof data.detail === "string" && data.detail) ||
        "معرفتش أشوف الصورة دلوقتي، جرب تاني.");
    }
  } catch (e) {
    typing.remove();
    addMessage("assistant", "الرد اتأخر أو الاتصال قطع. ابعت الصورة تاني وهيشوفها.");
  } finally {
    sendBtn.disabled = false;
    inputEl.focus();
  }
}

$("attach-input").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  if (file.type.startsWith("image/")) {
    sendImage(file);
    return;
  }
  if (file.size > 100 * 1024) {
    addMessage("assistant",
      "الملف «" + file.name + "» أكبر من 100 كيلوبايت، فمقدرش أقراه " +
      "هنا دلوقتي. ابعت جزء أصغر منه كنص، أو ابعت صورة وهشوفها.");
    return;
  }
  try {
    const text = await file.text();
    inputEl.value = "ده محتوى ملف «" + file.name + "»، راجعه وقولي رأيك:\n" +
      text.slice(0, 3500);
    inputEl.dispatchEvent(new Event("input"));
    inputEl.focus();
  } catch (e) {
    addMessage("assistant",
      "معرفتش أقرا الملف «" + file.name + "». اللي بيشتغل دلوقتي " +
      "صور وملفات نصية صغيرة.");
  }
});

/* ---- emoji picker ---- */
const EMOJIS = ["😀", "😂", "🥰", "😎", "🤔", "👍", "🙏", "🔥",
  "❤️", "✅", "🛡️", "🔐", "🚀", "💪", "👋", "🎉"];
const emojiRow = $("emoji-row");
EMOJIS.forEach((emoji) => {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = emoji;
  btn.setAttribute("aria-label", emoji);
  btn.addEventListener("click", () => {
    inputEl.value += emoji;
    inputEl.focus();
  });
  emojiRow.appendChild(btn);
});
$("emoji-btn").addEventListener("click", () => {
  emojiRow.hidden = !emojiRow.hidden;
});

if (localStorage.getItem("vax_big_text")) {
  document.body.classList.add("big-text");
}
ensureToken();
inputEl.focus();

/* VAX-NEW-LOOK v12 — live status bar */
(() => {
  const dot = document.getElementById("status-dot");
  const text = document.getElementById("status-text");
  const clock = document.getElementById("status-clock");
  if (!dot || !text) return;
  const tick = () => { if (clock) clock.textContent = new Date().toLocaleTimeString("ar-EG", {hour:"2-digit",minute:"2-digit"}); };
  tick(); setInterval(tick, 30000);
  const check = async () => {
    try {
      const r = await fetch("/health", {cache:"no-store"});
      const d = await r.json();
      dot.classList.toggle("ok", d.status === "ok");
      text.textContent = d.status === "ok" ? `السيرفر شغال · v${d.version}` : "السيرفر مش جاهز";
    } catch { dot.classList.remove("ok"); text.textContent = "مفيش اتصال بالسيرفر"; }
  };
  check(); setInterval(check, 30000);
})();

/* ---- cosmic v15: center sparkle, mic, plus ---- */
document.querySelector(".nav-sparkle")?.addEventListener("click", () => {
  setActiveNav("chat"); closeSheet();
  document.getElementById("chat-input")?.focus();
  document.getElementById("messages")?.scrollTo({top: 0, behavior: "smooth"});
});
document.getElementById("plus-btn")?.addEventListener("click", () =>
  document.getElementById("attach-input")?.click());
document.getElementById("mic-btn")?.addEventListener("click", () => {
  const Rec = window.SpeechRecognition || window.webkitSpeechRecognition;
  const input = document.getElementById("chat-input");
  if (!Rec) { if (input) input.placeholder = "المتصفح ده مش بيدعم الصوت، اكتب هنا…"; input?.focus(); return; }
  const rec = new Rec(); rec.lang = "ar-EG"; rec.interimResults = false;
  rec.onresult = (e) => { if (input) { input.value = e.results[0][0].transcript; input.focus(); } };
  rec.onerror = () => { if (input) input.placeholder = "ما سمعتكش، جرب تاني أو اكتب هنا…"; };
  rec.start();
});

/* ---- v18 reference header: back + voice call ---- */
document.getElementById("back-btn")?.addEventListener("click", () => {
  closeSheet(); setActiveNav("chat"); scrollDown(); inputEl.focus();
});
document.getElementById("phone-btn")?.addEventListener("click", () => {
  document.getElementById("mic-btn")?.click();
});

/* Termux bridge status in header (online/offline, honest). */
async function refreshTermuxStatus() {
  const el = document.getElementById("termux-status");
  if (!el || !token) return;
  try {
    const [res, data] = await api("/v1/termux/status");
    if (res.ok) el.textContent = data.online ? "Termux متصل" :
      (data.linked ? "Termux غير متصل" : "متصل الآن");
  } catch (e) { /* keep default label */ }
}
setInterval(refreshTermuxStatus, 15000);
setTimeout(refreshTermuxStatus, 1500);
