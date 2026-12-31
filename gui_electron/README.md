# ArtForge 桌面壳（Electron）

最小 Electron 壳：`BrowserWindow`（标题 `ArtForge`）直接加载已有的
本地 PWA `http://127.0.0.1:8000`。加载失败（多半是 PWA 没启动）时
显示提示页，带「重试连接」按钮；站外链接改用系统浏览器打开。
入口 URL 带时间戳查询串 `/?_shell_ts=<毫秒>`：PWA 的 Service Worker
对 `/` 是缓存优先，不加查询串会一直显示旧界面；加了每次启动都
拉当前 `index.html`，PWA 更新自动同步（登录状态不受影响）。

## 前置条件

- Node.js（建议 LTS）与 npm
- 首次使用前改名一次：本目录的 `main.js.txt` → `main.js`、
  `preload.js.txt` → `preload.js`（配对写入时 PC 拦截 `.js` 扩展名，
  故以 `.txt` 落地，内容即最终代码，改名即可）

## 先启动 PWA（必须）

壳本身不启动后端。先在 ArtForge 根目录启动 PWA，并确认浏览器能打开
`http://127.0.0.1:8000`：

```bat
cd /d E:\SD_OpenVINO\ArtForge
python pwa\start_pwa.py
```

或双击 `pwa\start_pwa.bat`。

## 运行

```bat
cd /d E:\SD_OpenVINO\ArtForge\gui_electron
npm install
npm start
```

`npm install` 会下载 Electron 本体，体积较大，第一次需要等一会儿。
当前只提供开发运行方式，未配置打包（electron-builder 等）；需要打
安装包时再单独加。

## 结构

- `package.json` — `electron` devDependency，`start` 脚本
- `main.js` — 主进程：建窗、加载 PWA、失败提示页/重试、外链处理
- `preload.js` — 最小安全桥：`contextIsolation: true`、
  `nodeIntegration: false`、`sandbox: true`，仅暴露只读标记
  `window.artforgeShell`
