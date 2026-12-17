<p align="center">
  <img src="docs/assets/banner.svg" alt="VAX — كلّمه، يردّ، ويفحص من الشات نفسه" width="100%">
</p>

<h1 align="center">VAX — كلّمه، يردّ، ويفحص من الشات نفسه</h1>

<p align="center"><i>VAX — Talk to it, it replies, and it scans from the chat itself</i></p>

<p align="center">
  <b>ذكاء اصطناعي عام بواجهة شات بسيطة</b><br>
  تسأله في أي موضوع فيرد، وتقوله «افحص» فينفّذ الفحص السلبي ويرجع بالتقرير —
  وفحص أي موقع حقيقي لازم إذن مكتوب مسجّل الأول.
</p>

<p align="center">
  <img src="docs/assets/badges.svg" alt="Python 3.11+ · FastAPI · 747 tests passing · Version 0.5.0 · Arabic chat · Permission-gated scan">
</p>

<p align="center">
  🚧 <b>قيد الإنشاء · لسه بيتم إنشاؤه</b> 🚧<br>
  🚧 <b>Under Construction · Work in Progress</b> 🚧<br>
  <i>المشروع لسه بيتبني، والمزايا والكلام والنشر ممكن يتغيروا.</i><br>
  <i>This project is still being built. Features, wording, and deployment may change.</i>
</p>

<p align="center">
  <a href="README.en.md">🇬🇧 English version (النسخة الإنجليزية)</a>
</p>

<p align="center">
  <a href="#-إيه-اللي-بيعمله-vax">✨ إيه اللي بيعمله؟</a> ·
  <a href="#-شكل-الواجهة">📱 شكل الواجهة</a> ·
  <a href="#-الأنظمة-السبعة">🧩 الأنظمة السبعة</a> ·
  <a href="#-إزاي-بيشتغل">⚙️ إزاي بيشتغل؟</a> ·
  <a href="#-شغّله-عندك">🚀 شغّله عندك</a> ·
  <a href="#-بنية-المشروع">🗂️ بنية المشروع</a> ·
  <a href="#-الوثائق">📚 الوثائق</a> ·
  <a href="#-قريباً--coming-soon">🔜 قريباً</a> ·
  <a href="#️-خارطة-الطريق--roadmap">🗺️ خارطة الطريق</a> ·
  <a href="#implemented">✅ المنفّذ فعلاً</a> ·
  <a href="#api-quick-start">🔌 API</a> ·
  <a href="#deployment-notes">☁️ النشر</a>
</p>

> [!IMPORTANT]
> **وش بسيط، وقوة في الكواليس.** اللي بتشوفه شات واحد وخانة كتابة وزر «ابعت» —
> وكل الأنظمة والفحص والموافقات شغالة ورا الشاشة، وتظهر بس لما تطلبها.

---

## ✨ إيه اللي بيعمله VAX؟

| | الميزة | التفاصيل |
|---|---|---|
| 💬 | **شات عام** | كلّمه زي ما بتكلّم أي ذكاء اصطناعي، في أي موضوع، وبيفتكر محادثاتك |
| 🔍 | **فحص من الشات نفسه** | «افحص النظام» · «افحص مختبر تدريب» · «افحص اسم-الموقع» |
| 📊 | **تقرير عربي بدرجة** | هيدرز أمان، DNS، SPF، DMARC، كوكيز، تحويلات — مرتبة بالخطورة |
| ✍️ | **إذن مكتوب قبل أي فحص حقيقي** | من غير إذن مسجّل للهدف نفسه بيرفض، ومش بيمثّل ولا بيعمل فحص بديل |
| 🛑 | **موافقة بشرية** | أي خطوة خطيرة لازم موافقتك، وبتتنفّذ مرة واحدة بس |
| 🔐 | **خزنة مشفّرة** | مفاتيحك مشفّرة على الخادم، وقيمها عمرها ما بتظهر في أي رد |
| 🧠 | **ذاكرة وأدوات ووكلاء** | ذاكرة طويلة المدى، سجل أدوات بصلاحيات، وتوزيع مهام على وكلاء متخصصين |
| 📱 | **بيشتغل على الموبايل** | واجهة عربية متجاوبة، قابلة للتثبيت كتطبيق ويب |

## 📱 شكل الواجهة

<p align="center">
  <img src="docs/assets/chat-preview.svg" alt="تصميم توضيحي لواجهة شات VAX على الموبايل" width="300">
  &nbsp;&nbsp;
  <img src="web/icon.svg" alt="شعار VAX — وش روبوت بعينين حمر متوهجين" width="220">
</p>

<p align="center"><i>على الشمال تصميم توضيحي لشاشة الشات، وعلى اليمين شعار VAX.</i></p>

## 🧩 الأنظمة السبعة

<p align="center">
  <img src="docs/assets/systems.svg" alt="مخطط أنظمة VAX السبعة ورا شاشة شات واحدة" width="100%">
</p>

| النظام | بيعمل إيه |
|---|---|
| 🕶️ التخفي | يخفي الأسرار والبيانات الحساسة من أي نص |
| 📡 الرادار | يرصد صحة الخادم وقاعدة البيانات والمهام |
| ⚡ الرد السريع | يرد على الطلبات القصيرة فوراً |
| 🔒 التشفير | تشفير AES-256-GCM بمفاتيح لكل مستخدم |
| 🤖 VAX الرئيسي | يربط الأنظمة وينفّذ الأوامر المركّبة |
| ⏱️ التجربة | جلسة تجريبية بعدّاد وقفل تلقائي |
| 👀 عرض الكود | يعرض ملفات المشروع للقراءة بس، من غير لمس |

## ⚙️ إزاي بيشتغل؟

```text
        ┌─────────────────────────────────────────────┐
        │              💬  شات VAX  💬                │
        │        خانة كتابة واحدة · زر «ابعت»        │
        └──────────────────┬──────────────────────────┘
                           │
          ┌────────────────┼────────────────┐
          ▼                ▼                ▼
     سؤال عام          «افحص»           أمر مركّب
     رد ذكاء          فحص سلبي          الأنظمة السبعة
     اصطناعي          + تقرير عربي       + موافقة بشرية
                           │
                    إذن مكتوب مسجّل؟
                     لأ ──► رفض صريح
                     أيوه ─► فحص + تقرير
```

## 🚀 شغّله عندك

```bash
scripts/run-local.sh        # يشغّل الخادم محلياً
scripts/smoke.sh            # يتأكد إن الموقع صاحي وبيرد
scripts/check.sh            # اختبارات كاملة على قاعدة معزولة
scripts/doctor.sh           # إيه الناقص عشان يشتغل كامل؟
scripts/count.sh            # عدّ الملفات والسطور وأكبر ملف
```

وافتح `http://127.0.0.1:8000` من المتصفح أو الموبايل،
واكتب «افحص النظام» في الشات.

## 🗂️ بنية المشروع

```text
VAX
├── vax_api/        # المخ: حسابات، شات، وكلاء، أدوات، خزنة، فحص
├── web/            # الوش: شات عربي بسيط + لوجو وخلفية
├── database/       # ترحيلات SQL مرقّمة
├── docs/           # وثائق عربية وإنجليزية + صور الواجهة
│   └── assets/     # بانر وشارات ومخططات المشروع
├── scripts/        # تشغيل واختبار وتشخيص وعدّ
├── mobile/         # عميل موبايل Dart
├── systems/        # أجزاء الأنظمة بلغات تانية
├── deploy/         # إعدادات نشر جاهزة
└── tests/          # 747 اختبار
```

## 📚 الوثائق

| الوثيقة | فيها إيه |
|---|---|
| [docs/VAX.md](docs/VAX.md) | النظام الرئيسي وربط الأنظمة |
| [docs/API.md](docs/API.md) | مرجع نقاط الـ API |
| [docs/SCAN_MODES.md](docs/SCAN_MODES.md) | وضع التدريب ووضع الفحص الحقيقي والإذن المكتوب |
| [docs/DEPLOY_AR.md](docs/DEPLOY_AR.md) | دليل النشر بالعربي خطوة خطوة |
| [docs/STEALTH.md](docs/STEALTH.md) · [docs/RADAR.md](docs/RADAR.md) · [docs/CRYPTO.md](docs/CRYPTO.md) | التخفي والرادار والتشفير |
| [docs/QUICK_REPLY.md](docs/QUICK_REPLY.md) · [docs/TRIAL.md](docs/TRIAL.md) · [docs/CODEVIEW.md](docs/CODEVIEW.md) | الرد السريع والتجربة وعرض الكود |
| [docs/TRAINING_LABS_REPORT.md](docs/TRAINING_LABS_REPORT.md) | نتائج مختبرات التدريب بالتفصيل |
| [docs/SECURITY_BASELINE.md](docs/SECURITY_BASELINE.md) | أساسيات الأمان |

## 🛡️ الأمان والخصوصية

- 🔑 **مفيش أسرار في الكود** — كل المفاتيح في بيئة الخادم الخاصة بس.
- 🚫 **مفيش فحص من غير إذن** — الفحص الحقيقي مربوط بإذن مكتوب مسجّل للهدف نفسه.
- 👤 **الإنسان هو المتحكم** — الخطوات الخطيرة بموافقة بشرية وبتتنفّذ مرة واحدة.
- 🧾 **سجل تدقيق** — كل فعل حساس متسجّل، من غير قيم سرية.
- 🧪 **تدريب منفصل عن الحقيقي** — نتائج مختبر التدريب متعلمة بوضوح إنها تدريب.

## 🔜 قريباً · Coming Soon

> [!NOTE]
> **لسه بنكمّل.** اللي تحت ده اتجاه الشغل الجاي، مش وعد بموعد —
> الأولويات ممكن تتغيّر، وكل خطوة بتتنشر بس بعد ما تتختبر.

اللي بنجهّزه للمراحل الجاية:

- 📧 **تفعيل الإيميل فعلياً** — تأكيد الحساب واسترجاع كلمة السر بإرسال حقيقي بعد ربط مزوّد إيميل.
- ☁️ **إعدادات إنتاج كاملة** — مفاتيح الخادم والخزنة ومزوّد الذكاء الاصطناعي في بيئة النشر، ومراجعة أمان قبل الفتح العام.
- 📱 **تجربة موبايل أكمل** — تطوير عميل الموبايل وتجربته على أجهزة حقيقية.
- 🔌 **تكاملات أوسع بحذر** — خدمات خارجية جديدة بس بموافقة بشرية وقوائم سماح واضحة.
- 🌍 **توثيق وتجربة أوضح** — شرح أبسط بالعربي والإنجليزي لكل نظام وكل خطوة.

### 📈 حالة التقدّم

```text
الأساس والشات والأنظمة السبعة   ████████████████████  شغّال ومختبَر ✅
الفحص بالإذن المكتوب           ████████████████████  شغّال ومختبَر ✅
النشر والإعدادات الكاملة       ██████████░░░░░░░░░░  بيتم تجهيزه 🚧
الموبايل والتكاملات الأوسع     █████░░░░░░░░░░░░░░░  في الطريق 🔜
```

## 🗺️ خارطة الطريق · Roadmap

| المرحلة | الحالة | فيها إيه |
|---|---|---|
| **1 — الأساس** | ✅ تم | حسابات، شات، ذاكرة، أدوات، خزنة مشفّرة، موافقات بشرية |
| **2 — الأنظمة السبعة** | ✅ تم | التخفي، الرادار، الرد السريع، التشفير، VAX الرئيسي، التجربة، عرض الكود |
| **3 — الشات والفحص** | ✅ تم | واجهة شات بسيطة، فحص سلبي من الشات، إذن مكتوب قبل أي فحص حقيقي |
| **4 — الإنتاج** | 🚧 شغّالين عليها | إعدادات نشر كاملة، إيميل فعلي، مراجعة أمان قبل الفتح العام |
| **5 — التوسّع** | 🔜 جاية | موبايل أكمل، تكاملات أوسع بموافقة بشرية، توثيق أبسط |

من غير مواعيد مؤكدة: كل مرحلة بتخلص لما تتختبر وتشتغل بجد، مش لما ييجي تاريخ معيّن.

### ⭐ تابع المشروع

لو عايز تشوف VAX وهو بيكمل:

- ⭐ دوس **Star** عشان تحفظ المشروع عندك وترجعله بسرعة.
- 👀 دوس **Watch** عشان توصلك إشعارات لما ينزل جديد.
- 💬 جرّب الشات، وقولنا رأيك — ملاحظاتك بتفرق في اللي جاي.

**استنّى اللي جاي… الشات البسيط ده وراه كتير لسه بيتبني.** 🤖🔴🟣

## 📌 لمحة سريعة

| | |
|---|---|
| **الاسم** | VAX |
| **الإصدار** | 0.5.0 |
| **اللغة الأساسية** | Python 3.11+ (FastAPI) + واجهة ويب عربية |
| **الأنظمة** | 7 أنظمة شغالة ورا شاشة شات واحدة |
| **الاختبارات** | 747 اختبار ناجح |
| **قاعدة البيانات** | SQLite للتطوير · PostgreSQL للإنتاج |
| **النشر** | Docker · Railway · Render |
| **الحالة** | 🚧 قيد الإنشاء · Under Construction / Work in Progress |

---

VAX is an in-development, human-controlled AI task platform. It is not yet a production autonomous agent and must not be used to perform sensitive external actions.

## Implemented
- FastAPI backend and responsive web workspace with account sign-in/registration, AI conversation, task history, approvals, agent directory, and VAX VAULT controls.
- Installable progressive web app shell for Android and desktop browsers.
- OpenAI-compatible server-side AI gateway for chat and task analysis.
- SQLite development persistence and PostgreSQL support through SQLAlchemy + psycopg.
- Account registration/login, scrypt password hashes, signed expiring bearer tokens, and per-user access isolation.
- Persistent per-user tasks, approvals, audit events, and chat conversation history.
- Database-backed worker queue with atomic task claiming, stale-job recovery, and a separate worker process.
- Three-stage model-backed VAX analysis pipeline (BRAIN, selected specialist, SHADOW) with persisted results.
- Per-user encrypted provider-key storage through VAX VAULT. Secret values are never returned by API responses.
- Docker images for web/API and worker, Railway configuration, and GitHub Actions tests.
- Login throttling, logout-all, session/device management, password reset and email verification (delivery needs a configured email provider).
- VAX VAULT rotation and revocation; revoked keys stop being used immediately.
- Tool Registry with per-tool permissions/risk; high-risk tools need human approval and run exactly once.
- Isolated sandbox for safe Python snippets, long-term per-user memory, and multi-agent dispatch with step tracking.
- Read-only browser agent: approved, allowlisted HTTPS pages only, returning title, description, headings, text, images, metadata and deduplicated internal/external links. See docs/API.md.
- Stronger worker queue: priorities, exponential retry backoff in the database, staged progress, cancellation, stale recovery.

## Local setup
Requires Python 3.11+.
1. Copy .env.example to .env.
2. Generate secrets:
   - Auth secret: python -c "import secrets; print(secrets.token_urlsafe(48))"
   - Fernet key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
3. Set VAX_AUTH_SECRET and VAX_VAULT_ENCRYPTION_KEY in the server environment.
4. For local development, use VAX_DATABASE_URL=sqlite:///./vax.db. For production, use a managed PostgreSQL URL and backups.
5. Install: pip install -e ".[dev]"
6. Set VAX_AI_PROVIDER=openai and configure either VAX_AI_API_KEY on the server or save a per-user provider key through /v1/vault/secrets.
7. Start the API: uvicorn vax_api.main:app --host 0.0.0.0 --port 8000
8. Start the worker in a second process: python -m vax_api.worker
9. Open / for the workspace, /docs for API documentation, and /ready for database readiness.

## API quick start
- POST /v1/auth/register with email and a password of at least 12 characters.
- POST /v1/auth/login to obtain a bearer token.
- Use Authorization: Bearer <token> for /v1/tasks, /v1/approvals, /v1/vault/secrets, /v1/chat, and /v1/conversations.
- POST /v1/tasks/{task_id}/run schedules an approved task for the background worker. The worker performs analysis only.
- POST /v1/chat accepts the latest user message and an optional conversation_id. Chat history is persisted per user.
- GET /v1/conversations lists saved chats; GET /v1/conversations/{id}/messages reads one; DELETE removes one.
- POST /v1/vault/secrets stores an encrypted provider key; GET lists metadata only; DELETE removes it.
- Full endpoint reference: docs/API.md (also /docs in the running app).
- Browser agent: set VAX_INTEGRATION_ALLOWED_HOSTS, then POST /v1/browser/fetch creates an approval; approve and execute once.

## Deployment notes
Deploy the web/API service with railway.json and Dockerfile. Create a second Railway service from the same repository/branch and select railway.worker.json (Dockerfile.worker). Both services must share the same VAX_DATABASE_URL and private secrets. Keep a persistent volume if using SQLite; PostgreSQL is recommended for multiple services.

## Security and remaining work
Registration is currently open. Before public launch, add email verification, registration throttling, login rate limits, password reset, token revocation, stronger session controls, CSRF protections for browser sessions, and abuse monitoring. Store VAX_AUTH_SECRET, VAX_AI_API_KEY, database credentials, and VAX_VAULT_ENCRYPTION_KEY only in the server's private environment. Back up PostgreSQL and use persistent storage if running SQLite.

The worker pipeline is model-backed but has no external tools, autonomous browser, isolated command executor, payment/messaging integrations, or native Android/iOS application. Approval records are consent records only and do not authorize any actual operation by a worker. The initial text classifier is not a security boundary. Do not expose this service publicly with sensitive privileges until the remaining controls and a security review are complete.

## Browser agent and outbound integrations (operations)

Outbound fetching is off until the owner allowlists hosts. Nothing is
fetched without a human approval, and an approved fetch runs exactly once.

```bash
# Exact hosts and/or subdomain wildcards, comma separated. A wildcard
# covers subdomains at any depth, never the apex itself.
VAX_INTEGRATION_ALLOWED_HOSTS=example.com,*.docs.example.org
VAX_INTEGRATION_TIMEOUT_SECONDS=10
VAX_INTEGRATION_MAX_RESPONSE_BYTES=262144
```

Rules enforced on every outbound request (`vax_api/services/integrations.py`):

- HTTPS only, port 443 only, no embedded credentials, no redirects followed.
- The host must be allowlisted and resolve **only** to public addresses.
  Private, loopback, link-local (including the cloud metadata address),
  CGNAT `100.64.0.0/10`, documentation/benchmark ranges, IPv4-mapped IPv6,
  6to4, Teredo and NAT64 forms are all refused, as are `localhost`,
  `.local`/`.internal` names and malformed host labels. One non-public DNS
  answer refuses the whole request (DNS-rebinding defence).
- Response size and time are hard-capped; a declared `Content-Length`
  above the cap is refused before the body is read.
- Only safe response headers are surfaced (`content-type`, `etag`, …);
  `Set-Cookie` and friends never reach API responses or logs.

Endpoints:

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /v1/browser/policy` | yes | Limits and allowlist **count** (host names stay private) |
| `POST /v1/browser/validate` | yes | Pre-flight a URL: shape + allowlist + SSRF, no fetch, no approval |
| `POST /v1/browser/fetch` | yes | Creates a pending approval, returns 403 with its id |
| `POST /v1/approvals/{id}/execute` | yes | After approval, fetches exactly once |

Extraction is a pure HTML parse: scripts never run, forms are counted but
never submitted, `<base href>` is honoured, duplicate links keep the first
anchor text, and non-HTML responses return bounded plain text with the
same result shape (`is_html: false`).

## Health, metrics, tools and sandbox endpoints

| Endpoint | Auth | Notes |
|---|---|---|
| `GET /health`, `GET /health/live` | no | Liveness only; never touches the database |
| `GET /ready`, `GET /health/ready` | no | Real `SELECT 1` + latency; **503** when the database is down |
| `GET /v1/metrics` | yes | Runtime, workspace totals, error rate, tool/sandbox/integration summaries |
| `GET /v1/tools?q=&category=&risk=&requires_approval=` | yes | Filtered registry plus summary counts |
| `GET /v1/tools/summary`, `GET /v1/tools/{name}` | yes | Counts only / one tool's public contract |
| `POST /v1/tools/{name}/run` | yes | Safe tools run now; high-risk tools create an approval |
| `GET /v1/sandbox/limits` | yes | The enforced sandbox bounds, for honest UI copy |
| `POST /v1/sandbox/check` | yes | Syntax-only pre-flight; names blocked imports, executes nothing |
| `POST /v1/sandbox/run` | yes | Restricted interpreter: no imports, files or network |

`/ready` also reports configuration as booleans/counts only (auth secret
set, AI provider chosen, vault key set, allowlist size, email provider
chosen). Missing optional configuration appears under `degraded` without
failing readiness. Secret values and allowlisted host names are never
included in health, metrics, policy or audit output; tool audits record
argument **keys**, never values.

Point orchestrator liveness probes at `/health` and readiness/load-balancer
checks at `/ready`. Do not use `/ready` for liveness: a database outage
would restart healthy processes instead of just pausing traffic.

## Troubleshooting

| Symptom | Likely cause | Check |
|---|---|---|
| Browser panel says reading is switched off | Empty allowlist | Set `VAX_INTEGRATION_ALLOWED_HOSTS`, restart, `GET /v1/browser/policy` |
| `host is not allowlisted` | Host (or its apex) not listed | Wildcards never cover the apex; list it explicitly |
| `host resolves to a non-public address` | DNS returns private/CGNAT/metadata address | Fix the host's DNS; this refusal is intentional |
| `redirects are not followed` | Page answers 3xx | Allowlist and request the final HTTPS URL directly |
| `response exceeds size limit` | Page larger than the cap | Raise `VAX_INTEGRATION_MAX_RESPONSE_BYTES` deliberately |
| `/ready` returns 503 | Database unreachable | `database_latency_ms`, `VAX_DATABASE_URL`, provider status |
| `/ready` lists `degraded` items | Optional config missing | Set the named provider/key; API still serves other features |
| Tool run returns 403 | High-risk tool | Approve it in Approvals, then execute exactly once |
| Sandbox refuses code | Import/file/network attempt or limits | `POST /v1/sandbox/check` explains before running |

## Verification

```bash
python -m pytest tests/test_browser_worker.py tests/test_security_perf.py   tests/test_approvals_integrations.py -q
node --check web/service-worker.js
curl -s localhost:8000/health
curl -s localhost:8000/ready
```

The browser/integration tests use mocked transports and resolvers; no test
makes a real external connection.

---

<p align="center">
  <img src="web/icon.svg" alt="شعار VAX" width="72" height="72"><br>
  <b>VAX</b> — كلّمه، يردّ، ويفحص من الشات نفسه 🤖🔴🟣
</p>
