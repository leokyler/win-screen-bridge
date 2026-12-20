# win-screen-bridge

**English** | [简体中文](https://github.com/leokyler/win-screen-bridge/blob/main/README.zh-CN.md)

Capture a Windows application window over HTTP, highlight where a person should click, or send clicks using image coordinates. The service runs on an interactive Windows desktop. The client can run on the same computer, in WSL2, or on another trusted host.

**Each instance binds to one window.** The service locates the window, captures frames, checks whether clicks are allowed, and sends input. Your client interprets each frame, decides what to do, and checks the next frame to verify the result. To use the bridge with another application, select its window and operating modes. Application-specific logic stays in the client.

| Use case | Recommended settings | Client workflow |
|---|---|---|
| Monitoring and OCR | `screen` + `disabled` | Capture frames periodically to read text or detect UI changes |
| Hotkey capture and logging | `--hotkey ctrl+shift+s --click-mode disabled` | Press a dedicated hotkey to persist frames; client long-polls and processes them in order |
| Guided manual clicks | `--click-mode disabled --display-mode overlay` | Highlight controls on the original window while a person operates it |
| Annotated preview | `--click-mode disabled --display-mode preview` | Inspect highlights or a client-rendered PNG in a separate window |
| Fixed-area capture | `region` + `disabled` | Read only a dashboard value or preview pane |
| Desktop UI testing | `screen` + `mouse` | Locate a button in a frame, click it, and check the result |
| Native controls | `window` + `message` | Send messages to a control to test application compatibility |
| Offline client debugging | `--replay` | Run recognition on saved images without interacting with the desktop |

The service returns one frame per request and supports single left or right clicks. For continuous monitoring, request the next frame as needed.

## Quick start

### 1. Install dependencies and find the target window

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) on Windows, open the target application, and run these commands from the project root.

```powershell
uv sync
uv run win-screen-bridge windows
```

The project supports Python 3.11 or later. The default in `.python-version` is 3.14. The `uv sync` command uses `uv.lock` to populate the local `.venv` with runtime and development dependencies, including Pillow and pytest. The `uv run` command uses this environment automatically.

The `windows` command lists each window's handle, client-area origin in screen coordinates, client-area dimensions, and title. The client area displays application content and usually excludes the title bar and borders. Choose a title substring that uniquely identifies the target. The service refuses to start if no window matches or if multiple windows match.

### 2. Start in read-only mode

This example assumes an editor window with `Example.txt` in its title. Replace it with the title substring you found above.

```powershell
uv run win-screen-bridge serve --window "Example.txt" --click-mode disabled
```

The service listens on `http://127.0.0.1:18765` by default. Leave it running and keep the entire target window visible. Open another PowerShell window to check the status and save your first frame. This example assumes a local service with no token configured.

```powershell
$base = "http://127.0.0.1:18765"
Invoke-RestMethod "$base/status"
curl.exe -f "$base/frame" -o frame.png -w "HTTP %{http_code}"
```

If you get `200`, open `frame.png` to check the image. A `204` means no new frame is available. Check whether another window covers the target. In read-only mode, `click_allowed` is `false` and `reason` is `click_disabled`. Frame capture still works.

### 3. Enable clicks if needed

Press Ctrl+C in the service window, then restart with your preferred click mode. The defaults are `screen` and `mouse`, which use the system cursor for clicks.

```powershell
uv run win-screen-bridge serve --window "Example.txt" --click-mode mouse
```

Place the cursor inside the target's client area and make sure the window is unobstructed. Have your client query `/status`, fetch `/frame`, submit image coordinates to `/click`, and fetch another frame to verify the result. If the target closes, restart the service to select a new target. It will never automatically switch to another window with the same title.

Run `uv run win-screen-bridge serve --help` for all options.

## Pausing clicks

Both `mouse` and `message` enforce two safeguards. Neither can be disabled.

1. **Clicks are blocked when another window covers the target.** Even a visible top-level window overlapping one corner blocks clicks. Fixed-region mode checks the entire window bound at startup, including areas outside the selected region.
2. **Clicks are blocked when the system cursor is outside the target area.** The target area is the client area for `screen` and `window`, or the fixed rectangle for `region`. You can still capture frames while the cursor is outside. The service will never pull the cursor back into the area.

Once you remove the obstruction and move the cursor back inside, the next request can proceed. The service discards rejected clicks without queuing or retrying them. **Automated clicks can occur while you work manually inside the target area.** The service does not check keyboard idle time or restore cursor position or focus. In `mouse` mode, clicks move the system cursor and may activate the window.

**Emergency stop** — Hold Esc or F12 until `/status` reports `emergency_stopped: true`. The service polls these keys independently, attempts to release any held mouse button, and keeps blocking clicks after you release the key. Press Ctrl+C and restart the service to clear the stop.

The service checks the visible bounding rectangles of top-level windows, so transparent or irregularly shaped overlays can also block clicks. It checks before moving the cursor and again before pressing the button. Windows can change between a check and input delivery. Do not rely on these checks to protect sensitive desktop operations.

## Capture and click modes

| Option | Behavior |
|---|---|
| `--capture-mode screen` | Captures the client area from the screen and follows the window as it moves. Returns no frame when covered. |
| `--capture-mode window` | Uses PrintWindow to request a rendering of the client area, even when covered. Some applications may return a black image. |
| `--capture-mode region --region X Y W H` | Captures a fixed screen rectangle in physical pixels. Coordinates can be negative. The rectangle stays in place when the window moves. |
| `--click-mode mouse` | Moves the system cursor with easing, pauses, then uses SendInput. The default hold is 35 ms. |
| `--move-ms 300` | Mouse travel time budget (0–1000 ms). Short trips take less time. Longer trips may curve slightly. |
| `--click-delay-ms 55` | Mouse pause before pressing (0–1000 ms, varies by ±20%). |
| `--click-radius 2` | Random mouse offset of 1 to N pixels within the capture area and same native child window (N = 0–32). Falls back to the requested point. Use 0 for exact clicks, especially on small controls sharing a window. |
| `--click-mode message` | Posts button-down and button-up messages to the window or child control at the specified point without moving the cursor. Applications may ignore messages or change focus. There is no fallback to system clicks. |
| `--click-mode disabled` | Blocks automated clicks. Capture, queries and any explicitly enabled display remain available. |
| `--capture-indicator on` / `off` | Marks the capture area on the desktop. On by default for live targets, independent of display mode. |
| `--display-mode disabled` | Default. Rejects caller annotations. The capture indicator remains available. |
| `--display-mode overlay` | Shows a click-through layer on the capture area. Independent of click mode. |
| `--display-mode preview` | Opens a movable, resizable, read-only window. |
| `--preview-base capture` / `blank` | Preview only. Use live frames (default) or a black canvas. |
| `--hotkey COMBO[:LABEL]` | Register a global hotkey (e.g. `ctrl+shift+s` or `alt+1:score`; repeatable) that captures and persists a frame for clients to consume. |
| `--capture-dir DIR` | Custom directory for persisted hotkey captures (requires `--hotkey`). Defaults to `~/.win-screen-bridge/captures`. |

### Capture indicator

A two-pixel outline with heavier corners marks the client area or fixed region. It passes clicks through and is excluded from screenshots. On the original window, caller annotations appear above the outline. Expiring or deleting a hint leaves the outline intact.

| `GET /status` → `indicator_state` | Meaning |
|---|---|
| `idle` | Gray. Bound and waiting for a caller to capture a frame. |
| `active` | Green for two seconds after each successful caller capture. Local preview refreshes and failed captures do not extend this time. |
| `stopped` | Red for 0.8 seconds after Esc/F12, then hidden. Emergency stop still allows `/frame` requests. Exit the service to end access. |
| `hidden` | The target is covered, unavailable, outside the valid region, or the stop signal has faded. When visibility returns, the outline can reappear without restoring old hints. |
| `off` | Disabled with `--capture-indicator off`. |

`capture_indicator` reports the configured setting. `display_visible` tracks only the caller's layer. The outline indicates recent capture activity, not whether a client saved a recording. In `window` mode PrintWindow can still capture a covered target.

The indicator requires Windows 10 version 2004 (build 19041) or later and support for capture exclusion. If initialization fails, the service refuses to start. To run without display windows, use `--capture-indicator off --display-mode disabled`. Replay never opens an indicator. Third-party recording and remote desktop software may show the outline if it ignores capture exclusion.

### Fixed regions and image coordinates

To monitor a 400 × 600 pixel preview pane, first use `windows` to locate the client area. In this example, the entire rectangle from (1100, 160) through (1499, 759) must fit inside it.

```powershell
uv run win-screen-bridge serve --window "Dashboard" --capture-mode region --region 1100 160 400 600 --click-mode disabled
```

The region must fit entirely inside the bound window's client area at startup and during use. If the window moves away, the service stops capturing and clicking that region even if another application takes its place.

**The `--region` option uses screen coordinates. The `/click` endpoint uses coordinates in the original frame.** Here, image position (0, 0) maps to screen position (1100, 160). With clicks enabled, submit `{"x": 42, "y": 70}` to click screen position (1142, 230). If you resize the image for recognition, convert the coordinates back to the original image dimensions before submitting them.

## Highlighting a manual click

Start the bridge with both options below. **The default click mode is still `mouse`.** Both display modes require Windows 10 version 2004 or newer and the ability to exclude the display window from capture. If initialization fails the service refuses to start. Replay cannot use either mode.

```powershell
uv run win-screen-bridge serve --window "Example.txt" --click-mode disabled --display-mode overlay
```

From another terminal, highlight a point for three seconds. Use original frame pixels, just like `/click`. The user clicks directly in the application, even on a colored part of the overlay. The layer does not take focus, move the cursor or report manual clicks.

```powershell
$base = "http://127.0.0.1:18765"
Invoke-RestMethod "$base/display" -Method Post -ContentType "application/json" -Body '{"x":42,"y":70}'
```

For multiple highlights, send a JSON object with 1–128 shapes. A `point` draws a 33 × 33 outline centered at (x, y), clipped to the frame. A `rect` starts at its top-left pixel and must fit entirely inside the frame. Use integers for pixel coordinates, sizes and stroke width (1–32, default 3). Colors use `#RRGGBB` or `#RRGGBBAA` (default `#00FF88`).

```json
{
  "ttl_ms": 5000,
  "shapes": [
    {"type": "rect", "x": 120, "y": 240, "width": 80, "height": 50, "color": "#FFAA00", "stroke": 3},
    {"type": "point", "x": 42, "y": 70}
  ]
}
```

For custom artwork, upload a single PNG matching the current frame dimensions exactly. Draw arrows, labels or a dimming mask on a transparent canvas in your client. Opaque pixels hide the underlying UI but still pass clicks through. Only grant display access to trusted callers.

```powershell
curl.exe -f -H "Content-Type: image/png" --data-binary "@overlay.png" "$base/display?ttl_ms=5000"
# Clear early if the user has finished.
Invoke-RestMethod "$base/display" -Method Delete
```

Each successful POST replaces the entire layer. Set `ttl_ms` once, in the query string or JSON body (1–60000 ms, default 3000). The layer follows the client area in `screen` and `window` modes. A fixed `region` stays at its screen coordinates. The service clears the layer on expiry, capture size changes, loss of the target, occlusion, an invalid region, emergency stop or shutdown. After clearing, send a fresh layer to display another hint. Esc/F12 blocks new layers until restart.

The overlay is excluded from `/frame`. Only this instance's own overlay is ignored by occlusion checks. Other windows still trigger the usual safeguards. A hint can appear while the cursor is outside the target. The click guards remain unchanged.

## Independent preview

```powershell
uv run win-screen-bridge serve --window "Example.txt" --click-mode disabled --display-mode preview
```

The preview opens without taking focus. Move it beside the application or to a second monitor. Use the same JSON and PNG requests shown above. The preview scales the combined image to fit, preserving its aspect ratio. Keep using original frame pixels for coordinates and PNG dimensions. Click the original application to operate it. The preview never forwards input.

- **Live frames** (`--preview-base capture`, default) refresh up to eight times per second, independently of HTTP requests. The preview goes black while waiting for a usable frame. In `screen` and `region` modes, other windows covering the target interrupt capture and clear hints. The preview itself is excluded from capture, but overlapping the target still blocks automated clicks. `window` mode uses the usual PrintWindow behavior.
- **Client-rendered view** (`--preview-base blank`) skips background capture. Draw on black using JSON or send a complete PNG. The canvas still follows the bound capture dimensions. The target may be covered, but must remain available.

Expiry and `DELETE /display` clear the annotation and leave the base visible. Closing the preview hides it until the next successful POST. Minimizing pauses refresh and clears the hint. A changed capture size, lost target, invalid region or emergency stop also clears the hint. Esc/F12 stops preview refresh until restart. `/frame` always returns the original capture.

## Hotkey-triggered persistent captures

Use `--hotkey` to register one or more dedicated key combinations (each must include at least one of `ctrl`, `alt`, `shift`, or `win`, and cannot use the reserved emergency-stop keys `esc` or `f12`). If a hotkey is already registered by another application, the service refuses to start so you can explicitly pick another combination.

```powershell
uv run win-screen-bridge serve --window "Example.txt" --click-mode disabled --hotkey "ctrl+shift+s" --hotkey "alt+1:score"
```

Each hotkey press captures a frame and persists it as a PNG file alongside an append-only `index.jsonl` in `~/.win-screen-bridge/captures` (override with `--capture-dir`). Capture IDs continue monotonically across restarts. Successful hotkey captures light up the capture indicator for two seconds; failed captures (such as an occluded target) are not saved, update `status.capture_store.last_error`, print to stderr, and emit a system alert beep.

Clients consume captures sequentially via long polling on `GET /captures/next`, without needing to expose a port on the client side.

```powershell
$base = "http://127.0.0.1:18765"
# Wait for the next new hotkey capture (after_id=latest skips prior captures)
curl.exe -f -D - "$base/captures/next?after_id=latest&wait_ms=30000" -o capture.png
```

## Access control

Keep the loopback address for local access. Try it first with WSL2 mirrored networking as well. Binding to a non-loopback address requires a bearer token. Set it via `WIN_SCREEN_BRIDGE_TOKEN` or `--token`. You can also enable authentication locally. Once enabled, every endpoint requires `Authorization: Bearer <token>`.

```powershell
# First set WIN_SCREEN_BRIDGE_TOKEN in this process to a securely generated random token.
uv run win-screen-bridge serve --window "Target title" --host 0.0.0.0 --port 18765
```

Binding to `0.0.0.0` listens on all IPv4 interfaces. Prefer a specific interface address and restrict source addresses in your firewall. The service uses plain HTTP, so tokens, window titles, and frames travel unencrypted. Use an encrypted tunnel across untrusted networks. Never expose the service directly to the public internet.

## HTTP API

| Route | Response or behavior |
|---|---|
| `GET /health` | Reports service availability, version, bound target, and emergency stop state. The service can remain online after the target closes. |
| `GET /status` | For a live window, also reports `target_available`, `area`, `capture_mode`, `click_mode`, `click_allowed`, and `reason`. If the target is unavailable, `ok` is false. |
| `GET /windows` | Lists titles, handles, client-area origins, and dimensions for all visible windows, including other applications. |
| `GET /frame?format=png` | Returns PNG by default. Use `format=jpeg&quality=85` for JPEG. Headers include `X-Frame-Width`, `X-Frame-Height`, and `X-Emergency-Stop`. If no frame is available, returns 204 with the emergency stop header. |
| `GET /captures/next?after_id=0&wait_ms=30000` | Long-polls for the next persisted hotkey capture (`after_id` also accepts `latest`; `wait_ms` is `0`–`60000`; supports `format` and `quality`). Returns 204 with `X-Last-Capture-Id` on timeout, or 200 with image bytes and `X-Capture-Id`, `X-Captured-At`, `X-Capture-Hotkey`, `X-Capture-Label`, `X-Capture-Missed`, `X-Frame-Width`, `X-Frame-Height`, and `X-Emergency-Stop`. |
| `GET /captures?after_id=0&limit=50` | Lists persisted hotkey capture metadata (`limit` `1`–`500`) and `last_id`. |
| `GET /captures/{id}?format=png` | Fetches a specific persisted capture by ID (supports `format` and `quality`). Returns 404 if unknown, or 410 if the PNG file was removed from disk. |
| `POST /click` | Requests one click. Requires an `application/json` body of at most 4096 bytes. |
| `POST /display` | Replace the layer using `application/json` (up to 64 KiB) or `image/png` (up to 16 MiB). Maximum 36 million pixels. |
| `DELETE /display` | Clear the layer, even if already empty. Send no body. |

For a live target, `GET /status` includes `display_mode`, `preview_base` (null outside preview) and `display_visible` (whether a caller's layer is displayed, independent of the base). Display requests return `200` with `{"ok":true}` on success. Check `reason` on failure. Invalid data or mismatched PNG dimensions return 400, disabled display 409, excess bytes 413 and unsupported media 415. A busy display, emergency stop, unavailable target or blocked screen capture returns 503. Fetch a fresh frame before retrying a stale hint.

Up to two PNG bodies can upload at once. Uploads leave the display lock free for JSON hints and clears. A full upload pool or busy renderer returns `503 display_busy`. If another update or clear succeeds during upload, the stale request returns `409 display_superseded`. Discard that request.

### Handling click results

Send JSON like the following to `POST /click`. Choose coordinates from the current frame.

```json
{"x": 42, "y": 70, "button": "left", "label": "confirm"}
```

Both `x` and `y` must be nonnegative integers within the image. The optional `button` defaults to `left` and also accepts `right`. The `label` field is optional. Status reflects only the instant of the query. The service checks conditions again when processing a click.

For a live window, `GET /status` includes the current read-only `mouse_config`. It is null in message and disabled modes. Example with default settings (other fields omitted)

~~~json
{"mouse_config":{"trajectory":"quadratic_bezier","easing":"ease_in_out","move_ms":300,"move_jitter":0.12,"click_radius":2,"click_delay_ms":55,"click_delay_jitter":0.2,"click_hold_ms":35}}
~~~

The jitter values are fractions. Travel time varies by ±12% before applying the cap. The pause varies by ±20% (44–66 ms by default). On success, live `POST /click` responses include the requested and dispatched points in original frame pixels.

~~~json
{
  "ok": true,
  "emergency_stopped": false,
  "requested": {"x": 42, "y": 70},
  "actual": {"x": 43, "y": 69},
  "timing_ms": {"move": 121.3, "delay": 53.1, "hold": 35.4, "total": 211.7}
}
~~~

Times are measured in milliseconds. `total` includes safety checks and input calls through button release, excluding HTTP transport. In message mode, `move` and `delay` are zero and `actual` identifies the point sent to the application. Check a fresh frame to confirm the application responded. Rejected clicks and replay omit these measurements.

**HTTP 200 can still mean a click was rejected.** Check `emergency_stopped` first, then `ok`. For example, moving the cursor outside the target area produces this response.

```json
{"ok": false, "emergency_stopped": false, "reason": "cursor_outside"}
```

| HTTP status or reason | Client action |
|---|---|
| Click response with 200 and `ok: true` | Input was sent. Check the next frame to see whether the application responded. |
| 200 with `emergency_stopped: true` | Stop requesting clicks until the service is restarted locally. |
| `cursor_outside`, `target_covered`, `busy`, `target_changed`, `cursor_moved` | Discard the pending action. When conditions recover, fetch a fresh frame and decide again. |
| `click_disabled`, `move_failed`, `input_failed`, `release_failed` | Check the mode and input permissions. A failed release triggers a persistent emergency stop. Check the mouse button state manually. |
| 400 / 413 / 415 | Check coordinates, body size, and Content-Type. |
| 401 | Check the token. |
| 503 | The target is gone or hidden, the region extends beyond the target, or capture is busy. Check `reason` and query status. |
| 504 | Capture exceeded the 3-second timeout. A new capture cannot start until the previous one exits. Restart the service if it remains stuck. |

## Testing with saved images

Put test images in `.\frames` in filename order, then start a separate replay service. You can also list multiple files after `--replay` in playback order.

```powershell
uv run win-screen-bridge serve --replay .\frames
```

Each `/frame` request reads the next image. After the last image, the service returns 204. During replay, `/click` returns simulated results and `/windows` returns an empty list. Omitting the image path causes an error.

## Running tests

```powershell
uv run pytest -q
```

Tests mock input calls. To verify live Windows capture and display behavior, set `$env:BRIDGE_TEST_WINDOWS = "1"` before running the tests. The tests briefly display small color patches, a click-through layer and a preview window without sending real clicks.

## Future work

Each service currently binds to one window. A future multi-window service could maintain a list of authorized targets, select windows by ID, serialize access to the system mouse, and manage emergency stops centrally. For now, avoid running multiple instances that can control the system mouse at the same time.

## Publishing a release

Pushes to main, pull requests and manual runs test on Windows and build the distributions without publishing. To publish, first verify the [PyPI trusted publisher](https://pypi.org/manage/account/publishing/) for `leokyler/win-screen-bridge`, workflow `publish.yml`, environment `pypi`. Publish a stable GitHub Release from the tested commit with a tag matching the package version (for example, `v0.2.0`). Pushing a tag alone does not upload a package.

## License

[MIT License](https://github.com/leokyler/win-screen-bridge/blob/main/LICENSE)
