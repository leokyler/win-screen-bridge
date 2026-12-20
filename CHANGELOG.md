# Release notes / 版本说明

## 0.3.0 (2026-12-20)

- Added global hotkey capture (`--hotkey COMBO[:LABEL]` and `--capture-dir DIR`) with append-only PNG + `index.jsonl` persistence. Emergency-stop keys (`esc`, `f12`) remain reserved.
- 新增全局热键抓图（`--hotkey COMBO[:LABEL]` 与 `--capture-dir DIR`），支持追加式 PNG 与 `index.jsonl` 持久化存储，急停键（`esc`、`f12`）保持禁用。
- Added authenticated capture endpoints (`GET /captures`, `GET /captures/next` long-polling, and `GET /captures/{id}`) and `hotkeys` / `capture_store` fields in `GET /status`.
- 新增受鉴权保护的抓图接口（`GET /captures`、`GET /captures/next` 长轮询与 `GET /captures/{id}`），并在 `GET /status` 中返回 `hotkeys` 与 `capture_store` 状态。
- Cursor travel and `/click` timing measurements now use `time.perf_counter()` for consistent sub-millisecond accuracy on Windows Python 3.11+.
- 鼠标轨迹步进与 `/click` 耗时统计改用 `time.perf_counter()`，修复 Windows Python 3.11 下 15.6 ms 粗粒度时钟导致的计时偏差。

## 0.2.3 (2026-12-20)

- Live `GET /status` reports `mouse_config`. Successful live `POST /click` responses include `requested`, `actual` and `timing_ms`.
- 连接真实窗口时，`GET /status` 返回鼠标配置，`POST /click` 成功后返回请求坐标、实际发送坐标和各阶段耗时。

## 0.2.2 (2026-12-19)

- Mouse clicks now use eased movement, a short pause and a default 1–2 pixel offset. Use `--move-ms 0 --click-delay-ms 0 --click-radius 0` for immediate, exact clicks.
- 真实鼠标默认平滑移动、短暂停顿并随机偏移 1～2 像素。使用 `--move-ms 0 --click-delay-ms 0 --click-radius 0` 恢复即时精确点击。
- Cursor takeover, target movement or an emergency stop during travel cancels the click. Message mode is unchanged.
- 移动途中手动接管鼠标、目标区域移动或触发急停，都会取消本次点击。后台消息模式保持不变。

## 0.2.1 (2026-12-19)

**Startup change.** Live `serve` sessions now show a topmost, click-through capture outline by default, even with `--display-mode disabled`. The outline requires Windows 10 version 2004 (build 19041) or later and a successful `SetWindowDisplayAffinity` call. If either requirement fails, startup fails. Use `--capture-indicator off --display-mode disabled` to run without display windows. Third-party recorders and remote desktop tools may include the outline if they ignore capture exclusion.

**启动行为变更。** 连接真实窗口时，`serve` 默认显示置顶、鼠标可穿透的捕获框，即使使用 `--display-mode disabled` 也会显示。系统低于 Windows 10 版本 2004（内部版本 19041）或 `SetWindowDisplayAffinity` 调用失败时，服务会拒绝启动。可使用 `--capture-indicator off --display-mode disabled` 在不创建显示窗口的情况下启动。不支持截图排除的录屏或远程桌面软件可能会录入捕获框。

- `overlay` and `preview` accept JSON hints and PNG layers. Expiry now updates `display_visible` after repaint or hide.
- 透明叠层和独立预览均支持 JSON 提示与 PNG 图层。图层到期时，服务在重绘或隐藏后才更新 `display_visible`。
- Slow uploads no longer hold the display lock. A successful update or clear supersedes any older unfinished uploads.
- 慢速上传期间不再占用显示锁。成功更新或清除图层后，之前尚未完成的上传将失效。
