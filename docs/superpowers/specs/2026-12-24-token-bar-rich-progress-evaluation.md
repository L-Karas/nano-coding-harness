# 上下文占用条改用 rich progress 的可行性评估（未实施）

- 日期：2026-12-24
- 状态：已结论，**未实施**（仅文档，代码未变更）
- 关联代码：`core/tui/footer.py`（`token_bar_text` / `_dot_cell` / `_FooterBar`）、
  `core/context/session/session.py`（`load_session_tokens`）、`core/tui/ui_textual.py`（`_refresh_footer`）
- 关联文档：`docs/superpowers/specs/2026-10-24-token-bar-dot-matrix-design.md`、`docs/tui.md`、`core/tui/app.css`

## 1. 背景与问题

页脚 `Context Usage:` 占用条的视觉变化为离散跳变，两次更新之间不存在中间状态。设问：能否改用
rich 的 progress 组件，使占用条的变化连续。

## 2. 结论

**改用 rich `ProgressBar` 无法达成目标，效果方向相反。** 其横向粒度较现有盲文点阵粗 4 倍，
且 determinate（总长已知）模式不具备补间动画；`rich.progress.Progress` 依赖 `Live` 自行驱动
刷新循环，无法嵌入 Textual 部件树。

实现连续变化应当**保留盲文点阵并引入补间动画（tween）**。本文仅记录结论与实施路径，不修改代码。

结论已对照官方文档 <https://rich.readthedocs.io/en/latest/progress.html> 复核一次，无变化（见 §7）。

## 3. 证据

| 维度 | `rich.progress_bar.ProgressBar`（rich 15.0.0） | 现实现（盲文点阵） |
|---|---|---|
| 横向粒度 | `complete_halves = int(width * 2 * completed / total)`，字形为 `━` 满格 + `╸` 半格 + `╺` 起边 → **1/2 格** | 每格 8 点（2 列 × 4 行） |
| 20 格档位数 | **40 档（2.5%/档）** | **160 档（0.625%/档）** |
| determinate 动画 | 无 | 无 |
| 动画能力 | 仅 `pulse=True` 或 `total=None` 时按 `monotonic()` 生成扫描式动画（不定进度） | — |
| 颜色 | complete / back / finished 三段 | 按 40% / 80% 阈值绿 → 黄 → 红 |

去重实测（width=20，0–100% 按 0.625% 步进逐一渲染）：

- rich `ProgressBar`：160 次渲染仅产生 **40** 个不同字符串
  （50.0% 与 51.2% 渲染结果相同；52.5% / 53.0% / 53.7% 渲染结果相同）。
- 现 `token_bar_text(1250 * i, 200_000)`：160 次渲染产生 **160** 个不同字符串。

`rich.progress.Progress` 另需 `rich.live.Live` 建立刷新循环完成重绘；Textual 具备自身渲染循环，
且 `Static.update()` 仅接受 renderable，`Live` 无法嵌套进部件树。

## 4. 变化不连续的直接原因

原因在数值更新方式，与字形无关：显示值为**离散更新**。

- token 估算取自 `SessionManager.load_session_tokens()`（读取会话文件 + `estimate_size`），
  仅在回合结束的 `App._refresh_footer()` 与 `_FooterBar` 的 2.0s `set_interval` 轮询时更新。
- 两次更新之间显示值保持不变，更新时一次跨越若干格。0.625% 的粒度仅降低单次跳变幅度，
  不产生可观察的中间状态。

## 5. 实现连续变化的候选方案

| 方案 | 做法 | 取舍 |
|---|---|---|
| **A 补间动画（推荐）** | `_FooterBar` 维护 `_shown_percent` / `_target_percent`，以约 30 Hz 定时器做指数衰减缓动（如 `shown += (target - shown) * 0.35`），误差收敛（\|Δ\| < 0.05%）后 `timer.stop()`；参照 `core/tui/info_panel.py::_sync_anim` 的惰性定时器模式，空闲期不重绘 | 仅修改 `footer.py`；`token_bar_text(tokens, context_length)` 签名与现有测试断言保持不变，另抽出按 float 百分比渲染的内部函数；百分比数值不参与补间（保持显示真实值），仅占用条补间 |
| B 更换字形集 | 八分块 `▏▎▍▌▋▊▉█` 横向填充，同为 0.625% 粒度、无格间距 | 前序 spec 已排除（实心填充）；且**仍需补间动画**方可实现连续变化，仅更换字形集不足以达成目标 |

已排除的方案（备查）：

- `rich.progress_bar.ProgressBar`：粒度退化为 2.5%，determinate 模式无动画。
- `textual.widgets.ProgressBar`：1 格 = 5%，粒度更粗（前序 spec 已记录）。
- 增加条体格数以提高档位数（`TOKEN_BAR_CELLS` 20 → N）：以横向占位换取精度；
  `tests/test_ui_footer_approval_mode.py::test_token_bar_keeps_twenty_cells_at_every_level` 已固定 20 格。

## 6. 实施方案 A 的验证方式

- `uv run pytest tests/test_ui_footer_approval_mode.py -q`（`token_bar_text` 纯函数断言应全部通过，无需改动）
- `uv run pytest tests -q`（基线 1482 passed / 6 skipped）
- `python -m core.tui.ui_textual --smoke`（`smoke/footer.py` 的占用条断言应全部通过）
- 手工验证：回合结束后占用条在 0.3–0.5s 内过渡至新值；空闲期无持续重绘（定时器停止）

## 7. 官方文档复核（2026-12-24）

来源：<https://rich.readthedocs.io/en/latest/progress.html>（Basic usage / Indeterminate progress /
Auto refresh / Columns / Print·log / Customizing / Expand 各节），并与安装版 rich 15.0.0 源码对照。

| 文档要点 | 对本文议题的含义 |
|---|---|
| 「Rich can display **continuously updated** information regarding the progress…」 | 「continuously updated」指**显示端按 `refresh_per_second`（默认 10 次/秒）自动重绘**（见 *Auto refresh* 节），非数值补间。占用条的视觉位置仅在 `update(completed=…)` 时改变；本项目的数值每 2s 更新一次，10 Hz 重绘输出的是同一状态 |
| *Auto refresh*：「set this to something lower than 10 if you know your updates will not be that frequent」 | 官方文档亦指出刷新率应与更新频率匹配；低频更新场景不需要 10 Hz 重绘 |
| *Indeterminate progress*：`total=None` / `start=False` 时「display a pulsing animation」 | 文档列出的**唯一**动画为不定进度的脉冲动画。源码对应 `BarColumn.render → ProgressBar(pulse=not task.started, animation_time=task.get_time())`，`animation_time` 仅在 pulse 分支使用 |
| *Columns*：`BarColumn` = 「Displays the bar」 | 构造参数仅 `bar_width / style / complete_style / finished_style / pulse_style / table_column`（源码签名），无动画、补间或缓动类开关 |
| *Print·log* / *Redirecting stdout·stderr* / *Customizing* / *Nesting*：`Progress` 自带内部 `Console`、默认 `redirect_stdout/redirect_stderr`、依靠 `Live` 刷新 | 该设计假设 rich 独占终端输出区域；Textual 具备自身渲染循环并接管终端输出，二者争用同一输出区域 |
| `Progress.__rich__`（源码）返回 `Group(*get_renderables())` | 技术上可将 `Progress` 作为 renderable 传入 `Static` 并手动调用 `update()` 重绘；该路径仅以表格排版重绘同一条 `━` 占用条，仍为 40 档（§3 实测）、determinate 模式无动画，且需调用方自行驱动 `update()`，不优于现方案 |
| *Expand* / `BarColumn(bar_width=None)` + `table_column=Column(ratio=…)` | 描述撑满终端宽度与按比例分栏；本行展示内容为「固定 20 格 + 后缀百分比与阈值提示」，不适用 |

复核结论：文档未提供任何 determinate 补间能力，且官方语境中的「连续」即指 10 Hz 重绘。
§2 结论、§3 粒度实测、§5 方案 A / B 与推荐意见**均无变化**。
