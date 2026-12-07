# 三月七小助手 · 飞牛 NAS 版

![预览](docs/preview.png)

把 [三月七小助手](https://github.com/moesnow/March7thAssistant) 装进飞牛 fnOS，用浏览器面板做配置、看运行、管定时。运行后端固定为「云·星穹铁道 + 无头浏览器」，不需要本地游戏客户端。

支持 x86_64 和 arm64 的飞牛 fnOS。

- 原项目：https://github.com/moesnow/March7thAssistant
- 本项目：https://github.com/Nosafari/March7thAssistant-fnos
- 许可证：GPL-3.0，与上游一致

## 和原版的关系

这个仓库只做飞牛 NAS 的壳和面板：FPK 打包、安装器、浏览器面板、云游戏链路、cron 定时、账号存档。任务逻辑、配置模型、OCR、浏览器自动化都来自原项目，更新源码时只替换 `src` 下的代码，不重装运行时。

## 功能

- **总览**：开拓力（按 6 分钟 1 点推算）、每日实训、本周周常、下次定时、完整运行将执行、上次运行
- **任务**：每天、每周、按月、限时、常驻任务的配置，启用开关，立即运行，上次完成时间
- **运行**：当前任务、二维码、云游戏实时画面、步骤、日志筛选和复制
- **定时**：系统 cron，每分钟检查，面板不运行也会触发
- **账号**：云游戏登录、扫码、预登录、账号存档切换
- **设置**：运行方式、游戏、任务结束后、消息推送、外观、更新、数据备份、高级、关于
- **更新**：增量替换源码，保留 Python、依赖、浏览器和 OCR；GitHub 检查版本

## 安装

1. 飞牛应用中心 → 手动安装 → 选择 `March7thAssistant-fnos-<版本>.fpk`
2. 打开应用，首次进入点「安装资源」
3. 安装完成后扫码登录云·星穹铁道
4. 在任务页启用需要的任务，在计划页设置定时

数据目录：`/vol1/@appdata/m7a`

## 更新

### 客户端

安装新的 FPK 覆盖，数据目录保留。

### 原版源码

设置 → 更新 → 更新源码。只替换 `src` 代码并重建菜单，不重装运行时。

### 检查更新

设置 → 更新 → 检查更新：

- 从 GitHub Releases 检查原版最新版本
- 发现新版本后点「更新源码」，从 GitHub 下载源码并重建菜单，运行时、浏览器、OCR 保留
- 不会下载原版客户端包

## 定时

定时由 `m7a` 用户的 crontab 执行，和面板进程无关。计划保存在 `schedule.json`，只由用户在计划页保存，更新不会覆盖。

## 安全

面板默认监听 `0.0.0.0:8088`，同一局域网内可直接打开。首次进入会弹一次设置访问密码，可以跳过，但总览会持续提示风险。建议安装后立即设置密码，尤其是网络里还有访客 Wi-Fi 或智能设备时。

## 构建

需要 `fnpack`：

```powershell
fnpack build --nosign -d ./app
```

签名发布需要飞牛开发者证书：

```powershell
fnpack cert import -key ./developer.key -crt ./developer.crt
fnpack build
```

## 目录

- `manifest`：FPK 元信息
- `cmd/`：安装、启动、停止、卸载回调
- `wizard/install`：安装向导
- `app/panel/`：面板后端、模板、静态资源
- `app/panel/gen_schema_runtime.py`：从上游源码生成配置菜单
- `scripts/gen_schema.py`：开发期 schema 生成器
- `ui/`、`config/`：飞牛应用元数据

## 平台支持

- x86_64：完整支持。
- arm64：支持。内置浏览器优先下载 Chrome for Testing 的 `linux-arm64`（153/158），解压后写入 `browser_env.json`；下载失败回退系统 `chromium` / `chromedriver`。系统还需要 Chromium 运行所需的底层库（libnss3、libatk 等）。
- arm64 属于预览路径，任务和定时可用；如果遇到上游未覆盖的 arm64 依赖问题，请附安装日志。

## NAS 上有什么、没有什么

有：总览、任务配置、运行、定时、账号、设置、日志、云游戏实时画面。

没有（按设计屏蔽）：本地游戏、启动器、游戏更新/预下载、UAC、桌面分身、解锁帧率、触屏模式、窗口记忆、声音提示、Windows 通知、ADB/模拟器、全局快捷键、多账号轮流。

## 致谢

上游 [March7thAssistant](https://github.com/moesnow/March7thAssistant) 的作者和贡献者。
