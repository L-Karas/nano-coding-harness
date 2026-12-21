# arena-live-leaderboard — 抓取 arena.ai 的实时排行榜

面向 `https://arena.ai/leaderboard/<board>` 的抓取工具：**用真实 Chromium 过 Cloudflare，再从 Next.js RSC payload 里取出榜单数据**，产出结构化 JSON + 可读 Markdown。

支持两类榜单，RSC 契约不同，脚本靠字段名自动识别：

**Agent 榜**（`/leaderboard/agent`）

| 数据 | 说明 |
|---|---|
| 全量模型榜 | 全部模型的 `index` 分数、95% CI、排名（当前 78 个） |
| 成本 / 耗时 | 每任务中位成本（P50/P25/P95）、中位耗时 |
| 信号明细 | 每个信号的 index / raw 分数 + 权重（当前 9 个：`Task Completion`、`Praise vs Complaint`、`Steerability` + 6 个 Tool Use 信号） |
| 元数据 | `license`、`org`、会话数、观测数、成本统计窗口、榜单快照时间 `lastUpdated` |
| FAQ | 页面折叠项的完整正文（藏在 JSON-LD `FAQPage` 里） |

**Text 榜**（`/leaderboard/chat/text`，`/leaderboard/text` 会 302 到这里）

| 数据 | 说明 |
|---|---|
| 全量模型榜 | 全部模型的 Bradley-Terry `rating`、95% CI、排名、`votes`（当前 433 个） |
| 成本 | `$/task` 的中位 / P25 / P95（只覆盖部分模型：当前 433 里 140 个） |
| 价目 | 输入 / 输出每百万 token 价格、上下文长度 |
| 元数据 | `category`、`style_control`、`total_votes`、快照时间 `voteCutoffISOString` |
| Pareto | 页面 `Frontier` 卡片展示的点（当前 11 个） |

> 模型数量、信号个数、前沿点数都会随站点更新漂移；上表数字是 2026-12-21 实测值。别把它们写进逻辑，脚本里全是动态读取的。

---

## 为什么不能直接 HTTP 抓

arena.ai 全站走 Cloudflare，四种通道实测：

| 通道 | 结果 |
|---|---|
| `curl` 直连 | ❌ `403 Attention Required!` — **WAF 硬封禁**（CN IP 段），5.9 KB 拒绝页 |
| `curl` 经代理 | ❌ `403 Just a moment...` — 只是 **JS 挑战**，但 curl 不跑 JS |
| `web_extract` 类渲染工具 | ⚠️ 能读首屏，但只渲染卡片，且**数值会偏差**（读到 `$5.91`，真实 DOM `$5.85`） |
| **本目录（真实 Chromium + 代理）** | ✅ 1.1–1.2 MB 完整 DOM，数据全、数值准 |

结论：挑战是在浏览器里跑 JS 完成的，必须真浏览器；直连会挨 WAF 硬封禁，所以还要挂代理。

---

## 文件

| 文件 | 作用 |
|---|---|
| `fetch_leaderboard.sh` | 启动 headless Chromium → 等挑战完成 → 用 CDP 取最终 DOM |
| `cdp_dom.mjs` | CDP 客户端，被上面的脚本调用，一般不用单独跑 |
| `extract_leaderboard.py` | 从 HTML 提取榜单 → `*.json` + `*.md` |
| `example-output.md` | 一份真实产出示例（2026-12-18 快照，78 模型，Agent 榜），用来对照格式 |

---

## 前置条件

- **Windows + Git Bash（MSYS）** — 脚本用到 `cygpath` / `taskkill`
- **Node ≥ 22** — 需要内置 `WebSocket` 与 `fetch`
- **Chromium** — 默认找 `%LOCALAPPDATA%\ms-playwright\chromium-*\chrome-win64\chrome.exe`，或用 `CHROME_BIN` 指定
- **Python ≥ 3.13** — 只用标准库
- **可用代理** — 例如 `http://127.0.0.1:7890`（没有代理时先测 `curl -s -x http://127.0.0.1:7890 https://www.cloudflare.com/cdn-cgi/trace`）

---

## 用法

### 1. 抓页面

```bash
bash examples/arena-live-leaderboard/fetch_leaderboard.sh \
     https://arena.ai/leaderboard/agent \
     temp/agent.html 20 \
     --proxy-server=http://127.0.0.1:7890
```

成功时输出：

```
target: https://arena.ai/leaderboard/agent
waiting 20 s for page settle / challenge...
title: "Agent Arena Leaderboard: AI Agent Rankings & Benchmarks"
href : https://arena.ai/leaderboard/agent
len  : 1152844 -> temp/agent.html
```

**`title` 是成功判据**：出现 `请稍候…` / `Just a moment...` / `Attention Required!` 都算没抓到。

### 2. 提数据

```bash
python examples/arena-live-leaderboard/extract_leaderboard.py temp/agent.html \
       --out-md temp/agent.md --out-json temp/agent.json
```

```
78 models @ 2026-12-18T16:00:00.000Z
  -> temp/agent.md
  -> temp/agent.json
```

Markdown 包含：总榜（78 行）、9 个信号 Top 15、Pareto 前沿、7 条 FAQ。

### 3. Text 榜

同两步，不用改参数——榜单类型自动识别：

```bash
bash examples/arena-live-leaderboard/fetch_leaderboard.sh \
     https://arena.ai/leaderboard/text temp/text.html 20 \
     --proxy-server=http://127.0.0.1:7890
python examples/arena-live-leaderboard/extract_leaderboard.py temp/text.html \
       --out-md temp/text.md --out-json temp/text.json
```

```
433 models @ 2026-12-21T03:00:00.000Z
  -> temp/text.md
  -> temp/text.json
```

Markdown 是：总榜（433 行，带 Rating / CI / votes / $/task / 价目）、Pareto 前沿、FAQ（Text 页没有 FAQPage，会写一行占位）。

### 4. 调试（站点改版时用）

```bash
# 页面里有哪些大 JSON 对象
python .../extract_leaderboard.py page.html --list
# Agent 榜：
#   299,397  snapshot     <- 模型行 + 信号定义
#   193,727  indexBoard   <- Index 分数 + CI + 分信号
#    44,351  costStats    <- 成本/耗时/Token 分位
# Text 榜：
#   227,717  leaderboard        <- 排名 + rating + votes + 价目
#    29,179  initialBattleCost  <- $/task 分位

# 直接看原始对象
python .../extract_leaderboard.py page.html --grab costStats --json
```

---

## 示例输出

[`example-output.md`](example-output.md) 是上面第 2 步的一份真实产出（2026-12-18 快照，78 个模型，335 行）：总榜 → 9 个信号 Top 15 → Pareto 前沿 → FAQ。可直接对照它确认字段含义，不用先跑一遍抓取。

只放了 Markdown 没放 JSON（后者约 115 KB 纯数据），需要时一条命令就能生成：

```bash
python examples/arena-live-leaderboard/extract_leaderboard.py temp/agent.html --out-json temp/agent.json
```

---

## 输出结构（`*.json`）

**Agent 榜**（`board: "agent"`）

```jsonc
{
  "board": "agent",                                // agent | text
  "source": "https://arena.ai/leaderboard/agent",
  "page_title": "Agent Arena Leaderboard: ...",
  "last_updated": "2026-12-18T16:00:00.000Z",     // snapshot.lastUpdated，榜单快照时间（判断新鲜度看这个）
  "cost_window_days": 60,                          // costStats.costWindowDays
  "total_sessions": 5222089,
  "total_observations": 51661353,
  "model_count": 78,
  "signals": [
    // weight=null 表示该信号只统计、不参与 Index 加权（2026-12 实测：没有这种信号，9 个全计入）
    {"name": "Task Completion", "weight": 1, "observations": 2093900, "description": "..."}
  ],
  "models": [
    {
      "rank": 1,
      "model": "Claude Fable 5.2 (Max)",
      "contender": "claude-fable-5.2-max-n8f7",
      "org": "Anthropic",
      "license": "Proprietary",
      "model_url": "https://www.anthropic.com/...",
      "index": 1448.4,
      "ci_lower": 1425.31, "ci_upper": 1471.49,
      "cost_usd_p50": 11.0113, "cost_usd_p25": 3.2843, "cost_usd_p95": 97.3159,
      "time_ms_p50": 1497403,
      "sessions": 15564, "observations": 802966,
      "signals": {"Task Completion": {"index": 1348.4, "raw": 0.229135}, ...}
    }
  ],
  "pareto_frontier": [{"model": "Claude Fable 5.2 (Max)", "index": 1448, "usd": 11.01}, ...],
  "faq": {"@type": "FAQPage", "mainEntity": [...]}
}
```

**Text 榜**（`board: "text"`）

```jsonc
{
  "board": "text",
  "source": "https://arena.ai/leaderboard/chat/text",
  "page_title": "Text Arena: LLM Rankings & AI Model Benchmarks",
  "last_updated": "2026-12-21T03:00:00.000Z",     // leaderboard.voteCutoffISOString
  "category": "overall", "style_control": true,
  "total_votes": 9544044,
  "model_count": 433,
  "total_sessions": null, "total_observations": null,
  "cost_window_days": null,                        // Text 页不公布成本统计窗口
  "signals": [],                                   // Text 榜没有信号体系
  "models": [
    {
      "rank": 1,
      "model": "GPT-6.3 Astra (Max)",
      "contender": "gpt-6.3-astra-max-uaqj",
      "org": "OpenAI", "license": "Proprietary", "model_url": null,
      "rating": 1551.54, "ci_lower": 1541.35, "ci_upper": 1561.73,
      "votes": 5008,
      "cost_usd_p50": 0.1779, "cost_usd_p25": 0.0667, "cost_usd_p95": 1.3851,
      "input_price_per_million": 8, "output_price_per_million": 40, "context_length": 1000000
    }
  ],
  "pareto_frontier": [{"model": "GPT-6.3 Astra (Max)", "index": 1552, "usd": 0.18}, ...],
  "faq": null                                      // Text 页没有 FAQPage
}
```

> - `index`（Agent）/ `rating`（Text）保留 2 位小数，页面显示值是四舍五入后的整数；两者不要混用。
> - Text 榜只有约 1/3 的模型有 `cost_usd_*`（页面 `initialBattleCost` 自己就没给全），缺失为 `null`。

---

## 实时性

- 页面数据由快照时间戳标记（Agent 榜 `snapshot.lastUpdated`，通常是当天一次批量更新；Text 榜 `leaderboard.voteCutoffISOString`），输出里统一叫 `last_updated`。抓取本身是即时的。
- 想持续跟踪，可定时跑这两步并对比 `last_updated`：

```bash
while true; do
  bash fetch_leaderboard.sh https://arena.ai/leaderboard/agent temp/agent.html 20 \
       --proxy-server=http://127.0.0.1:7890 >/dev/null
  python extract_leaderboard.py temp/agent.html --out-json temp/agent.json >/dev/null
  echo "$(date -Iseconds) $(python -c "import json;print(json.load(open('temp/agent.json'))['last_updated'])")"
  sleep 3600
done
```

- 每次抓取会启动/销毁一个 headless Chromium，约 25-35 秒；不要并发太多，容易被 WAF 盯上。

---

## 支持的榜单

| URL | 说明 |
|---|---|
| `/leaderboard/agent` | Agent Arena Index：`index` + 9 个信号（当前 78 模型） |
| `/leaderboard/chat/text` | Text Arena：Bradley-Terry `rating` + votes（当前 433 模型；`/leaderboard/text` 会 302 到这里） |

两类榜单的 RSC 契约完全不同，`detect_board()` 靠字段名自动识别，不需要手选：

| 榜单 | RSC 里必须有的对象 |
|---|---|
| Agent 榜 | `snapshot` + `indexBoard` + `costStats` |
| Text 榜 | `leaderboard` + `initialBattleCost` |

其他 `board` 页面先跑 `--list`：对上上面任意一组的就自动支持；两组都不是，就是契约又变了——
改 `collect_agent()` / `collect_text()`（页面骨架仍可复用：`extract_flight` / `parse_frontier` / `build_markdown`）。

---

## 常见问题

| 现象 | 处理 |
|---|---|
| `title` 是 `请稍候…` / `Just a moment...` | 挑战没跑完：`waitSec` 加到 25-30，确认挂了代理 |
| `title` 是 `Attention Required!` | WAF 硬封禁，换出口；**不要**改成直连 |
| node 无输出，最后 `unsettled top-level await` | 少了 `--remote-allow-origins=*`（Chrome 111+ 的 Origin 校验） |
| HTML 是 0 字节 | 用了 `--dump-dom`，本 build 不支持，必须走 CDP |
| 一堆 `Device or resource busy` | chrome 未退干净就删 profile，脚本已加 `sleep 1`；仍报可忽略 |
| `KeyError: flight 里没有 "snapshot"` | 站点改版：`--list` 看新字段名，改 `collect_agent()` / `collect_text()` |
| `KeyError: 认不出榜单类型` | 该页面两种契约都不匹配（新榜单 / 站点改版），先 `--list` |
| `models` 里有个别 `null` | Text 榜成本数据本来就不全（433 里 140 个），正常 |
| 数值和页面差 0.01 | 页面卡片有自己的取整逻辑；以 DOM 展示值为准，JSON 里是原始分位值 |
| 想清理卡住的浏览器 | **只**用 `taskkill //PID <pid> //T //F`；`taskkill //IM chrome.exe` 会杀掉用户自己的浏览器 |

---

## 已知局限

- 只抓单页最终 DOM，不点分页、不滚动、不展开 "View all" 之外的交互。
- `pareto_frontier` 只覆盖页面 `Frontier` 卡片展示的点（Agent 榜当前 13 个 / Text 榜 11 个），
  不是全部模型的散点坐标。
- Text 榜只有约 1/3 的模型有成本数据；Text 页没有 `FAQPage` 结构化数据（`faq` 为 `null`）。
- 模型详情页（`/leaderboard/agent/models/<slug>`）未抓取。
- 脚本以 Windows 为目标平台；换 Linux/macOS 需替换 `taskkill` / `cygpath`。
