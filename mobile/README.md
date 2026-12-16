# NOVA EXECUTOR — Mobile (Dart/Flutter)

هيكل تطبيق موبايل حقيقي يتصل بواجهات NOVA API:

- تسجيل حساب وتسجيل دخول (`/v1/auth/register`, `/v1/auth/login`)
- حالة أنظمة VORX السبعة (`/v1/vorx/systems`, `/v1/vorx/stats`)
- حالة ومسح الرادار (`/v1/radar/status`, `/v1/radar/scan`)
- الرد السريع (`/v1/quickreply/reply`)

## الأمان

- مفيش أي سر مضمّن في التطبيق. عنوان الخادم يدخله المستخدم،
  ولازم HTTPS ما عدا عناوين التطوير المحلية (`10.0.2.2` للمحاكي).
- توكن الدخول في الذاكرة بس طول الجلسة، مش بيتحفظ على الجهاز.

## التشغيل (على جهاز فيه Flutter)

```bash
cd mobile
flutter pub get
flutter test
flutter run --dart-define=NOVA_SERVER=https://your-server.example.com
```

## صراحة عن البناء هنا

بيئة التطوير الحالية **مفيهاش Dart ولا Flutter**، فالتطبيق ده
مكتوب وموثق باختباراته، لكنه **مش مبني ولا مختبر هنا**، ومفيش
ادعاء غير كده. عميل الـ API نفسه (`lib/nova_client.dart`) Dart خالص
من غير اعتماد على Flutter عشان يتختبر لوحده أول ما الأدوات تتوفر.
