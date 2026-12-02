# Session Naming Plugin for Antigravity

面向 Antigravity App 的会话命名插件，在顶层会话进入任务、发生状态跃迁或收尾时，通过本地 `ConversationService` 自动维护清晰、带状态标识的标题。

## 包含内容

- `rules/AGENTS.md`：极简常驻规则，启用插件后自动对顶层会话生效（默认跳过简单单轮纯问答和 subagent 子会话）。
- `skills/antigravity-session-naming/SKILL.md`：完整命名规范、状态机、主控/协调者（`🕹️` / `🗂️`）交接边界与批量整理流程。
- `skills/antigravity-session-naming/scripts/session_title.py`：零依赖 Python 3 UTF-8 脚本，封装 `GetConversation` / `UpdateConversation` / `ListConversations`，自动跳过子会话、幂等去重、支持 `--sync-tags` 与批量重命名。

## 标题格式

```text
<state> [tags] <mandate> · <focus>
```

| 状态 | 含义 |
| :--- | :--- |
| `🏃` | Agent 正在推进（也可用直观动作 emoji） |
| `🙋` | 等待用户决策、授权或操作 |
| `🕒` | 等待外部系统、构建、评审或时间 |
| `☑️` | 达到约定阶段点，任务暂存 |
| `🏁` | 整体目标已完成（回合结束不等于完成） |
| `🔀` | 未完成工作已移交给确认接手的后继会话 |
| `⏸️` | 用户暂停 |
| `⛔` | 阻塞，暂无可行路径 |
| `⏳` | 已归属队列但尚未开始 |

长期主控/协调会话使用 `🕹️ <范围或名称>`（全局主控）或 `🗂️ <项目或名称>`（项目主控 / `/swarm` 协调者）。

## 安装方式

### 方式一：通过 `plugins.json` 挂载本地克隆（推荐多机同步）

在任意电脑克隆仓库后，编辑 `~/.gemini/config/plugins.json`（不存在则新建），将路径指向仓库的 `plugins` 目录：

```json
{
  "entries": [
    { "path": "/path/to/agent-skills/plugins" }
  ]
}
```

之后在该电脑 `git pull` 即可自动获取插件更新，无需重复安装。

### 方式二：复制到 Antigravity 插件目录

```bash
agy plugin install ./plugins/session-naming
```

安装后可在 Antigravity 的 Customizations 页面一键启用、禁用或卸载。

## 依赖与测试

- Python 3.10+（仅使用标准库，Windows / macOS / Linux 通用）。
- 在仓库根目录运行单测与插件校验：

```bash
python -m unittest discover -s plugins/session-naming/skills/antigravity-session-naming/tests -v
agy plugin validate ./plugins/session-naming --strict
```
