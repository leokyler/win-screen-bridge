# win-screen-bridge

[English](README.md) | **简体中文**

通过 HTTP 读取 Windows 应用窗口的画面，按图像坐标高亮提示用户手动点击，或发送鼠标点击。服务运行在 Windows 交互式桌面上，调用程序可以运行在同一台电脑、WSL2 或其他受信任的主机上。

**一个实例绑定一个窗口。** 服务负责定位窗口、截图、校验点击条件和发送输入。调用方负责识别画面、决定下一步操作，并通过新截图确认结果。接入不同应用时，只需要指定窗口和工作模式，业务逻辑保留在调用方。

| 使用场景 | 推荐配置 | 调用方可以做什么 |
|---|---|---|
| 窗口监看、OCR | `screen` + `disabled` | 定时获取应用画面，识别文字或比对界面变化 |
| 热键触发采集与记录 | `--hotkey ctrl+shift+s --click-mode disabled` | 按专用组合键持久化截图，客户端长轮询获取并分析入库 |
| 人工点击引导 | `--click-mode disabled --display-mode overlay` | 在原窗口上标出操作位置，由用户点击 |
| 独立预览 | `--click-mode disabled --display-mode preview` | 在单独的窗口中查看高亮或调用方绘制的 PNG |
| 固定区域采集 | `region` + `disabled` | 只读取仪表盘中的数值区或预览区 |
| 桌面应用界面测试 | `screen` + `mouse` | 根据截图定位按钮，点击后检查界面变化 |
| 原生控件交互 | `window` + `message` | 尝试向目标控件发送消息，验证应用兼容性 |
| 调用方离线调试 | `--replay` | 用已有图片复现识别流程，不操作真实桌面 |

服务支持按请求返回单帧图片以及左键、右键单击。连续观察画面时，由调用方按需请求下一帧。

## 快速开始

### 1. 安装并找到目标窗口

在 Windows 上安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，打开要采集的应用，然后在项目根目录运行以下命令。

```powershell
uv sync
uv run win-screen-bridge windows
```

项目支持 Python 3.11 及以上版本，`.python-version` 默认选择 3.14。`uv sync` 根据 `uv.lock` 同步本地 `.venv`，包括运行依赖 Pillow 和开发依赖 pytest。`uv run` 会使用项目环境，无需手动激活。

`windows` 列出窗口句柄、客户区左上角的屏幕坐标、宽高及标题。客户区是窗口内显示应用内容的部分，通常不含标题栏和边框。选择一段能唯一匹配目标窗口的标题文字。匹配不到或匹配多个窗口时，服务会拒绝启动。

### 2. 以只读模式启动

以下示例假设打开了一个标题包含 `示例文档.txt` 的编辑器窗口。请替换为上一步查到的标题关键字。

```powershell
uv run win-screen-bridge serve --window "示例文档.txt" --click-mode disabled
```

默认监听 `http://127.0.0.1:18765`。保持服务运行，让目标窗口完整可见。另开一个 PowerShell 窗口检查状态并保存第一张截图。下例使用未启用令牌的本机服务。

```powershell
$base = "http://127.0.0.1:18765"
Invoke-RestMethod "$base/status"
curl.exe -f "$base/frame" -o frame.png -w "HTTP %{http_code}"
```

返回 `200` 时打开 `frame.png` 核对画面。返回 `204` 时没有新图，请检查窗口是否被遮挡。只读模式下 `click_allowed` 为 `false`，`reason` 为 `click_disabled`，仍可正常截图。

### 3. 按需启用点击

在服务窗口按 Ctrl+C 退出，再选择点击方式启动。省略模式参数时，默认组合为 `screen` 和 `mouse`，会使用系统光标。

```powershell
uv run win-screen-bridge serve --window "示例文档.txt" --click-mode mouse
```

将鼠标放在目标客户区内，确认窗口没有被遮挡。调用方先查询 `/status`，再获取 `/frame`，按图片内的坐标请求 `/click`，最后重新取图确认结果。目标关闭后服务不会自动绑定另一个同名窗口，需重启服务重新选择目标。

完整参数见 `uv run win-screen-bridge serve --help`。

## 如何暂停点击

两条保护同时适用于 `mouse` 和 `message`，没有单独的开关。

1. **目标窗口被遮挡时禁止点击。** 其他可见顶层窗口即使只盖住一角，也会阻止操作。固定区域模式检查启动时绑定的整个窗口，包括选区外的部分。
2. **系统光标在目标区域外时禁止点击。** `screen` 和 `window` 以客户区为准，`region` 以固定矩形为准。光标在区域外时仍可取图。服务不会主动把区域外的鼠标拉回去。

移开遮挡并把鼠标放回区域后，下一次新请求即可执行。拒绝的点击不会排队或补发。**在目标区域内手动操作时也可能收到自动点击。** 服务不检测键盘空闲时间，不恢复光标或焦点。使用 `mouse` 时，点击会移动系统光标，并可能激活窗口。

**紧急停止**。按住 ESC 或 F12，直到 `/status` 显示 `emergency_stopped: true`。服务独立轮询按键，松键后仍拒绝点击。已按下的按钮会尝试释放。按 Ctrl+C 退出，重启服务才会解除急停。

遮挡判断使用顶层窗口的可见边框矩形，透明或异形浮层也可能触发保护。移动光标前和按下前会分别检查。Windows 窗口变化与输入发送无法原子执行，请勿依赖这些检查保护敏感桌面操作。

## 选择截图和点击方式

| 参数 | 行为 |
|---|---|
| `--capture-mode screen` | 从屏幕读取目标客户区，跟随窗口移动。被遮挡时不返回画面。 |
| `--capture-mode window` | 用 PrintWindow 请求窗口绘制客户区。被遮挡时仍可尝试取图，部分应用可能返回黑屏。 |
| `--capture-mode region --region X Y W H` | 从屏幕读取固定矩形，使用物理像素，可有负坐标。窗口移动时矩形不跟随。 |
| `--click-mode mouse` | 系统光标平滑移动，停顿后用 SendInput 点击，默认按住 35 毫秒。 |
| `--move-ms 300` | 鼠标移动的计划时长上限（0～1000 毫秒）。短距离用时更少，长距离略带弧度。 |
| `--click-delay-ms 55` | 鼠标落点后到按下前的停顿（0～1000 毫秒，上下浮动 20%）。 |
| `--click-radius 2` | 鼠标随机偏移 1～N 像素（N 取 0～32），限捕获区和同一原生子窗口内。找不到合适落点时使用原坐标。多个小按钮共用一个窗口时，建议设为 0 精确点击。 |
| `--click-mode message` | 向命中的窗口或子控件投递按下和释放消息，不移动光标。应用可能忽略消息或改变焦点。失败时不切换为系统点击。 |
| `--click-mode disabled` | 禁止自动点击，仍可截图、查询和使用已开启的显示功能。 |
| `--capture-indicator on` / `off` | 在桌面上标记捕获范围。绑定真实窗口时默认开启，与显示模式独立。 |
| `--display-mode disabled` | 默认拒绝调用方提交的标注，仍可显示捕获框。 |
| `--display-mode overlay` | 在捕获区域上显示可穿透的提示层，与点击模式独立。 |
| `--display-mode preview` | 打开可移动、可调整大小的只读预览窗口。 |
| `--preview-base capture` / `blank` | 仅用于独立预览。可选实时截图（默认）或黑色空白画布。 |
| `--hotkey COMBO[:LABEL]` | 注册全局专用组合键（如 `ctrl+shift+s`、`alt+1:score`），可重复指定。按下时抓图并持久化保存，供客户端按序读取。 |
| `--capture-dir DIR` | 自定义热键截图保存目录（需配合 `--hotkey`）。默认保存到 `~/.win-screen-bridge/captures`。 |

### 捕获框

捕获框用 2 像素细边和加粗的四角标出客户区或固定区域。鼠标可以穿透，截图中不会出现边框。原窗口上的高亮或 PNG 位于边框上方。提示到期或调用 `DELETE /display` 后，捕获框仍会保留。

| `GET /status` 返回的 `indicator_state` | 含义 |
|---|---|
| `idle` | 灰色。已绑定，等待调用方取帧。 |
| `active` | 绿色。每次调用方成功取帧后保持 2 秒，本地预览自动刷新和失败的取帧不会延长时间。 |
| `stopped` | 急停后显示红色 0.8 秒，随后隐藏。急停仍允许访问 `/frame`，如需停止截图访问，请退出服务。 |
| `hidden` | 目标被遮挡、不可用、固定区域失效或急停提示已结束。解除遮挡后，捕获框会恢复，旧高亮不会恢复。 |
| `off` | 已通过 `--capture-indicator off` 关闭。 |

`capture_indicator` 返回配置值，`display_visible` 仅表示调用方的图层是否显示。捕获框能提示近期取帧活动，无法判断调用方是否保存了录像。`window` 模式下，即使窗口被遮挡，PrintWindow 仍有可能取到画面。

捕获框要求 Windows 10 版本 2004（内部版本 19041）或更新系统，并且能够将边框排除在截图之外。初始化失败会拒绝启动。如需完全不创建显示窗口，请使用 `--capture-indicator off --display-mode disabled`。回放模式始终不显示捕获框。不支持截图排除的录屏或远程桌面软件可能会录入捕获框。

### 固定区域与图片坐标

例如，监看应用中一块 400 × 600 像素的预览区。先从 `windows` 找到目标客户区。下例要求屏幕上的 (1100, 160) 至 (1499, 759) 全部落在该客户区内。

```powershell
uv run win-screen-bridge serve --window "仪表盘" --capture-mode region --region 1100 160 400 600 --click-mode disabled
```

区域必须在启动时和使用时都完整位于绑定窗口客户区内。窗口移开后，即使有其他应用占据原位置，也不再截取或操作该区域。

**启动参数 `--region` 使用屏幕坐标，接口 `/click` 使用原始截图内的坐标。** 上例中图片的 (0, 0) 对应屏幕 (1100, 160)。若启用点击，要操作屏幕 (1142, 230)，应提交 `{"x": 42, "y": 70}`。如果识别前缩放了图片，提交前需将坐标换算回原图尺寸。

## 高亮提示用户手动点击

请同时指定以下两个模式。**只开启显示时，默认点击模式仍为 `mouse`。** 透明叠层和独立预览均要求 Windows 10 版本 2004 或更新系统，并且能够将显示窗口排除在截图之外。初始化失败会拒绝启动。回放模式不提供这两种显示方式。

```powershell
uv run win-screen-bridge serve --window "示例文档.txt" --click-mode disabled --display-mode overlay
```

在另一个终端发送坐标，默认高亮 3 秒。坐标与 `/click` 一致，使用原始截图内的像素。用户直接在原应用上操作，即使点击有颜色的部分，鼠标也能穿透。提示层不抢焦点、不移动鼠标，也不回报用户是否点击。

```powershell
$base = "http://127.0.0.1:18765"
Invoke-RestMethod "$base/display" -Method Post -ContentType "application/json" -Body '{"x":42,"y":70}'
```

需要同时提示多个位置时，可提交含 1 到 128 个图形的 JSON。`point` 以 (x, y) 为中心画 33 × 33 像素的方框，靠近边缘时限制在图内。`rect` 以 (x, y) 为左上角，整个矩形必须位于图内。坐标、宽高和线宽均使用整数像素，线宽为 1 到 32，默认 3。颜色支持 `#RRGGBB` 和 `#RRGGBBAA`，默认 `#00FF88`。

```json
{
  "ttl_ms": 5000,
  "shapes": [
    {"type": "rect", "x": 120, "y": 240, "width": 80, "height": 50, "color": "#FFAA00", "stroke": 3},
    {"type": "point", "x": 42, "y": 70}
  ]
}
```

需要自定义图形时，调用方可以在透明画布上绘制箭头、文字、局部遮罩等，上传一张与当前截图宽高完全一致的静态 PNG。不透明像素会遮住下方界面，鼠标仍然会穿透。请只允许受信任的调用方使用显示功能。

```powershell
curl.exe -f -H "Content-Type: image/png" --data-binary "@overlay.png" "$base/display?ttl_ms=5000"
# 用户操作完成后，可以提前清除提示。
Invoke-RestMethod "$base/display" -Method Delete
```

每次成功提交都会替换整个图层。`ttl_ms` 可在查询参数或 JSON 正文中指定一次，范围 1 到 60000 毫秒，默认 3000。`screen` 和 `window` 模式下提示跟随客户区移动，`region` 模式保持固定屏幕坐标。到期、捕获尺寸变化、窗口丢失或被遮挡、区域失效、急停和服务退出都会清除提示。清除后需重新提交才会显示。按 Esc 或 F12 急停后，重启服务才能再次显示。

`/frame` 排除提示层。遮挡检查只忽略当前实例自己的叠层窗口，其他窗口仍会触发原有保护。鼠标在目标区域外时也能显示提示，自动点击保护规则保持不变。

## 独立预览窗口

```powershell
uv run win-screen-bridge serve --window "示例文档.txt" --click-mode disabled --display-mode preview
```

预览启动时不抢焦点，可以拖到原应用旁边或第二块屏幕上。直接复用上面的 JSON 和 PNG 请求即可。窗口会将底图和提示一起等比例缩放，坐标和 PNG 尺寸仍以原始截图为准。请在原应用里操作，预览窗口不会转发点击。

- **实时截图**（默认 `--preview-base capture`）独立于 HTTP 请求，每秒最多刷新 8 次。等待可用画面时预览会变黑。`screen` 和 `region` 模式下，其他窗口遮挡目标会暂停捕获并清除提示。预览自身会从截图中排除，但它挡住原窗口时仍会阻止自动点击。`window` 模式沿用 PrintWindow 的取图行为。
- **调用方绘制**（`--preview-base blank`）使用黑色画布，预览不在后台取帧。可以发送 JSON 图形，也可以上传调用方绘制的完整 PNG。画布尺寸仍由绑定的捕获区域决定。目标可以被遮挡，但必须保持可用。

提示到期或调用 `DELETE /display` 后，窗口保留底图。关闭预览会隐藏窗口，下次成功提交时重新显示。最小化会暂停刷新并清除提示。捕获尺寸变化、目标丢失、区域失效或急停也会清除提示。按 Esc 或 F12 急停后，重启服务才能恢复预览。`/frame` 始终返回原始截图。

## 热键主动抓图与持久化

通过 `--hotkey` 注册一个或多个专用组合键（至少包含 `ctrl`、`alt`、`shift`、`win` 之一，不能使用急停保留键 `esc` 或 `f12`）。如与其他应用热键冲突，服务会在启动时直接报错退出，便于显式更换。

```powershell
uv run win-screen-bridge serve --window "示例文档.txt" --click-mode disabled --hotkey "ctrl+shift+s" --hotkey "alt+1:score"
```

按下热键后，服务自动抓图并以 PNG 和追加式 `index.jsonl` 持久化保存到 `~/.win-screen-bridge/captures`（可用 `--capture-dir` 自定义路径）。重启服务后会延续既有编号，抓图成功时捕获框亮绿 2 秒；窗口被遮挡或失效时不会保存脏图，而是更新 `status.capture_store.last_error`、打印终端提示并发出系统提示音。

客户端通过长轮询 `GET /captures/next` 按 `after_id` 顺序消费，无需客户端监听端口；客户端处理耗时较长或短暂重启期间产生的热键截图都会保留在服务端，按序续传不丢图。

```powershell
$base = "http://127.0.0.1:18765"
# 等待下一张新按热键的截图（after_id=latest 跳过启动前的历史记录）
curl.exe -f -D - "$base/captures/next?after_id=latest&wait_ms=30000" -o capture.png
```

## 访问控制

仅本机访问时建议保留回环地址。WSL2 镜像网络可先尝试该地址。非回环地址必须设置 Bearer 令牌，可用环境变量 `WIN_SCREEN_BRIDGE_TOKEN` 或 `--token`。本机也可启用同样的鉴权。启用后所有接口都需要 `Authorization: Bearer <令牌>`。

```powershell
# 先将安全生成的随机令牌写入当前进程的 WIN_SCREEN_BRIDGE_TOKEN 环境变量
uv run win-screen-bridge serve --window "目标标题" --host 0.0.0.0 --port 18765
```

`0.0.0.0` 监听全部 IPv4 网卡。优先绑定所需的具体地址，并在防火墙中限制来源。服务使用明文 HTTP，令牌、窗口标题和画面均未加密。跨不受信任的网络请使用加密隧道，勿直接暴露到公网。

## HTTP 接口

| 路由 | 返回内容 |
|---|---|
| `GET /health` | 服务是否在线、版本、绑定目标和急停状态。目标关闭时服务仍可在线。 |
| `GET /status` | 连接真实窗口时另含 `target_available`、`area`、`capture_mode`、`click_mode`、`click_allowed` 和 `reason`。目标不可用时 `ok` 为 false。 |
| `GET /windows` | 当前可见窗口标题、句柄和客户区坐标及尺寸。该列表不限于绑定目标。 |
| `GET /frame?format=png` | 返回 PNG，或用 `format=jpeg&quality=85`。响应头含 `X-Frame-Width`、`X-Frame-Height` 和 `X-Emergency-Stop`。无可用画面返回 204 和急停头。 |
| `GET /captures/next?after_id=0&wait_ms=30000` | 长轮询等待下一张热键截图（`after_id` 也支持 `latest`，`wait_ms` 范围 `0`～`60000`，支持 `format`/`quality`）。超时返回 204 和 `X-Last-Capture-Id`；成功返回二进制图片及 `X-Capture-Id`、`X-Captured-At`、`X-Capture-Hotkey`、`X-Capture-Label`、`X-Capture-Missed`、`X-Frame-Width`、`X-Frame-Height`、`X-Emergency-Stop`。 |
| `GET /captures?after_id=0&limit=50` | 返回已持久化热键截图的元信息列表（`limit` 范围 `1`～`500`）和 `last_id`。 |
| `GET /captures/{id}?format=png` | 按编号读取历史热键截图（支持 `format`/`quality`）。编号不存在返回 404，文件已被手动移除返回 410。 |
| `POST /click` | 发送一次点击。请求体必须为 `application/json`，最多 4096 字节。 |
| `POST /display` | 替换图层。支持 `application/json`（最多 64 KiB）和 `image/png`（最多 16 MiB）。画布最多 3600 万像素。 |
| `DELETE /display` | 清除提示，不带请求体。已经清空时重复调用也会成功。 |

连接真实窗口时，`GET /status` 包含显示模式 `display_mode`、预览底图 `preview_base`（非预览模式为 null）和 `display_visible`（是否正在显示调用方的图层，仅显示底图时为 false）。显示请求成功返回 `200` 和 `{"ok":true}`。失败时检查 `reason`。数据无效或 PNG 尺寸不符返回 400，未开启显示返回 409，请求体过大返回 413，类型不支持返回 415。显示繁忙、急停、目标不可用或遮挡导致无法取屏时返回 503。提示可能已失效时，先重新取帧再决定是否提交。

最多同时接收两份 PNG 请求体。上传期间，JSON 提示和清除请求仍可获取显示锁。PNG 上传名额已满或绘制繁忙时返回 `503 display_busy`。如果上传期间另一个请求成功更新或清除了图层，旧请求会收到 `409 display_superseded`，请丢弃该请求。

### 处理点击结果

向 `POST /click` 提交以下 JSON。示例坐标仅用于说明格式，实际值由调用方根据当前截图确定。

```json
{"x": 42, "y": 70, "button": "left", "label": "confirm"}
```

`x`、`y` 必须是图内非负整数。可省略 `button`（默认 `left`，也支持 `right`）和 `label`。状态查询只代表查询瞬间，点击时会重新检查。

连接真实窗口时，`GET /status` 返回当前生效的只读配置 `mouse_config`。在消息模式和禁用点击模式下，该字段为 null。以下示例使用默认配置，省略了其他字段。

~~~json
{"mouse_config":{"trajectory":"quadratic_bezier","easing":"ease_in_out","move_ms":300,"move_jitter":0.12,"click_radius":2,"click_delay_ms":55,"click_delay_jitter":0.2,"click_hold_ms":35}}
~~~

随机浮动以小数表示。移动时长先上下浮动 12%，再应用时长上限。按下前的停顿上下浮动 20%，默认为 44～66 毫秒。连接真实窗口时，`POST /click` 成功后返回请求坐标和实际发送的坐标，两者都以原始截图左上角为原点，单位为像素。

~~~json
{
  "ok": true,
  "emergency_stopped": false,
  "requested": {"x": 42, "y": 70},
  "actual": {"x": 43, "y": 69},
  "timing_ms": {"move": 121.3, "delay": 53.1, "hold": 35.4, "total": 211.7}
}
~~~

各项均为实测毫秒数。`move`、`delay`、`hold` 分别表示移动、按下前停顿和按住的时间。`total` 还包括安全检查和输入调用，计时截至按钮释放，不含 HTTP 传输。消息模式下 `move` 和 `delay` 为 0，`actual` 表示发送给应用的坐标。应用是否响应仍需重新截图确认。点击被拒绝或处于回放模式时，不返回上述执行数据。

**HTTP 200 也可能表示点击被拒绝。** 调用方应优先检查 `emergency_stopped`，再检查 `ok`。例如，光标移出目标区域时会收到以下响应。

```json
{"ok": false, "emergency_stopped": false, "reason": "cursor_outside"}
```

| HTTP 状态或原因 | 调用方处理 |
|---|---|
| 200 且 `ok: true` 的点击响应 | 输入已发送。通过下一帧确认应用是否响应。 |
| 200 且 `emergency_stopped: true` | 停止发起点击，等待本地重启。 |
| `cursor_outside`、`target_covered`、`busy`、`target_changed`、`cursor_moved` | 放弃旧操作，条件恢复后重新取帧、决策。 |
| `click_disabled`、`move_failed`、`input_failed`、`release_failed` | 检查模式或输入权限。释放失败会锁定急停，请人工确认鼠标状态。 |
| 400 / 413 / 415 | 检查坐标、请求体大小和 Content-Type。 |
| 401 | 检查令牌。 |
| 503 | 目标丢失、隐藏、区域超出目标或抓帧繁忙。查看 `reason` 并查询状态。 |
| 504 | 单次取图等待超过 3 秒。旧取图未退出时不再启动新取图，持续卡住可重启服务。 |

## 使用离线图片测试

在 `.\frames` 中放入按文件名排序的测试图片，然后启动独立的回放服务。也可以在 `--replay` 后按顺序列出多个文件。

```powershell
uv run win-screen-bridge serve --replay .\frames
```

每次请求 `/frame` 读取下一张图片，读完后返回 204。回放中 `/click` 只返回模拟结果，`/windows` 返回空列表。省略图片路径会报错。

## 运行项目测试

```powershell
uv run pytest -q
```

测试中的输入调用使用模拟接口。如需验证实际 Windows 取图和显示，可在运行测试前设置 `$env:BRIDGE_TEST_WINDOWS = "1"`，测试会短暂显示小色块、透明提示层和独立预览窗口，不发送真实点击。

## 路线图

当前只支持单服务绑定单窗口。未来有多窗口需求时，可由一个服务维护已授权目标列表，按目标标识选择窗口，并集中管理系统鼠标互斥和急停。当前不建议同时启动多个可操作系统鼠标的实例。

## 发布版本

推送到 main、提交拉取请求或手动运行工作流时，只在 Windows 上测试并构建发行包。首次发布前，在 [PyPI 发布者设置](https://pypi.org/manage/account/publishing/) 中确认仓库为 `leokyler/win-screen-bridge`、工作流为 `publish.yml`、环境为 `pypi`。选择通过测试的提交，创建并发布正式 GitHub Release，标签须与包版本一致，例如 `v0.2.0`。仅推送标签或发布预发行版不会上传到 PyPI。

## 许可证

[MIT 许可证](LICENSE)
