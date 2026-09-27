# Desktop Runtime（开发中）

本文件记录 Local File MCP 的桌面观察与后续桌面控制设计。该能力目前按“观察层”和“动作层”分离，避免把屏幕读取、视觉分析和有副作用的键鼠操作混成一个不可审计的接口。

## 1. 参考项目与可复用思路

### Microsoft UFO²

值得学习的重点不是某个具体点击函数，而是分层：
- UICollector 负责截图、窗口信息、控件树等 observation。
- HostUIExecutor / AppUIExecutor 负责有副作用的 action。
- Windows UIA 与视觉检测可并存，优先结构化控件，必要时回退到像素点击。
- Agent 每个 step 重新观察当前 UI，再决定下一步动作。

这与本项目已有 READ_ONLY / mutation / exec / audit 分层高度兼容。

### computer-use-mcp / RealHands

值得学习：
- screenshot -> think -> action -> fresh screenshot 的短闭环。
- Windows DPI awareness 和“截图坐标 -> 实际桌面坐标”必须作为一等问题处理。
- 多显示器必须显式携带 monitor 信息。
- 截图应主动下采样，降低视觉上下文成本；点击时再映射回真实像素。
- 输入能力必须有 stop / failsafe 机制。

### OpenAdapt

值得学习：
- 屏幕帧与键鼠事件最好共享统一时间基准，后续才能做可靠 replay / demonstration learning。
- 录制层与推理层解耦；原始帧、事件、窗口元数据可以成为后续训练数据。
- 默认本地处理，上传或外发应另设明确边界。

### OmniParser

值得学习：
- 纯截图并不是最终的 screen understanding。
- 可以在截图之上增加 interactive-region detection、OCR、icon caption，再把“像素”变成可引用的候选控件。
- 视觉 grounding 应作为 UIA 的补充后端，而不是替代所有原生 OS 信息。

### win-computer-use

值得学习：
- MSS 用于高频截图，PyAutoGUI/Windows API 用于基础输入。
- pywinauto/UIA 适合做结构化控件检索。
- OCR、模板匹配、坐标边界保护、Emergency Stop 都应独立成层。

## 2. 本项目的 Desktop 分层

建议保持四层：

1. Capture
   - monitor enumeration
   - desktop screenshot
   - downscale
   - virtual desktop / multi-monitor geometry
   - screenshot-space -> desktop-space coordinate mapping

2. Observe
   - cursor position
   - active window / window list（下一阶段）
   - UIA tree（下一阶段）
   - OCR / visual parser（下一阶段）

3. Act
   - mouse move / click / drag / scroll
   - keyboard key / hotkey / text
   - focus / window activation（下一阶段）
   - 每个 action 进入统一 audit

4. Agent loop
   - observe
   - decide
   - execute one bounded action
   - observe again
   - verify state changed as expected

不建议第一版直接做持续视频流。MCP 更适合 bounded snapshot；实时性通过 1~4 Hz 的短轮询和“动作后立即重新截图”获得。需要高 FPS 录制时再增加独立 recorder，而不是把视频流塞进普通 Tool response。

## 3. 当前实现

### core/desktop.py

当前包含：
- MSS 多显示器枚举。
- MSS 当前屏幕捕获。
- Pillow 下采样和 PNG/JPEG 编码。
- screenshot-space 到真实桌面坐标映射。
- PyAutoGUI 基础输入执行器。
- PyAutoGUI corner failsafe。
- stop / clear_stop 软件停止状态。
- mutation audit：记录 action 类型和请求 hash，不记录输入文本明文。
- 中文/Unicode 文本通过临时 clipboard paste，并尝试恢复原剪贴板。

### tools/desktop_observe.py

当前已注册 4 个只读 MCP Tool：
- desktop_monitors
- desktop_cursor_position
- desktop_status
- desktop_screenshot

desktop_screenshot 建议默认 max_dimension=1280。模型需要点击截图中的位置时，应先读取 desktop_monitors 返回的 capture_width / capture_height，并把这两个值作为 source_width / source_height 传给动作层。

## 4. 动作层安全约束

桌面控制的风险显著高于普通文件读写，因此动作 Tool 应满足：

- ToolAnnotations 标记为 non-read-only / non-idempotent。
- 所有输入 action 审计。
- 坐标必须限制在目标 monitor 内。
- 必须保留本地 failsafe。
- 支持明确 stop / clear_stop。
- 默认单步 action，不允许无限循环。
- 文本审计只记录 hash/长度等元数据，不保存明文。
- 对支付、删除、发布、发送等高后果 UI 操作，Agent 层仍应有额外确认策略；Desktop 层只提供机制，不自行判断业务授权。
- 不通过 exec_command 或隐藏 CLI 绕过 Desktop Tool 的控制策略。

## 5. 窗口管理层（已落地）

当前开发树新增 `core/windowing.py` 与 `tools/desktop_windows.py`，直接使用 Win32 `ctypes`，不增加基础依赖：

- `desktop_windows(visible_only, include_untitled, max_results)`：按 top-to-bottom Z-order 枚举顶层窗口，返回 HWND、标题、窗口类、PID/TID、屏幕矩形、最小化/最大化状态与前台标记。
- `desktop_foreground_window()`：读取当前前台窗口及其真实 HWND。
- `desktop_activate_window(hwnd/title, match, restore, timeout_ms)`：按 HWND 或唯一标题选择器激活窗口，标题歧义时拒绝任意选择；默认恢复最小化窗口，并在返回成功前验证目标 HWND 已成为前台。
- `desktop_set_window_bounds(left, top, width, height, hwnd/title, match, restore, timeout_ms)`：直接使用 Win32 `SetWindowPos` 设置顶层窗口外部矩形；可用于解除贴靠、移动和缩放。默认先恢复最小化/最大化窗口，完成后重新读取 `GetWindowRect`，在 2 px 容差内验证实际几何。

窗口激活和窗口几何修改都属于桌面状态变更，使用 `DESKTOP_INPUT` 注解并写入统一 mutation audit。Win32 常规 `SetForegroundWindow` 被前台锁拒绝时，会使用受限的 `AttachThreadInput` 回退，然后再次验证实际前台 HWND。推荐 Agent 先用 `desktop_windows` 获取 HWND，再用 HWND 激活或设置 bounds，避免依赖容易变化的标题文本。

## 6. Windows UIA（已落地）

当前开发树新增独立 `core/desktop_ui.py` 与 `tools/desktop_ui.py`，不与截图或鼠标输入函数耦合：

- `desktop_ui_tree(hwnd, max_depth=4, max_nodes=300)`：返回指定顶层窗口的有界 UIA 控件树，节点带稳定遍历 path、深度、name/control type/automation id、可见/启用状态和可用矩形；`max_depth` 限制为 0..10，`max_nodes` 限制为 1..1000。
- `desktop_find_controls(hwnd, name, control_type, automation_id, match, max_depth, max_results)`：至少需要一个 selector；name 支持 exact/contains，control type 与 automation id 使用 case-insensitive exact match，结果数硬限制为 1..200。
- `desktop_invoke_control(...)`：只在 selector 唯一命中时调用 UIA Invoke pattern；零命中或多命中均拒绝执行。
- `desktop_set_value(...)`：只在 selector 唯一命中时调用 UIA Value.SetValue；value 最长 10000 字符。

两个 UIA mutation Tool 都使用 `DESKTOP_INPUT` 注解并写入统一 mutation audit。请求内容通过 hash 进入审计，Value 文本不作为 audit 明文保存。UIA Tool 自身不做隐式像素 fallback：当目标应用 UIA 信息不足时，Agent 应显式切换到 screenshot grounding + `desktop_control`，从而保留可审计的动作边界。

后端采用 lazy-loaded pywinauto adapter：模块只在首次 UIA 调用时初始化，但 `pywinauto` 现在已进入基础依赖并由 `uv.lock` 固定版本，因此标准部署不再需要额外安装。若运行环境被手工裁剪导致依赖缺失，仍会返回明确的 `DesktopUIBackendUnavailable`。

## 7. 下一阶段：Screen Parser

OmniParser 类能力建议作为可选后端，而不是 core dependency：

desktop_screenshot
    -> parser backend
    -> [{id, bbox, type, text, interactable, confidence}]
    -> Agent 选择 element id
    -> Desktop mapper 转为真实像素
    -> action
    -> fresh screenshot

第一版 parser 可以先做 OCR + 简单 UIA bbox 合并；模型权重和 GPU 推理放到单独 optional package，避免拖慢基础 MCP 启动。

## 8. 实时循环建议

推荐单步协议：

1. desktop_monitors / desktop_windows
2. 优先 desktop_ui_tree / desktop_find_controls
3. UIA 可唯一定位时使用 desktop_invoke_control / desktop_set_value
4. UIA 信息不足时 desktop_screenshot
5. 模型分析当前画面并选择一个 bounded desktop_control action
6. 动作后重新观察 UIA 或 screenshot
7. 比较结果并决定下一步

后续可增加 unchanged-screen hash、局部区域截图、active-window-only capture 来进一步减少延迟和 token 消耗。

## 9. 依赖

基础 Desktop Runtime 已新增：
- mss
- pyautogui
- pyperclip
- pywinauto

普通按键和快捷键优先使用 Windows 原生 `SendInput`（`ctypes`）。`desktop_control(action="type")` 保留插入语义：若当前 focused UIA Value 为空，则直接使用 ValuePattern.SetValue 并读后验证；若当前 Value 非空或控件不支持 ValuePattern，则退回键盘事件派发并保持 `verified=false`。`desktop_control(action="set_value")` 明确表示整值替换，只使用 focused UIA ValuePattern，并要求读后验证成功。这样不会把“API 已接收事件”误报为“目标应用已处理文本”。

这些依赖已进入 pyproject.toml / uv.lock。UIA adapter 仍采用 lazy 初始化，但 `pywinauto` 已是标准安装的一部分。OmniParser/OCR/GPU 模型继续保留为后续 optional backend。

## 10. 当前暴露状态

截至当前开发树，桌面能力共注册 13 个 Tool：8 个只读工具（4 个截图/状态观察工具 + `desktop_windows` + `desktop_foreground_window` + `desktop_ui_tree` + `desktop_find_controls`）和 5 个非只读工具（`desktop_control` + `desktop_activate_window` + `desktop_set_window_bounds` + `desktop_invoke_control` + `desktop_set_value`）。窗口管理继续使用 Win32 `ctypes`；UIA 层使用独立 lazy backend；像素输入与 UIA pattern 不在同一个 Tool 内自动互相降级。所有桌面变更 Tool 使用 non-read-only / non-idempotent 注解并写入 mutation audit。
