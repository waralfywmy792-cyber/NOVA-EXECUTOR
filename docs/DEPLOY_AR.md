# نشر NOVA EXECUTOR على سيرفر تجريبي — دليل عربي خطوة بخطوة

الهدف: تفتح التطبيق من موبايلك برابط حقيقي، تسجل دخولك، وتكلمه في
الشات: «افحص» فيفحص ويرد عليك. المشروع جاهز للنشر، لكن النشر الفعلي
محتاج **حساب استضافة باسمك** (Railway أو Render أو أي VPS) لأن الرابط
والفاتورة لازم يكونوا على حسابك. مفيش أي سر مكتوب في المشروع؛ كل
المفاتيح بتتحط في إعدادات الاستضافة بس.

## إيه اللي هيتنشر؟

ثلاث خدمات من نفس المشروع:

| الخدمة | شغلها | الملف |
|---|---|---|
| api | الموقع والشات وواجهة البرمجة | `Dockerfile` |
| worker | تنفيذ المهام في الخلفية | `Dockerfile.worker` |
| db | قاعدة PostgreSQL | خدمة جاهزة من الاستضافة |

## متغيرات البيئة

| المتغير | لازم؟ | معناه |
|---|---|---|
| `NOVA_ENVIRONMENT` | أيوه | `production` |
| `NOVA_DATABASE_URL` | أيوه | رابط PostgreSQL من الاستضافة (بيتولد لوحده غالباً) |
| `NOVA_AUTH_SECRET` | أيوه | سر توقيع الدخول، قيمة عشوائية طويلة |
| `NOVA_VAULT_ENCRYPTION_KEY` | للخزنة | مفتاح Fernet لتشفير مفاتيحك |
| `NOVA_VORX_SECRET_KEY` | مستحسن | مفتاح VORX الداخلي، مبيتقالش أبداً في الشات |
| `NOVA_AI_PROVIDER` | للذكاء | `openai` أو `openai_compatible`، و`none` يعني من غير نموذج |
| `NOVA_AI_API_KEY` | مع الذكاء | مفتاح مزود الذكاء |
| `NOVA_AI_MODEL` | اختياري | اسم النموذج |
| `NOVA_INTEGRATION_ALLOWED_HOSTS` | للفحص الخارجي | مضيفين مسموحين مفصولين بفاصلة، فاضي يعني الجلب الخارجي مقفول |
| `NOVA_APP_BASE_URL` | مستحسن | رابط التطبيق نفسه بعد النشر |
| `NOVA_EMAIL_PROVIDER` + `NOVA_EMAIL_API_KEY` + `NOVA_EMAIL_FROM` | للبريد | استعادة كلمة السر وتأكيد البريد |

توليد القيم محلياً (متشاركهاش في شات أبداً، حطها في الاستضافة بس):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # NOVA_AUTH_SECRET
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"  # NOVA_VAULT_ENCRYPTION_KEY
```

## الطريقة الأولى: Railway (الأسرع للتجربة)

1. اعمل حساب على railway.app واربطه بحساب GitHub بتاعك.
2. New Project ← Deploy from GitHub repo ← اختر `NOVA-EXECUTOR`
   وفرع `nova-foundation`. هيتبني من `Dockerfile` لوحده
   (إعداداته في `railway.json`، وفحص الصحة على `/ready`).
3. في نفس المشروع: New ← Database ← PostgreSQL.
4. افتح خدمة api ← Variables وحط المتغيرات اللي فوق.
   `NOVA_DATABASE_URL` اربطه بمتغير قاعدة البيانات `DATABASE_URL`
   من قائمة الربط في Railway.
5. New ← GitHub Repo مرة تانية لنفس المشروع عشان خدمة worker،
   وفي إعداداتها خلي Dockerfile Path هو `Dockerfile.worker`
   (أو استخدم `railway.worker.json`)، وحط نفس المتغيرات.
6. خدمة api ← Settings ← Networking ← Generate Domain.
   ده الرابط اللي هتفتحه من الموبايل.
7. حط الرابط في `NOVA_APP_BASE_URL` وأعد النشر.

## الطريقة الثانية: Render

1. اعمل حساب على render.com واربط GitHub.
2. New ← Blueprint واختر المشروع؛ ملف `render.yaml` هيعمل
   api وworker وقاعدة البيانات، وهيطلب منك القيم السرية وقتها.
3. بعد ما يخلص، رابط خدمة `nova-executor-api` هو رابطك.
   ملحوظة: خطة worker وقاعدة البيانات المدفوعة ممكن تكلف؛
   راجع الأسعار قبل التأكيد.

## الطريقة الثالثة: سيرفر خاص VPS بـ Docker

```bash
git clone <رابط المشروع> && cd NOVA-EXECUTOR && git checkout nova-foundation
cp .env.example .env   # املأ القيم الحقيقية هنا بس، الملف ده مبيترفعش
docker compose -f deploy/docker-compose.yml up -d --build
```

الواجهة هتسمع على `127.0.0.1:8000` بس؛ حط قدامها HTTPS
(مثلاً Caddy أو nginx بشهادة) قبل ما تفتحها للعالم،
وخلي `NOVA_BIND` و`NOVA_PORT` حسب إعداداتك.

## التأكد إن النشر شغال

```bash
scripts/smoke.sh https://رابط-تطبيقك
```

لازم تشوف `status: ok` و`status: ready` وقاعدة بيانات متصلة.
`/ready` بيوري إيه مضبوط وإيه ناقص كأسماء بس، من غير أي قيم سرية.
لو `degraded` فيها `ai_provider_not_configured` فالشات هيرد بأدواته
وأنظمته، بس الأسئلة العامة محتاجة مفتاح ذكاء.

## افتحه من موبايلك

1. افتح الرابط في متصفح الموبايل (Chrome).
2. سجل حساب جديد ببريدك وكلمة سر قوية، وسجل دخولك.
3. من قائمة المتصفح اختر «إضافة إلى الشاشة الرئيسية» عشان يبقى
   عندك أيقونة تطبيق.
4. اكتب في الشات: «افحص النظام وقولي حالته» — هيشغل VORX
   والرادار لوحده ويرد عليك. و«افحص شركة مختبر التدريب» للتجربة
   المحلية الآمنة.

## حدود لازم تعرفها

- الفحص الخارجي (جلب صفحات بره) مقفول لحد ما تحط مضيفين في
  `NOVA_INTEGRATION_ALLOWED_HOSTS`، وكل جلب بيحتاج موافقتك.
  متفحصش أي موقع من غير إذن صاحبه أو نطاق تعليمي مصرح.
- من غير مفتاح ذكاء، مفيش ردود نموذج عامة، والتطبيق بيقول كده
  بصراحة بدل ما يألف.
- النسخ الاحتياطي لقاعدة البيانات مسؤوليتك على الاستضافة؛
  فعّل النسخ التلقائي من إعداداتها.
