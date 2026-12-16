/// NOVA EXECUTOR mobile app (Flutter).
///
/// Screens: server address + login/register, then tabs for VORX systems,
/// radar status and quick reply.  All data comes from the NOVA API; the
/// app bundles no secrets and stores no token on disk.
library;

import 'package:flutter/material.dart';

import 'nova_client.dart';

void main() => runApp(const NovaApp());

class NovaApp extends StatelessWidget {
  const NovaApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'NOVA EXECUTOR',
      theme: ThemeData.dark(useMaterial3: true).copyWith(
        colorScheme: ColorScheme.fromSeed(
          seedColor: const Color(0xFF7C3AED),
          brightness: Brightness.dark,
        ),
      ),
      home: const LoginScreen(),
    );
  }
}

class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key});
  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final _server = TextEditingController(text: 'http://10.0.2.2:8000');
  final _email = TextEditingController();
  final _password = TextEditingController();
  String? _error;
  bool _busy = false;

  Future<void> _submit(bool register) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final client = NovaClient(parseServerUrl(_server.text));
      if (register) {
        await client.register(_email.text.trim(), _password.text);
      } else {
        await client.login(_email.text.trim(), _password.text);
      }
      if (!mounted) return;
      await Navigator.of(context).pushReplacement(
        MaterialPageRoute(builder: (_) => HomeScreen(client: client)),
      );
    } catch (e) {
      setState(() => _error = e.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('NOVA EXECUTOR')),
      body: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            TextField(
              controller: _server,
              decoration: const InputDecoration(labelText: 'عنوان الخادم'),
              keyboardType: TextInputType.url,
            ),
            TextField(
              controller: _email,
              decoration: const InputDecoration(labelText: 'البريد'),
              keyboardType: TextInputType.emailAddress,
            ),
            TextField(
              controller: _password,
              decoration: const InputDecoration(labelText: 'كلمة السر'),
              obscureText: true,
            ),
            const SizedBox(height: 16),
            if (_error != null)
              Text(_error!, style: const TextStyle(color: Colors.redAccent)),
            FilledButton(
              onPressed: _busy ? null : () => _submit(false),
              child: const Text('تسجيل دخول'),
            ),
            OutlinedButton(
              onPressed: _busy ? null : () => _submit(true),
              child: const Text('حساب جديد'),
            ),
          ],
        ),
      ),
    );
  }
}

class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key, required this.client});
  final NovaClient client;
  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> {
  int _tab = 0;
  String _vorxText = '…';
  String _radarText = '…';
  final _quickInput = TextEditingController();
  String _quickText = '';

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final systems = await widget.client.vorxSystems();
      final radar = await widget.client.radarStatus();
      setState(() {
        _vorxText = systems.toString();
        _radarText = radarSummaryAr(radar);
      });
    } catch (e) {
      setState(() => _vorxText = 'خطأ: $e');
    }
  }

  Future<void> _sendQuick() async {
    final result = await widget.client.quickReply(_quickInput.text);
    setState(() {
      _quickText = result['needs_ai'] == true
          ? 'ده سؤال محتاج ذكاء اصطناعي، مش رد سريع.'
          : (result['reply']?.toString() ?? '');
    });
  }

  @override
  Widget build(BuildContext context) {
    final pages = [
      SingleChildScrollView(
          padding: const EdgeInsets.all(16), child: Text(_vorxText)),
      Padding(
        padding: const EdgeInsets.all(16),
        child: Column(children: [
          Text(_radarText, style: Theme.of(context).textTheme.titleLarge),
          FilledButton(onPressed: _load, child: const Text('مسح رادار')),
        ]),
      ),
      Padding(
        padding: const EdgeInsets.all(16),
        child: Column(children: [
          TextField(
            controller: _quickInput,
            decoration: const InputDecoration(labelText: 'اكتب رسالة'),
          ),
          FilledButton(onPressed: _sendQuick, child: const Text('ابعت')),
          Text(_quickText),
        ]),
      ),
    ];
    return Scaffold(
      appBar: AppBar(title: const Text('NOVA EXECUTOR')),
      body: pages[_tab],
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tab,
        onDestinationSelected: (i) => setState(() => _tab = i),
        destinations: const [
          NavigationDestination(icon: Icon(Icons.hub), label: 'VORX'),
          NavigationDestination(icon: Icon(Icons.radar), label: 'الرادار'),
          NavigationDestination(icon: Icon(Icons.bolt), label: 'رد سريع'),
        ],
      ),
    );
  }
}
