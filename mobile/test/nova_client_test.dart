/// Unit tests for the pure-Dart NOVA client helpers.
/// Training-lab addresses only; no network calls in these tests.
/// Run with: flutter test  (or dart test for the pure-Dart parts)
import 'package:flutter_test/flutter_test.dart';
import 'package:nova_executor_mobile/nova_client.dart';

void main() {
  group('parseServerUrl', () {
    test('accepts https production address', () {
      expect(parseServerUrl('https://nova.example.com').host,
          'nova.example.com');
    });

    test('accepts emulator loopback http for development', () {
      expect(parseServerUrl('http://10.0.2.2:8000').port, 8000);
    });

    test('rejects plain http to a public host', () {
      expect(() => parseServerUrl('http://nova.example.com'),
          throwsFormatException);
    });

    test('rejects credentials inside the url', () {
      expect(() => parseServerUrl('https://user:pass@nova.example.com'),
          throwsFormatException);
    });

    test('rejects empty address', () {
      expect(() => parseServerUrl('  '), throwsFormatException);
    });
  });

  group('radarSummaryAr', () {
    test('formats score and Arabic summary', () {
      expect(
        radarSummaryAr({'health_score': 100, 'summary_ar': 'الرادار مطمئن'}),
        'درجة الصحة 100/100 — الرادار مطمئن',
      );
    });

    test('falls back to summary without score', () {
      expect(radarSummaryAr({'summary_ar': 'مفيش بيانات'}), 'مفيش بيانات');
    });
  });
}
