<div align="center">
  <img src="./ICON_256.PNG" width="120" alt="三月七小助手">
  <h1 align="center">三月七小助手 · 飞牛 NAS 版</h1>
  <p>把 <a href="https://github.com/moesnow/March7thAssistant">March7thAssistant</a> 装进飞牛 fnOS，用浏览器面板做配置、看运行、管定时。</p>
  <p>非官方社区移植版 · 飞牛版前端由 Nosafari 独立维护，<a href="https://github.com/Nosafari/March7thAssistant-fnos/issues">飞牛版问题请在此反馈</a>。</p>
</div>

---

## 功能简介

- **总览**：开拓力（按 6 分钟 1 点推算）、每日实训、本周周常、下次定时、完整运行将执行、上次运行
- **任务**：每天、每周、按月、限时、常驻任务的配置，启用开关，立即运行，上次完成时间
- **运行**：当前任务、二维码、云游戏实时画面、步骤、日志筛选和复制
- **定时**：系统 cron，每分钟检查，关闭网页仍能触发，应用中心停用期间暂停调度；计划只由用户保存，更新不覆盖
- **账号**：云游戏登录、扫码、预登录、账号存档切换
- **设置**：运行方式、游戏、任务结束后、消息推送、外观、更新、数据备份、高级、关于
- **更新**：源码增量替换，保留 Python、依赖、浏览器和 OCR；客户端更新可检查 GitHub Release 并下载 FPK

## 界面展示

![总览](docs/preview.png)

## 平台支持

- **x86_64**：完整支持
- **arm64**：支持，属于预览路径。内置浏览器优先下载 Chrome for Testing 的 `linux-arm64`（153/158），失败回退系统 `chromium` / `chromedriver`
- arm64 需要 Chromium 运行所需的底层库（libnss3、libatk 等）；遇到上游未覆盖的 arm64 依赖问题，请附安装日志

## 下载安装

前往 [Releases](https://github.com/Nosafari/March7thAssistant-fnos/releases/latest) 下载 `com.m7a.fnos-<版本>.fpk`，在飞牛应用中心 → 手动安装。

安装后打开应用，首次进入点「安装资源」，依次完成源码、Python 3.12、依赖、浏览器、OCR。全程不需要 Docker。

数据目录示例：`/vol1/@appdata/com.m7a.fnos`，实际卷号以登录提示和安装位置为准。

## 首次配置

1. 账号页扫码登录云·星穹铁道
2. 任务页按需打开「加入完整运行」开关
3. 设置 → 运行方式：确认云游戏相关选项
4. 设置 → 游戏与启动：设置游戏刷新时间
5. 设置 → 消息推送：按需添加渠道
6. 运行页或总览点「完整运行」验证一次

## 更新

### 客户端

设置 → 更新 → 客户端更新：

- 从 GitHub Release 检查最新 FPK
- 可下载到 `DATA/updates/`
- 下载后到飞牛应用中心手动安装
- 不在应用内静默升级：`appcenter-cli` 需要 root 权限，面板以 `m7a` 运行

### 原版源码

设置 → 更新 → 检查更新，发现新版本后点「更新源码」。只替换 `src` 代码并重建菜单，不重装 Python、依赖、浏览器和 OCR。

## 定时

定时由 `m7a` 用户的 crontab 执行，和面板进程无关。计划保存在 `schedule.json`，只由用户在计划页保存，更新不会覆盖。

## 安全

安装时可设置面板密码，留空则自动生成。首次运行后，管理员按登录页提示在飞牛文件管理中查看 `initial_password.txt`。迁移或升级保留原密码，不会重新生成。请在「应用设置」修改初始密码。

本次自定义端口适配要求 fnOS 1.2.1200 及以上，安装时可选 1024 至 65535，默认端口 8088。启用网络访问时请注意 IPv6 公网可达风险，建议仅在可信网络内使用，远程访问请使用 VPN 或带 HTTPS 的反向代理。

## 构建

需要 [fnpack](https://developer.fnnas.com/docs/cli/fnpack/)：

```bash
fnpack build --nosign -d .
```

签名发布需要飞牛开发者证书：

```bash
fnpack cert import -key ./developer.key -crt ./developer.crt
fnpack build
```

## 目录

- `manifest`：FPK 元信息
- `cmd/`：安装、启动、停止、卸载回调
- `wizard/install`：安装向导
- `app/panel/`：面板后端、模板、静态资源
- `app/panel/gen_schema_runtime.py`：从上游源码生成配置菜单
- `ui/`、`config/`：飞牛应用元数据

## 注意事项

- NAS 上不提供本地游戏、启动器、游戏更新/预下载、UAC、桌面分身、解锁帧率、触屏模式、窗口记忆、声音提示、Windows 通知、ADB/模拟器、全局快捷键、多账号轮流
- 云游戏免费时长用尽会中断长任务
- 源码更新只替换 `src`，运行时、浏览器和 OCR 保留
- 本地未签名构建仅供调试，分发时使用开发者证书签名，私钥保存在项目目录之外

## 致谢

本项目基于 [March7thAssistant](https://github.com/moesnow/March7thAssistant) 构建，遵循 GPL-3.0。上游版权归其作者和贡献者所有。

同时感谢：

- [RapidOCR](https://github.com/RapidAI/RapidOCR)：游戏内文字识别
- [Chrome for Testing](https://googlechromelabs.github.io/chrome-for-testing/)：内置浏览器与驱动
- [PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets)：上游界面组件与交互参考
- `ONNX Runtime`、`OpenVINO`：OCR 和模型推理加速

## License

[GPL-3.0](LICENSE)
