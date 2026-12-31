import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

/// ArtForge Flutter GUI（最小可运行版）
///
/// 后端是项目现有的 PWA API（pwa/api.py），本 app 不直接生图：
///   GET  /api/characters            人物 + mode 列表
///   POST /api/heroine               提交生成任务（HeroineRequest）
///   GET  /api/heroine/task/{id}     轮询任务状态/进度/结果
///   GET  /api/heroine/file/{id}/{i} 取生成图片
///   POST /api/login                 仅校验账号密码（不发 token）
///
/// 鉴权：服务端 .env 设了 PWA_USERNAME / PWA_PASSWORD 时，
/// /api/*（/api/health、/api/login 除外）走 HTTP Basic Auth，
/// 每个请求都要带 Authorization: Basic base64(user:pass)。
/// 账号密码在界面里手填、只保存在内存，绝不硬编码进代码。
void main() => runApp(const ArtForgeApp());

class ArtForgeApp extends StatelessWidget {
  const ArtForgeApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'ArtForge',
      theme: ThemeData(
        colorScheme: ColorScheme.fromSeed(seedColor: Colors.deepOrange),
        useMaterial3: true,
      ),
      home: const HomePage(),
    );
  }
}

/// /api/characters 返回的人物条目：
/// {"name": ..., "label": ..., "status": ..., "output_dirs": {mode: 相对路径}}
class CharacterInfo {
  const CharacterInfo({
    required this.name,
    required this.label,
    required this.status,
    required this.outputDirs,
  });

  final String name;
  final String label;
  final String status;
  final Map<String, String> outputDirs;

  factory CharacterInfo.fromJson(Map<String, dynamic> json) {
    final dirs = <String, String>{};
    final raw = json['output_dirs'];
    if (raw is Map) {
      raw.forEach((k, v) => dirs['$k'] = '$v');
    }
    final name = '${json['name'] ?? ''}';
    return CharacterInfo(
      name: name,
      label: '${json['label'] ?? name}',
      status: '${json['status'] ?? ''}',
      outputDirs: dirs,
    );
  }

  String get display =>
      label == name ? name : '$label ($name)';
}

/// 接口拉不到时（PWA 没启动 / 401 / 网络不通）的内置默认列表，
/// 与后端 character_resolver 的常用人物、HEROINE_MODES 对齐。
const List<CharacterInfo> kFallbackCharacters = [
  CharacterInfo(name: 'heroine', label: 'heroine', status: 'default', outputDirs: {}),
  CharacterInfo(name: 'male', label: 'male', status: 'default', outputDirs: {}),
  CharacterInfo(name: 'none', label: 'none（不锁人物）', status: 'none', outputDirs: {}),
];
const List<String> kFallbackModes = ['daily', 'painting', 'pose', 'portrait'];

class HomePage extends StatefulWidget {
  const HomePage({super.key});

  @override
  State<HomePage> createState() => _HomePageState();
}

class _HomePageState extends State<HomePage> {
  // 默认本机 PWA；Android 模拟器里宿主机是 10.0.2.2，
  // 即改成 http://10.0.2.2:8000；真机填电脑局域网 IP。
  final _apiCtrl = TextEditingController(text: 'http://127.0.0.1:8000');
  final _userCtrl = TextEditingController();
  final _passCtrl = TextEditingController();
  final _sceneCtrl = TextEditingController();
  final _outfitCtrl = TextEditingController();
  final _categoryCtrl = TextEditingController();
  final _templateCtrl = TextEditingController(text: 'auto');

  List<CharacterInfo> _characters = kFallbackCharacters;
  List<String> _modes = kFallbackModes;
  String _character = 'heroine';
  String _mode = 'daily';
  String _source = 'mix'; // life / preset / mix
  int _count = 4; // 后端钳制 1..12
  double _strength = 0.6;

  bool _loadingCharacters = false;
  bool _generating = false;
  bool _usingFallback = true;
  double _progress = 0;
  String _status = '未连接：先启动 PWA（python pwa\\start_pwa.py），再点刷新人物。';
  String _outputDir = '';
  String? _taskId;
  List<Map<String, dynamic>> _images = const [];
  final List<String> _log = [];
  int _pollGeneration = 0; // 取消/新任务时让旧轮询失效

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _loadCharacters());
  }

  @override
  void dispose() {
    _pollGeneration++;
    for (final c in [
      _apiCtrl, _userCtrl, _passCtrl, _sceneCtrl,
      _outfitCtrl, _categoryCtrl, _templateCtrl,
    ]) {
      c.dispose();
    }
    super.dispose();
  }

  String get _base {
    var s = _apiCtrl.text.trim();
    while (s.endsWith('/')) {
      s = s.substring(0, s.length - 1);
    }
    return s.isEmpty ? 'http://127.0.0.1:8000' : s;
  }

  /// 填了账号密码才带 Basic 头；没填则不带（服务端未设鉴权时可用）。
  Map<String, String> _headers({bool json = false}) {
    final h = <String, String>{};
    if (json) h['Content-Type'] = 'application/json';
    final user = _userCtrl.text.trim();
    final pass = _passCtrl.text;
    if (user.isNotEmpty && pass.isNotEmpty) {
      h['Authorization'] =
          'Basic ${base64Encode(utf8.encode('$user:$pass'))}';
    }
    return h;
  }

  void _addLog(String msg) {
    if (!mounted) return;
    final now = TimeOfDay.now().format(context);
    setState(() => _log.insert(0, '[$now] $msg'));
  }

  String _authHint(int code) => code == 401
      ? '401 需要登录：服务端 .env 已设 PWA_USERNAME/PWA_PASSWORD，'
          '请在上方填入相同账号密码（/api/login 只校验、不发 token，'
          '之后每个请求都带 Basic 头）。'
      : 'HTTP $code';

  Future<void> _loadCharacters() async {
    setState(() => _loadingCharacters = true);
    try {
      final resp = await http
          .get(Uri.parse('$_base/api/characters'), headers: _headers())
          .timeout(const Duration(seconds: 10));
      if (resp.statusCode != 200) {
        throw Exception('${_authHint(resp.statusCode)} ${resp.body}');
      }
      final data = jsonDecode(utf8.decode(resp.bodyBytes));
      if (data is! Map<String, dynamic>) {
        throw const FormatException('返回不是 JSON 对象');
      }
      final chars = <CharacterInfo>[];
      final rawChars = data['characters'];
      if (rawChars is List) {
        for (final e in rawChars) {
          if (e is Map<String, dynamic> && '${e['name'] ?? ''}'.isNotEmpty) {
            chars.add(CharacterInfo.fromJson(e));
          }
        }
      }
      final modes = <String>[];
      final rawModes = data['modes'];
      if (rawModes is List) {
        modes.addAll(rawModes.map((e) => '$e').where((e) => e.isNotEmpty));
      }
      if (chars.isEmpty) throw const FormatException('characters 为空');
      if (!mounted) return;
      setState(() {
        _characters = chars;
        _modes = modes.isEmpty ? kFallbackModes : modes;
        if (!_characters.any((c) => c.name == _character)) {
          _character = _characters.first.name;
        }
        if (!_modes.contains(_mode)) _mode = _modes.first;
        _usingFallback = false;
        _status = '已连接 $_base：${_characters.length} 个人物，'
            'modes=${_modes.join('/')}';
      });
      _addLog('GET /api/characters 成功：'
          '${chars.map((c) => c.name).join(', ')}');
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _characters = kFallbackCharacters;
        _modes = kFallbackModes;
        if (!_characters.any((c) => c.name == _character)) {
          _character = 'heroine';
        }
        if (!_modes.contains(_mode)) _mode = 'daily';
        _usingFallback = true;
        _status = '拉取人物失败，已用内置默认列表（heroine/male/none）。'
            '请确认 PWA 已启动、API 地址正确、账号密码已填。';
      });
      _addLog('GET /api/characters 失败，用默认列表：$e');
    } finally {
      if (mounted) setState(() => _loadingCharacters = false);
    }
  }

  /// POST /api/login 只校验账号密码（need_auth 表示服务端是否启用鉴权），
  /// 不返回 token；后续请求仍靠 Basic 头。
  Future<void> _testLogin() async {
    try {
      final resp = await http
          .post(
            Uri.parse('$_base/api/login'),
            headers: _headers(json: true),
            body: jsonEncode({
              'username': _userCtrl.text.trim(),
              'password': _passCtrl.text,
            }),
          )
          .timeout(const Duration(seconds: 10));
      if (resp.statusCode == 200) {
        final data = jsonDecode(utf8.decode(resp.bodyBytes));
        final need = data is Map ? data['need_auth'] : null;
        _addLog('POST /api/login 成功，need_auth=$need'
            '${need == false ? '（服务端未设 PWA_USERNAME/PWA_PASSWORD，可不填）' : ''}');
        setState(() => _status = '登录校验通过，点刷新人物或直接生成。');
      } else {
        _addLog('POST /api/login 失败：${_authHint(resp.statusCode)} ${resp.body}');
        setState(() => _status = '登录校验失败，检查账号密码与 API 地址。');
      }
    } catch (e) {
      _addLog('POST /api/login 异常（PWA 未启动？）：$e');
    }
  }

  Future<void> _generate() async {
    if (_generating) return;
    // 与 pwa/api.py 的 HeroineRequest 字段一一对应。
    final body = <String, dynamic>{
      'character': _character, // none = 不锁人物
      'mode': _mode, // daily / painting / pose / portrait（manga 不走 Web）
      'category': _categoryCtrl.text.trim(), // 空 = 随机类别
      'source': _source, // life / preset / mix
      'count': _count,
      'strength': double.parse(_strength.toStringAsFixed(2)),
      'scene': _sceneCtrl.text.trim(), // 非空 = 自定义场景（单组 picks）
      'outfit': _outfitCtrl.text.trim(),
      'template': _templateCtrl.text.trim(), // auto / 分类名 / 空=不用模板
    };
    final gen = ++_pollGeneration;
    setState(() {
      _generating = true;
      _progress = 0;
      _images = const [];
      _taskId = null;
      _outputDir = '';
      _status = '提交生成任务…';
    });
    _addLog('POST /api/heroine ${jsonEncode(body)}');
    try {
      final resp = await http
          .post(
            Uri.parse('$_base/api/heroine'),
            headers: _headers(json: true),
            body: jsonEncode(body),
          )
          .timeout(const Duration(seconds: 30));
      if (resp.statusCode != 200) {
        throw Exception('${_authHint(resp.statusCode)} ${resp.body}');
      }
      final data = jsonDecode(utf8.decode(resp.bodyBytes));
      if (data is! Map<String, dynamic> || data['task_id'] == null) {
        throw FormatException('返回缺少 task_id：${resp.body}');
      }
      final taskId = '${data['task_id']}';
      if (!mounted) return;
      setState(() {
        _taskId = taskId;
        _outputDir = '${data['output_dir'] ?? ''}';
        _status = '任务 $taskId 已提交，轮询中…';
      });
      _addLog('task_id=$taskId output_dir=$_outputDir');
      await _pollTask(taskId, gen);
    } catch (e) {
      _addLog('生成失败：$e');
      if (mounted) setState(() => _status = '生成失败：$e');
    } finally {
      if (mounted && gen == _pollGeneration) {
        setState(() => _generating = false);
      }
    }
  }

  /// GET /api/heroine/task/{id} ->
  /// {status: pending/running/done/error, progress, message, error, result}
  /// result = {images: [{path, category, scene, outfit}], output_dir, ...}
  Future<void> _pollTask(String taskId, int gen) async {
    // 最多轮询约 15 分钟（450 * 2s），超时只停轮询、不取消服务端任务。
    for (var i = 0; i < 450; i++) {
      if (!mounted || gen != _pollGeneration) return;
      await Future<void>.delayed(const Duration(seconds: 2));
      if (!mounted || gen != _pollGeneration) return;
      try {
        final resp = await http
            .get(Uri.parse('$_base/api/heroine/task/$taskId'),
                headers: _headers())
            .timeout(const Duration(seconds: 15));
        if (resp.statusCode != 200) {
          throw Exception('${_authHint(resp.statusCode)} ${resp.body}');
        }
        final data = jsonDecode(utf8.decode(resp.bodyBytes));
        if (data is! Map<String, dynamic>) continue;
        final status = '${data['status'] ?? ''}';
        final progress = (data['progress'] as num?)?.toDouble() ?? 0;
        final message = '${data['message'] ?? ''}';
        if (!mounted) return;
        setState(() {
          _progress = (progress / 100).clamp(0, 1);
          _status = '[$status] $message';
        });
        if (status == 'done') {
          final result = data['result'];
          final imgs = <Map<String, dynamic>>[];
          var outDir = _outputDir;
          if (result is Map<String, dynamic>) {
            outDir = '${result['output_dir'] ?? outDir}';
            final raw = result['images'];
            if (raw is List) {
              for (final e in raw) {
                if (e is Map<String, dynamic>) imgs.add(e);
              }
            }
          }
          setState(() {
            _images = imgs;
            _outputDir = outDir;
            _progress = 1;
            _status = '完成 ${imgs.length} 张，输出目录：$outDir';
          });
          _addLog('任务完成 ${imgs.length} 张，output_dir=$outDir');
          return;
        }
        if (status == 'error') {
          final err = '${data['error'] ?? message}';
          setState(() => _status = '任务出错：$err');
          _addLog('任务 error：$err');
          return;
        }
      } catch (e) {
        _addLog('轮询失败（继续重试）：$e');
      }
    }
    if (mounted) {
      setState(() => _status = '轮询超时（约 15 分钟），服务端任务可能仍在跑，'
          '去输出目录或 PWA 页面查看。');
    }
  }

  CharacterInfo? get _selectedCharacter {
    for (final c in _characters) {
      if (c.name == _character) return c;
    }
    return null;
  }

  @override
  Widget build(BuildContext context) {
    final selected = _selectedCharacter;
    final todayDir = selected?.outputDirs[_mode] ?? '';
    return Scaffold(
      appBar: AppBar(title: const Text('ArtForge · Flutter GUI')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          TextField(
            controller: _apiCtrl,
            decoration: const InputDecoration(
              labelText: 'API 地址（PWA）',
              hintText: 'http://127.0.0.1:8000',
              helperText: 'Android 模拟器用 http://10.0.2.2:8000；'
                  '真机用电脑局域网 IP；改完点刷新人物。',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _userCtrl,
                  decoration: const InputDecoration(
                    labelText: '用户名（可选）',
                    helperText: '服务端 .env 的 PWA_USERNAME',
                    border: OutlineInputBorder(),
                  ),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: TextField(
                  controller: _passCtrl,
                  obscureText: true,
                  decoration: const InputDecoration(
                    labelText: '密码（可选）',
                    helperText: 'PWA_PASSWORD，只存内存不落盘',
                    border: OutlineInputBorder(),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Wrap(
            spacing: 12,
            runSpacing: 8,
            children: [
              FilledButton.tonalIcon(
                onPressed: _loadingCharacters ? null : _loadCharacters,
                icon: const Icon(Icons.refresh),
                label: Text(_loadingCharacters ? '刷新中…' : '刷新人物'),
              ),
              OutlinedButton.icon(
                onPressed: _testLogin,
                icon: const Icon(Icons.lock_open),
                label: const Text('测试登录'),
              ),
            ],
          ),
          if (_usingFallback) ...[
            const SizedBox(height: 12),
            Card(
              color: Theme.of(context).colorScheme.errorContainer,
              child: const Padding(
                padding: EdgeInsets.all(12),
                child: Text('当前是内置默认人物列表（接口未拉到）。'
                    '先启动 PWA：python pwa\\start_pwa.py，'
                    '若返回 401 请填上方账号密码，再点刷新人物。'),
              ),
            ),
          ],
          const SizedBox(height: 16),
          DropdownButtonFormField<String>(
            value: _characters.any((c) => c.name == _character)
                ? _character
                : null,
            decoration: const InputDecoration(
              labelText: '人物 character',
              border: OutlineInputBorder(),
            ),
            items: _characters
                .map((c) => DropdownMenuItem(
                      value: c.name,
                      child: Text(c.status.isEmpty
                          ? c.display
                          : '${c.display} [${c.status}]'),
                    ))
                .toList(),
            onChanged: (v) =>
                setState(() => _character = v ?? _character),
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: DropdownButtonFormField<String>(
                  value: _modes.contains(_mode) ? _mode : null,
                  decoration: const InputDecoration(
                    labelText: '模式 mode',
                    helperText: 'manga 不走 Web，用 scripts/heroine_manga.py',
                    border: OutlineInputBorder(),
                  ),
                  items: _modes
                      .map((m) =>
                          DropdownMenuItem(value: m, child: Text(m)))
                      .toList(),
                  onChanged: (v) => setState(() => _mode = v ?? _mode),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: DropdownButtonFormField<String>(
                  value: _source,
                  decoration: const InputDecoration(
                    labelText: '来源 source',
                    border: OutlineInputBorder(),
                  ),
                  items: const [
                    DropdownMenuItem(value: 'mix', child: Text('mix 混合')),
                    DropdownMenuItem(value: 'life', child: Text('life 生活')),
                    DropdownMenuItem(
                        value: 'preset', child: Text('preset 预设')),
                  ],
                  onChanged: (v) => setState(() => _source = v ?? _source),
                ),
              ),
            ],
          ),
          if (todayDir.isNotEmpty) ...[
            const SizedBox(height: 8),
            SelectableText('今日输出目录（相对项目根）：$todayDir'),
          ],
          const SizedBox(height: 12),
          TextField(
            controller: _sceneCtrl,
            decoration: const InputDecoration(
              labelText: '场景 scene（空 = 按 mode 自动选）',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _outfitCtrl,
            decoration: const InputDecoration(
              labelText: '服装 outfit（空 = 自动搭配）',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _categoryCtrl,
                  decoration: const InputDecoration(
                    labelText: '类别 category（空 = 随机）',
                    border: OutlineInputBorder(),
                  ),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: TextField(
                  controller: _templateCtrl,
                  decoration: const InputDecoration(
                    labelText: '模板 template（auto/分类名/空）',
                    border: OutlineInputBorder(),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Row(
            children: [
              Text('张数 count：$_count'),
              Expanded(
                child: Slider(
                  value: _count.toDouble(),
                  min: 1,
                  max: 12,
                  divisions: 11,
                  label: '$_count',
                  onChanged: (v) => setState(() => _count = v.round()),
                ),
              ),
            ],
          ),
          Row(
            children: [
              Text('强度 strength：${_strength.toStringAsFixed(2)}'),
              Expanded(
                child: Slider(
                  value: _strength,
                  min: 0,
                  max: 1,
                  divisions: 20,
                  label: _strength.toStringAsFixed(2),
                  onChanged: (v) => setState(() => _strength = v),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          FilledButton.icon(
            onPressed: _generating ? null : _generate,
            icon: const Icon(Icons.auto_awesome),
            label: Text(_generating ? '生成中…' : '生成'),
          ),
          const SizedBox(height: 16),
          LinearProgressIndicator(value: _progress),
          const SizedBox(height: 8),
          SelectableText(_status),
          if (_outputDir.isNotEmpty) ...[
            const SizedBox(height: 4),
            SelectableText('输出目录：$_outputDir'),
          ],
          if (_images.isNotEmpty) ...[
            const SizedBox(height: 16),
            Text('结果 ${_images.length} 张',
                style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 8),
            GridView.builder(
              shrinkWrap: true,
              physics: const NeverScrollableScrollPhysics(),
              gridDelegate:
                  const SliverGridDelegateWithMaxCrossAxisExtent(
                maxCrossAxisExtent: 260,
                crossAxisSpacing: 12,
                mainAxisSpacing: 12,
                childAspectRatio: 0.75,
              ),
              itemCount: _images.length,
              itemBuilder: (context, i) {
                final img = _images[i];
                final url = '$_base/api/heroine/file/$_taskId/$i';
                return Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Image.network(
                        url,
                        headers: _headers(),
                        fit: BoxFit.cover,
                        width: double.infinity,
                        errorBuilder: (context, error, stack) =>
                            Center(child: Text('图片加载失败\n$url')),
                      ),
                    ),
                    Text(
                      '${img['category'] ?? ''} ${img['scene'] ?? ''}',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                    Text(
                      '${img['path'] ?? ''}',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                  ],
                );
              },
            ),
          ],
          const SizedBox(height: 16),
          Row(
            children: [
              Text('日志', style: Theme.of(context).textTheme.titleMedium),
              const Spacer(),
              TextButton(
                onPressed: () => setState(_log.clear),
                child: const Text('清空'),
              ),
            ],
          ),
          Container(
            constraints: const BoxConstraints(maxHeight: 220),
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(
              border: Border.all(
                  color: Theme.of(context).colorScheme.outlineVariant),
              borderRadius: BorderRadius.circular(8),
            ),
            child: _log.isEmpty
                ? const Text('（暂无）')
                : SingleChildScrollView(
                    child: SelectableText(_log.join('\n')),
                  ),
          ),
        ],
      ),
    );
  }
}
