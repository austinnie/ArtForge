# ArtForge GUI 入口统一说明（README_GUI.md）

ArtForge 现在有五种 GUI 入口，外加两个旧版。它们**共用同一套人物 /
mode / 输出目录规则**，区别只是外壳和运行方式。先看推荐顺序，
再按需看各入口的启动命令。

## 推荐顺序

1. **Web / PWA（主入口）** — 日常就用它。功能最全，手机同 WiFi 也能开，
   其余几个壳大多只是套它或调它的 API。
2. **Tauri（桌面产品化）** — 要一个像样的桌面 exe 时用，体积小，
   加载本地 PWA。
3. **PySide6（原生 Python）** — 不想开浏览器、想直接在 Python 里
   调锁脸生成时用，不依赖 PWA 服务。
4. **Electron / Flutter（备选）** — Electron 是另一个桌面壳，
   与 Tauri 二选一即可；Flutter 是跨平台（含移动端）客户端，
   调 PWA API，真要做手机 App 时再投入。
5. **Gradio / Tkinter（旧版）** — 保留兼容，不再往里加新功能；
   新需求先落 PWA，再同步到需要的壳。

## 五种入口对比

| 入口 | 位置 | 形态 | 依赖 PWA 服务 | 适用场景 |
|---|---|---|---|---|
| Web / PWA | `pwa/`（`pwa/api.py` + `pwa/static/`） | 浏览器 / 手机主屏幕 | 它本身就是服务 | 日常生成、手机查看、功能全集 |
| Tauri | `gui_tauri/` | 桌面窗口（Tauri v2 壳） | 是，加载 `127.0.0.1:8000` | 桌面产品化、发 exe |
| PySide6 | `gui_pyside6.py`（项目根单文件） | 原生 Qt 窗口 | 否，直接调生成逻辑 | 本机原生操作、离线调试 |
| Electron | `gui_electron/` | 桌面窗口（Electron 壳） | 是，加载 `127.0.0.1:8000` | Tauri 的备选桌面壳 |
| Flutter | `gui_flutter/` | 跨平台 App（Win/Android/Web） | 是，调 PWA API | 移动端 / 跨平台客户端 |
| Gradio（旧） | `run_gui_Gradio.py` | 浏览器（7860） | 否（自带服务） | 旧多选界面，兼容保留 |
| Tkinter（旧） | `run_gui_Tkinter.py` | 原生窗口 | 否 | 旧桌面界面，兼容保留 |

## 启动命令

以下都在项目根 `E:\SD_OpenVINO\ArtForge` 下执行（cmd）。

### 1. Web / PWA（主入口，先启动它）

```bat
python pwa\start_pwa.py
```

默认监听 `0.0.0.0:8000`：本机开 `http://127.0.0.1:8000`，
手机同 WiFi 开启动日志里打印的局域网地址，再「添加到主屏幕」。
改端口：`python pwa\start_pwa.py --port 8080`
（改了端口，Tauri/Electron/Flutter 里的地址也要跟着改）。
也可以双击 `pwa\start_pwa.bat`。

### 2. Tauri（先启动 PWA）

前置：Node.js、Rust stable、Windows 上 MSVC Build Tools + WebView2。

```bat
cd /d E:\SD_OpenVINO\ArtForge\gui_tauri
npm install
npm run tauri dev
```

构建 exe：`npm run tauri build`，产物在 `src-tauri\target\release\`。
壳不内嵌 Python 后端，运行时仍要求 PWA 已在 `127.0.0.1:8000` 启动。
细节见 `gui_tauri\README.md`。

### 3. PySide6（不依赖 PWA）

```bat
cd /d E:\SD_OpenVINO\ArtForge
pip install PySide6
python gui_pyside6.py
```

人物与输出目录走 `scripts/character_resolver.py`，生成走现有锁脸逻辑；
`pose` 在此 GUI 是文字描述姿态 + 锁脸，姿态参考图锁定仍用
`scripts/heroine_pose.py`，漫画仍用 `scripts/heroine_manga.py`。

### 4. Electron（备选，先启动 PWA）

见 `gui_electron\README.md`：首次使用要先按其说明把落地的
`.txt` 文件改回 `.js`，再在该目录安装依赖并启动。
它与 Tauri 一样只是套本地 PWA 的桌面壳，二选一即可，
默认推荐 Tauri（体积小）。

### 5. Flutter（备选，先启动 PWA）

首次要补齐平台目录，完整步骤（`flutter create` 生成到临时目录再
拷贝 android/windows/web，避免覆盖 `lib/main.dart`）见
`gui_flutter\README.md`。补齐后：

```bat
cd /d E:\SD_OpenVINO\ArtForge\gui_flutter
flutter pub get
flutter run -d windows
```

API 地址在界面顶部可改，默认 `http://127.0.0.1:8000`；
Android 模拟器用 `http://10.0.2.2:8000`，真机用电脑局域网 IP。
前提是本机装好 Flutter SDK 并在 PATH 里。

### 旧版：Gradio / Tkinter

```bat
python run_gui_Gradio.py    :: 浏览器开 http://127.0.0.1:7860
python run_gui_Tkinter.py   :: 原生窗口
```

只做兼容保留；新功能不要只加在这两个里面。

## 统一规则（所有入口必须一致）

### 人物 character

- 人物包在 `assets/characters/<name>/`，统一由
  `scripts/character_resolver.py` 解析；不要在各 GUI 里硬编码人物表。
- Web 侧以 `GET /api/characters` 为准，返回
  `{"characters":[{"name","label","status","output_dirs"}], "modes":[...]}`；
  客户端拉不到时可用内置默认列表兜底并明确提示（如 Flutter 版），
  但生成前应以接口列表为准。
- `character=none` = 不锁人物（0 张参考图，文生图）。

### 模式 mode

- Web 生成支持 `daily / painting / pose / portrait`
  （`pwa/api.py` 的 `HEROINE_MODES`）。
- `manga` 不走 Web/GUI 生成（需续写状态），用命令行：
  `python scripts/heroine_manga.py --character <人物名> --character2 male`
- 生成请求字段统一为 `HeroineRequest`：
  `character / mode / category / source / count / strength /
  scene / outfit / template`
  （`category` 空=随机，`source`=`life/preset/mix`，
  `count` 服务端钳制 1..12，`template`=`auto`/分类名/空）。

### 输出目录

由 `character_resolver.output_dir()` 统一决定，各 GUI 不要自定路径：

- 有人物：`output/characters/<character>/<mode>/<YYYYMMDD>/`
- `character=none`：`output/generic/<mode>/<YYYYMMDD>/`
- 漫画状态/日志在 `output/characters/<character>/manga/`
  （`story_state.json`、`daily.log`）。

界面上显示的输出目录应来自接口返回（`/api/characters` 的
`output_dirs` 或生成返回的 `output_dir`），不要在客户端拼路径猜。

### 鉴权（401「需要登录」）

服务端 `.env` 设了 `PWA_USERNAME` / `PWA_PASSWORD` 时，
`/api/*` 走 HTTP Basic Auth（白名单：`/api/health`、`/api/login`
及部分下载路径）。curl 或客户端没带凭据就会得到 `401 需要登录`，
这不是服务坏了。

- 浏览器/PWA：按页面登录流程填账号密码。
- Flutter 等 API 客户端：界面里填同一组账号密码，
  每个请求带 `Authorization: Basic base64(user:pass)`；
  `POST /api/login` 只校验、不发 token。
- 真实账号密码只放服务端 `.env` 和当次输入，**不要硬编码进
  任何 GUI 代码，也不要提交到 git**。

## 维护约定

- 新功能先落 PWA（`pwa/api.py` + `pwa/static/`），
  再按需同步 Tauri/Electron（多半自动跟随）、PySide6、Flutter。
- 人物/mode/输出目录规则只改 `scripts/character_resolver.py`
  一处，各入口跟随；改完检查五入口下拉与输出显示是否一致。
- 旧版 Gradio/Tkinter 只修致命问题，不加新功能。
