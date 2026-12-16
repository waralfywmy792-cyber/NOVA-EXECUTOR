/// Pure-Dart client for the NOVA EXECUTOR API.
///
/// No Flutter dependency here, so this file can be unit-tested with plain
/// `dart test` as well as from the Flutter app.  The access token is kept
/// in memory only; nothing secret is written to disk by this client.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';

class NovaApiException implements Exception {
  NovaApiException(this.statusCode, this.message);
  final int statusCode;
  final String message;
  @override
  String toString() => 'NovaApiException($statusCode): $message';
}

/// Validates a user-entered server address.  HTTPS is required except for
/// loopback development addresses, mirroring the server-side policy.
Uri parseServerUrl(String raw) {
  final trimmed = raw.trim();
  if (trimmed.isEmpty) {
    throw const FormatException('عنوان الخادم فاضي');
  }
  final uri = Uri.tryParse(trimmed);
  if (uri == null || uri.host.isEmpty) {
    throw const FormatException('عنوان خادم غير صالح');
  }
  final loopback = uri.host == 'localhost' ||
      uri.host == '127.0.0.1' ||
      uri.host == '::1' ||
      uri.host == '10.0.2.2'; // Android emulator host loopback
  if (uri.scheme != 'https' && !(uri.scheme == 'http' && loopback)) {
    throw const FormatException('لازم HTTPS، ما عدا عناوين التطوير المحلية');
  }
  if (uri.userInfo.isNotEmpty) {
    throw const FormatException('ممنوع بيانات دخول جوه الرابط');
  }
  return uri.replace(path: '', query: null, fragment: null);
}

class NovaClient {
  NovaClient(this.baseUrl, {HttpClient? httpClient})
      : _http = httpClient ?? HttpClient();

  final Uri baseUrl;
  final HttpClient _http;
  String? _accessToken;

  bool get isLoggedIn => _accessToken != null;

  void logout() => _accessToken = null;

  Future<Map<String, dynamic>> _request(
    String method,
    String path, {
    Map<String, dynamic>? body,
    bool authenticated = true,
  }) async {
    final uri = baseUrl.resolve(path);
    final request = await _http.openUrl(method, uri);
    request.headers.contentType = ContentType.json;
    if (authenticated && _accessToken != null) {
      request.headers.set('Authorization', 'Bearer $_accessToken');
    }
    if (body != null) {
      request.write(jsonEncode(body));
    }
    final response =
        await request.close().timeout(const Duration(seconds: 20));
    final text = await response.transform(utf8.decoder).join();
    Map<String, dynamic> decoded = {};
    if (text.isNotEmpty) {
      final parsed = jsonDecode(text);
      if (parsed is Map<String, dynamic>) decoded = parsed;
    }
    if (response.statusCode >= 400) {
      final detail = decoded['detail']?.toString() ?? 'طلب فشل';
      throw NovaApiException(response.statusCode, detail);
    }
    return decoded;
  }

  Future<Map<String, dynamic>> health() =>
      _request('GET', '/health', authenticated: false);

  Future<void> register(String email, String password) async {
    final result = await _request('POST', '/v1/auth/register',
        body: {'email': email, 'password': password}, authenticated: false);
    _accessToken = result['access_token']?.toString();
  }

  Future<void> login(String email, String password) async {
    final result = await _request('POST', '/v1/auth/login',
        body: {'email': email, 'password': password}, authenticated: false);
    _accessToken = result['access_token']?.toString();
  }

  /// VORX: the seven specialised systems and their status.
  Future<Map<String, dynamic>> vorxSystems() =>
      _request('GET', '/v1/vorx/systems');

  Future<Map<String, dynamic>> vorxStats() =>
      _request('GET', '/v1/vorx/stats');

  /// Radar: health score, queue and alerts for the signed-in user.
  Future<Map<String, dynamic>> radarStatus() =>
      _request('GET', '/v1/radar/status');

  Future<Map<String, dynamic>> radarScan() =>
      _request('POST', '/v1/radar/scan');

  /// Quick reply: instant intent reply, or needs_ai for real questions.
  Future<Map<String, dynamic>> quickReply(String text) =>
      _request('POST', '/v1/quickreply/reply', body: {'text': text});

  void close() => _http.close(force: true);
}

/// Arabic one-line summary of a radar status payload, for the home screen.
String radarSummaryAr(Map<String, dynamic> status) {
  final score = status['health_score'];
  final summary = status['summary_ar']?.toString() ?? '';
  if (score == null) return summary;
  return 'درجة الصحة $score/100 — $summary';
}
