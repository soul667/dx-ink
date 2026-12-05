# DX Ink (`dx i` / `dx ink` / `dx pad`)

[![License: MIT](https://img.shields.io/badge/License-MIT-B89B67?style=flat-square&labelColor=121211)](./LICENSE)

**零独立窗口的屏幕原生透明 AI 墨水层（Dex 插件）**——专为 ADHD 大脑与数位板打造。按 `Super+Shift+I` 直接在当前任意软件（IDE、PDF、浏览器、终端）上方落笔写字、圈画提问或划光轨解压；**停笔 1.5 秒自动收墨淡出，瞬间通过 X11 XShape 恢复 100% 鼠标点击穿透**，只在顶边飘过一句不抢焦点的微胶囊结果。

![DX Ink Seamless Screen Overlay](./docs/preview-overlay.png)

---

## 为什么放弃独立白板窗口？

对 ADHD 而言，弹出一个独立的“笔记/画板大窗口”本身就是一次认知打断。DX Ink v0.2 默认采用**无窗口屏幕直写层（Screen-Native Ink Overlay）**：

1. **零窗口直接写在当前屏幕上（`dx i` / `Super+Shift+I`）**：没有标题栏、没有不透明白板遮挡，只在当前光标所在显示器边缘亮起 2px 暖铜微光 + 顶部 32px 极简玻璃微胶囊。双层描边墨水（`1` 猩红批注 / `2` 暖金墨迹）在深色 IDE 与浅色论文上同样清晰锐利。
2. **停笔 1.5s 自动收墨 + 零延迟穿透**：抬笔后顶部微胶囊底边出现一条 2px 收缩细线，停顿 1.5 秒自动收墨（继续落笔立即重置计时；按 `Enter` 或笔侧右键立即收，按 `A` 切换手动）。触发瞬间立刻设置 **X11 XShape 空输入区域**把点击权 0ms 还给原软件，同时墨迹在 360ms 内如水墨般淡出消失。
3. **自动区分「圈屏提问」与「随手停泊杂念」**：自动按笔迹包围盒带上下文裁切并送给本地 `dx-aiproxy` 视觉模型——圈出代码/公式就顺着上下文一句讲透；在屏幕空白处随手涂下杂念就忽略背景直接归档进 `dx-note`（Obsidian Daily Note）与 `dx-todo`，想查的小问题顺手答完塞进盲盒。
4. **顶边微胶囊单任务「物理暴划」**：只读桥接 `dx-todo` 屏蔽庞大待办池，微胶囊里永远只露**唯一一条焦点任务**。直接拿笔**横划过顶边微胶囊**，触发多巴胺粒子与音效并自动 `dx td done`。
5. **🌊 透明桌面解压光轨（`F` / `dx i wait -- <cmd>`）**：等编译、等训练、等 AI 回复的 15～60 秒，直接盯着底下的终端日志在透明屏幕上划出缓缓消散的淡绿光轨与涟漪，双手合法解压不摸手机；命令跑完瞬间自动收层并响铃提醒。
6. **48 小时无痛自动沉潜**：盲盒里 48 小时未认领的杂念静默归档为 `drifted`（灵感漂流瓶），绝不标红制造负罪感。需要独立点阵纸本时仍可随时用 `dx i board` 打开经典 Paper / Obsidian 白板。

---

## 数位板与快捷键

- 原生 PyQt5 **`QTabletEvent`** 支持 Wacom / Huion / XP-Pen 压感、笔杆倾角与**翻转笔尾自动整笔擦除**；未插数位板时自动启用鼠标速度拟真压感。

| 快捷键 / 笔势 | 动作 |
| :--- | :--- |
| `Super+Shift+I` | 在当前光标所在显示器激活 / 收起透明屏幕墨水层 |
| 抬笔停顿 `1.5s` | 自动收墨淡出 + XShape 立即恢复鼠标穿透 + AI 后台整理 |
| `Enter` / 笔侧右键 | 立即收墨（不等 1.5s） |
| 横划顶边微胶囊 | ⚔ 物理暴划完成当前唯一任务 + 多巴胺反馈 |
| `1` / `2` / `E` | 猩红批注墨 / 暖金墨 / 整笔橡皮擦（笔尾翻转自动触发） |
| `A` / `Tab` / `F` | 开关 1.5s 自动收墨 / 切 2 分钟破冰 / 切透明解压光轨 |
| `Z` / `C` / `S` / `Esc` | 撤销 / 清空 / 仅存不调 AI / 取消并立即恢复穿透 |

---

## 快速安装与启用（Dex 生态）

```bash
# 1. 安装为 Dex (dx) 插件并启用
dx plugin install ~/project/dx-ink --enable

# 2. 初始化运行时、全局热键 (Super+Shift+I) 与 systemd 常驻守护进程
dx i setup
```

---

## 常用命令（全系支持 `--json`）

```bash
dx i                        # 秒启 / 收起全屏透明屏幕直写墨水层（Super+Shift+I）
dx i start | fidget         # 直达透明 2 分钟破冰 / 透明解压光轨
dx i board                  # 可选：打开独立 Paper / Obsidian 点阵手写板
dx i inbox [--all] [--json] # 查看停机坪盲盒与 AI 预答
dx i done <id>              # 完成一条盲盒条目并记微胜利
dx i win [--add "..."]      # 查看今日微胜利战报
dx i search "关键词"         # SQLite FTS5 搜索历史手写页与圈屏记录
dx i parse crop.png         # 命令行调用视觉模型解析手写/圈屏图
dx i wait -- pytest -q      # 等待长命令期间在透明桌面划光轨解压，结束响铃
dx i tui                    # 打开 Textual 终端盲盒与档案面板
dx i config set auto_catch_seconds 1.8
dx i doctor [--json]        # 自检 PyQt5 / XShape / 数位板 / 本地 AIProxy
```

<details>
<summary>附：经典独立白板模式预览（dx i board）</summary>

| DX Paper | DX Obsidian |
| :---: | :---: |
| ![DX Ink Paper](./docs/preview-paper.png) | ![DX Ink Obsidian](./docs/preview-obsidian.png) |

</details>

---

## 许可证

[MIT License](./LICENSE)
