# ArtForge 桌面壳（Tauri v2）

最小 Tauri v2 壳：窗口标题 `ArtForge`，直接加载已有的本地 PWA
`http://127.0.0.1:8000`（见 `src-tauri/tauri.conf.json` 的
`build.devUrl` 与窗口 `url`，带 `?_shell=tauri-20261231` 查询串
绕过 Service Worker 对 `/` 的缓存优先，避免显示旧界面；占位页
跳转用时间戳查询串。PWA 大更新后若界面仍旧，改这个查询串版本，
或把 `pwa/static/sw.js` 改为页面网络优先）。`src/index.html`
只是占位/跳转说明页，不含业务界面；业务界面仍是 `../pwa/` 的那套。

## 前置条件

- Node.js（建议 LTS）与 npm
- Rust stable（rustup 安装，含 cargo）
- Windows：Microsoft C++ Build Tools（MSVC）+ WebView2 Runtime
  （Windows 10/11 一般已自带 WebView2）

## 先启动 PWA（必须）

壳本身不启动后端。先在 ArtForge 根目录启动 PWA，并确认浏览器能打开
`http://127.0.0.1:8000`：

```bat
cd /d E:\SD_OpenVINO\ArtForge
python pwa\start_pwa.py
```

或双击 `pwa\start_pwa.bat`。PWA 没启动时，壳窗口会是空白/连接失败，
这不是壳坏了——启动 PWA 后重开壳（或在占位页点重试）即可。

## 开发运行

```bat
cd /d E:\SD_OpenVINO\ArtForge\gui_tauri
npm install
npm run tauri dev
```

（`npm run dev` 等价。）

## 构建

```bat
cd /d E:\SD_OpenVINO\ArtForge\gui_tauri
npm install
npm run tauri build
```

产物 exe 在 `src-tauri\target\release\` 下。
当前 `tauri.conf.json` 里 `bundle.active` 为 `false`：先只出 exe、
不打安装包，因此暂时不需要图标文件。以后要打安装包时，补
`src-tauri/icons/` 图标并把 `bundle.active` 改回 `true`。

注意：构建出的 exe 运行时同样要求 PWA 已在 `127.0.0.1:8000` 启动，
它不内嵌 Python 后端。

## 结构

- `package.json` — `@tauri-apps/cli` v2，`tauri` / `dev` / `build` 脚本
- `src/index.html` — 占位/跳转说明页
- `src-tauri/tauri.conf.json` — 窗口标题、尺寸、加载地址、identifier
  `com.artforge.desktop`
- `src-tauri/Cargo.toml`、`src-tauri/build.rs`、`src-tauri/src/main.rs`
- `src-tauri/capabilities/default.json` — Tauri v2 默认能力
  （主窗口 + 远程地址 `http://127.0.0.1:8000`，未暴露自定义命令）
