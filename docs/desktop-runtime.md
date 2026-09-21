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

## 6. 下一阶段：Windows UIA

建议在已落地的窗口管理层之上新增独立 `desktop_ui` 模块，不与截图函数耦合：

- `desktop_ui_tree(hwnd, max_depth, max_nodes)`
- `desktop_find_controls(hwnd, name/type/automation_id)`
- `desktop_invoke_control(...)`
- `desktop_set_value(...)`

实现优先考虑 pywinauto 的 UIA backend。调用策略：
1. 优先 UIA Invoke/Value/Selection 等 pattern。
2. UIA 不可用时再回退截图 grounding + 鼠标。
3. Electron/Canvas/游戏等 UIA 信息贫乏的界面进入 vision fallback。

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

1. desktop_monitors
2. desktop_screenshot
3. 模型分析当前画面
4. 选择一个 bounded action
5. 执行动作
6. 等待 100~500 ms（按应用类型）
7. desktop_screenshot
8. 比较结果并决定下一步

后续可增加 unchanged-screen hash、局部区域截图、active-window-only capture 来进一步减少延迟和 token 消耗。

## 9. 依赖

当前新增：
- mss
- pyautogui
- pyperclip

这些依赖已进入 pyproject.toml / uv.lock。UIA 与 OmniParser 依赖暂不进入基础安装，待对应模块落地后再做 optional dependency group。


## 10. 当前暴露状态

截至当前开发树，桌面能力共注册 9 个 Tool：6 个只读工具（4 个截图/状态观察工具 + `desktop_windows` + `desktop_foreground_window`）和 3 个非只读工具（`desktop_control` + `desktop_activate_window` + `desktop_set_window_bounds`）。`desktop_control` 直接复用 `core/desktop.py` 的输入执行、坐标映射、stop/clear_stop、PyAutoGUI failsafe 与 mutation audit；窗口管理使用 `core/windowing.py` 的 Win32 枚举、前台验证、受限焦点切换以及经验证的 `SetWindowPos` 几何修改。所有桌面变更 Tool 使用 non-read-only / non-idempotent 注解并写入 mutation audit。
