# ArtForge Flutter GUI（gui_flutter/）

最小可运行的 Flutter 客户端：自己不生图，调用项目现有的 PWA API
（`pwa/api.py`）。人物/mode 下拉、场景/服装输入、生成、进度轮询、
结果图片与日志都在 `lib/main.dart` 一个文件里。

定位：五种入口里的**备选**（跨平台移动端时再用）。日常优先 Web/PWA，
产品化桌面看 Tauri，原生 Python 看 PySide6。统一说明见项目根
`README_GUI.md`。

## 接口（已按 pwa/api.py 核对）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/characters` | `{"characters":[{"name","label","status","output_dirs":{mode:相对路径}}], "modes":["daily","painting","pose","portrait"]}` |
| POST | `/api/heroine` | 提交生成，返回 `{"task_id","character","mode","output_dir"}` |
| GET | `/api/heroine/task/{task_id}` | `{"status","progress","message","error","result"}`，`result.images[]` 含 `path/category/scene/outfit` |
| GET | `/api/heroine/file/{task_id}/{idx}` | 生成图片（PNG） |
| POST | `/api/source/match` | 按文件名在 output/assets 匹配原图，返回 `status=unique/multiple/none` 与候选 `source_path/source_rel/output_dir`；本页只显示原图目录 |
| POST | `/api/login` | 只校验账号密码，返回 `{"ok","need_auth"}`，**不发 token** |
| GET | `/api/health` | 健康检查（免鉴权） |

`POST /api/heroine` 请求体（`HeroineRequest`，界面字段与之一一对应）：

```json
{
  "character": "heroine",
  "mode": "daily",
  "category": "",
  "source": "mix",
  "count": 4,
  "strength": 0.6,
  "scene": "",
  "outfit": "",
  "template": "auto",
  "seed": 0
}
```

- `character`：`/api/characters` 里的人物名；`none` = 不锁人物。
- `mode`：`daily / painting / pose / portrait`。`manga` 不走 Web 生成，
  服务端会返回 400 并提示用 `python scripts/heroine_manga.py`。
- `category` 空 = 随机类别；`source` = `life / preset / mix`；
  `count` 服务端钳制 1..12；`scene` 非空 = 自定义指定场景
  （LLM 实时生成组合、去重，失败回退预设池；视角下拉拼进 `scene`）；
  `outfit` 非空 = 指定服装最高优先级（服装组下拉在 `outfit` 为空时展开）；
  `template` = `auto`（自动随机）/ 分类名 / 空（不用模板，自定义时禁用）；
  `strength` 滑杆 0.30-0.90（越低越像，自定义场景服务端上限 0.45、
  只指定服装上限 0.50，界面显示有效值）；单人约束服务端固定
  （只传 1 张参考图）；`seed` 0 = 每次随机。
- 原图目录：界面可按文件名调 `/api/source/match` 或手填
  `source_rel`/`source_path` 显示原图所在目录；但 `/api/heroine`
  不接受 `source_*`，生成仍回人物/mode 目录。原图就地引用、
  生成回原目录走 PWA 生图/Skills 页。

## 鉴权（curl 曾返回「需要登录」的原因）

服务端 `.env` 设了 `PWA_USERNAME` / `PWA_PASSWORD` 时，
`/api/*` 走 **HTTP Basic Auth**（白名单只有 `/api/health`、`/api/login`
和部分下载路径；`/api/characters`、`/api/heroine*` 都要鉴权），
没带或带错返回 `401 需要登录`。

- 本 app 在界面填用户名/密码，每个请求自动带
  `Authorization: Basic base64(user:pass)`；只保存在内存，不落盘、
  不硬编码。不要把真实账号密码写进代码或提交到 git。
- 「测试登录」按钮调 `POST /api/login` 只为校验；它不返回 token，
  之后仍靠 Basic 头。
- 服务端没设这两个环境变量时可不填（但公网暴露无鉴权，见 api.py 警告）。

## 先启动 PWA（必须）

在项目根目录（`E:\SD_OpenVINO\ArtForge`）：

```bat
python pwa\start_pwa.py
```

默认 `http://127.0.0.1:8000`（`--port` 可改）。Flutter 界面顶部的
API 地址要与之一致；改完点「刷新人物」。拉不到人物时界面会用内置
默认列表（heroine / male / none + 四个 mode）并给出提示，此时生成
大概率也会失败，先把 PWA 和鉴权弄通。

## 补齐平台目录（首次）

本目录只提交了 `pubspec.yaml`、`lib/main.dart`、`README.md` 等源码，
没有 android/windows/web 平台目录。用 `flutter create` 生成，
**注意不要覆盖已有的 `lib/main.dart` 和 `pubspec.yaml`**，
推荐先生成到临时目录再把平台目录拷过来（cmd）：

```bat
cd /d E:\SD_OpenVINO\ArtForge
flutter create --project-name artforge_gui --platforms=windows,android,web gui_flutter_tmp
xcopy /E /I gui_flutter_tmp\android gui_flutter\android
xcopy /E /I gui_flutter_tmp\windows gui_flutter\windows
xcopy /E /I gui_flutter_tmp\web gui_flutter\web
rmdir /S /Q gui_flutter_tmp
cd gui_flutter
flutter pub get
```

（只做某个平台就只生成/拷贝那个，如 `--platforms=windows`。）
也可以在 `gui_flutter` 里直接 `flutter create .`，但它可能重写
`lib/main.dart` / `pubspec.yaml` 为模板，之后要用 git 恢复这两个文件
再 `flutter pub get`，不如上面的拷目录法稳。

Android 额外两点（生成 `android/` 后手动改一次）：

1. `android/app/src/main/AndroidManifest.xml` 的 `<application>`
   加 `android:usesCleartextTraffic="true"`，否则 http 明文请求被拦；
   release 包还要确认有
   `<uses-permission android:name="android.permission.INTERNET"/>`。
2. API 地址：模拟器里宿主机是 `http://10.0.2.2:8000`
   （`127.0.0.1` 指模拟器自己）；真机填电脑局域网 IP，
   且手机与电脑同 WiFi、PWA 以 `0.0.0.0` 监听（默认即是）。

## 运行

```bat
cd /d E:\SD_OpenVINO\ArtForge\gui_flutter
flutter pub get
flutter run -d windows
```

其他目标：`flutter run -d chrome`（Web，服务端 CORS 已放行 `*`）、
`flutter run -d <android设备id>`（先 `flutter devices` 看 id）。
打包示例：`flutter build windows` / `flutter build apk`。

前提：本机装好 Flutter SDK 并在 PATH 里（`flutter --version` 能跑）。
本次落地时 PC 上 `flutter` 不在 PATH、VM 里也没有 flutter/dart，
所以只做了静态自检，没有实际 `flutter run` 验证（见根 README_GUI.md）。

## 输出目录

生成结果由服务端按统一规则落盘，界面会显示返回的 `output_dir`：

- 有人物：`output/characters/<character>/<mode>/<YYYYMMDD>/`
- `character=none`：`output/generic/<mode>/<YYYYMMDD>/`

不要在客户端另定输出路径；人物列表、mode、输出目录都以
`GET /api/characters` 和生成返回为准。
