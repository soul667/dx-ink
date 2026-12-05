# DX Ink (`dx i` / `dx ink` / `dx pad`)

[![License: MIT](https://img.shields.io/badge/License-MIT-B89B67?style=flat-square&labelColor=121211)](./LICENSE)

**面向 ADHD 大脑与数位板打造的极简 AI 手写脑洞停机坪（Dex 插件）**——沿袭 DX Paper / Obsidian 极简美学，用零摩擦抓笔启动、不切屏盲写、单任务物理暴划与动觉解压锚，替你接住所有杂念与启动阻力。

| DX Paper 主题 | DX Obsidian 主题 |
| :---: | :---: |
| ![DX Ink Paper](./docs/preview-paper.png) | ![DX Ink Obsidian](./docs/preview-obsidian.png) |

---

## 核心 ADHD 工作流设计

1. **停机坪模式（`park` · 默认）**：工作时突然冒出“查个资料 / 买东西 / 灵感点子”，绝不 Alt+Tab 切浏览器。按 `Super+Shift+I` 秒呼手写板，潦草涂下念头按 `Enter`，AI 后台静默识别笔迹、顺手把想查的问题**直接答完放进盲盒**，并自动同步至 `dx-note`（Obsidian Daily Note）与 `dx-todo`，画布立刻清空让你无缝回主线。
2. **2 分钟破冰模式（`start`）**：任务启动瘫痪时，哪怕只在画板上涂黑一团或写两个字，AI 结合**笔迹动力学**（压感、笔速、急转弯凌乱度）识别过载状态，绝不说教，只推送**唯一一件 2 分钟就能开干的超小第一步**。
3. **顶部单任务「物理暴划」**：只读桥接 `dx-todo`，故意屏蔽几百条令人窒息的总待办池，顶部永远只显示**唯一一条焦点任务**。做完后直接用数位笔**横划过去**，触发清脆多巴胺音效 + 粒子飞溅，自动完成待办并计入今日微胜利战报。
4. **🌊 动觉解压锚（`fidget` + `dx i wait`）**：跑编译、等模型、等 AI 回复的 15～60 秒最容易顺手摸手机。执行 `dx i wait -- <长命令>` 会自动切入渐隐光轨涂鸦模式让双手合法解压，命令结束瞬间响铃把你拉回主屏幕。
5. **🔴 屏幕红笔快标（`screen`）**：截取当前屏幕作底图，直接拿红笔圈出看不懂的论文段落或代码按 `Enter`，本地视觉模型一句话讲透。
6. **48 小时无痛自动沉潜**：停机坪盲盒里超过 48 小时未认领的杂念自动归档为 `drifted`（灵感漂流瓶），永不标红报错制造负罪感。

---

## 数位板与快捷键

- **原生 `QTabletEvent` 压感 / 倾角 / 尾端自动橡皮擦**：支持 Wacom / Huion / XP-Pen 等 XInput2 数位板，笔尾倒转自动整笔擦除，笔侧键（右键）直接触发 `⚡ AI 接住`；未插板时也支持鼠标速度拟真压感。
- **拒绝选择困难**：锁定仅两支笔（`1` 墨色 / `2` 红批），无多余笔刷与色盘菜单。

| 按键 | 动作 |
| :--- | :--- |
| `Super+Shift+I` | 全局秒呼 / 隐藏 DX Ink 浮窗 |
| `Enter` / 笔侧右键 | ⚡ AI 接住并后台整理停泊（清空画布） |
| `S` | 仅本地保存笔迹与 PNG（不调 AI） |
| `1` / `2` / `E` | 墨色笔 / 红批笔 / 整笔橡皮擦 |
| `Z` / `C` / `G` | 撤销 / 清空 / 切换点阵・横线・白纸 |
| `T` / `F` / `B` | 切换 Paper ↔ Obsidian / 动觉解压锚 / 开关盲盒抽屉 |
| `Esc` | 立即收起浮窗（保留未写完的笔迹） |

---

## 快速安装与启用（Dex 生态）

```bash
# 1. 安装为 Dex (dx) 插件并启用
dx plugin install ~/project/dx-ink --enable

# 2. 初始化运行时、全局热键 (Super+Shift+I) 与 systemd 常驻守护进程
dx i setup

# 3. 登记进 DexNote Obsidian DX-Registry 图谱
dx doc register dx-ink \
  --name "DX Ink" \
  --summary "ADHD-first AI 数位板手写脑洞停机坪、单任务物理暴划与动觉解压锚" \
  --commands "dx i,dx ink,dx pad" \
  --hotkeys "<Super><Shift>I" \
  --repo "~/project/dx-ink" \
  --consumes "dx-voice,dx-todo,dx-note,aiproxy" \
  --index "ink_pages_db:~/.local/state/dx-ink/ink.db:sqlite+fts5:pages + pages_fts + parked_items + wins" \
  --index "ink_daemon_socket:~/.local/state/dx-ink/daemon.sock:unix-socket:PyQt5 常驻浮窗秒唤与等待完成响铃接口"
```

---

## 常用命令（全系支持 `--json`）

```bash
dx i                        # 秒呼 / 隐藏手写板浮窗
dx i park | start | fidget | screen
dx i inbox [--all] [--json] # 查看停机坪盲盒与 AI 预答
dx i done <id>              # 标记盲盒条目完成并记微胜利
dx i win [--add "..."]      # 查看今日微胜利战报
dx i search "关键词"         # SQLite FTS5 搜索历史手写转写
dx i parse sketch.png       # 命令行调用视觉模型解析手写图
dx i wait -- pytest -q      # 等待命令期间自动切解压锚，结束响铃
dx i tui                    # 打开 Textual 终端盲盒与档案面板
dx i doctor [--json]        # 检查 PyQt5 / 数位板 / 本地 AIProxy 连通性
```

默认自动复用本机 `dx-aiproxy`（`http://127.0.0.1:8317/v1`，免配置读取本地 Key 且绕过系统代理），也可通过 `dx i config set ai_base_url ...` 或环境变量 `DX_INK_API_BASE` / `DX_INK_API_KEY` / `DX_INK_MODEL` 接入任意 OpenAI 兼容视觉模型。

---

## 许可证

[MIT License](./LICENSE)
