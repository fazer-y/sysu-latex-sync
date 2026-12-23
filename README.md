# SYSU Paper Sync

面向 **Coding Agent**（Antigravity、Claude Code、Codex、Cursor 等）的中山大学 LaTeX 平台（`https://latex.sysu.edu.cn`）同步发布与远程编译插件。

让 Agent 在本地编辑论文源码、按需将本轮改动安全同步到学校 LaTeX 服务器与导师/合作者共享，并远程触发编译拉回 PDF 与错误日志。提供 **CLI**、**MCP Server** 与 **Agent Skill** 三种接入方式，所有输出均为结构化 JSON 与明确退出码。

---

## 核心特性

- **复用日常 Chrome 登录态（`background` 模式）**：通过轻量 Chrome MV3 扩展 + Native Messaging 复用已登录的校园网/NetID 会话，无需导出 Cookie，也无需保持项目网页标签页打开。
- **多 Chrome Profile 自动切换**：每个运行中的 Chrome 个人资料独立注册本地管道，自动故障转移并优先路由到已登录学校的可用 Profile。
- **安全同步与回读校验**：
  - 每次 `publish` 仅上传显式指定的文件，保留网页端其余文件和目录，**绝不自动删除远端文件**；
  - 上传前拉取远端源码对比，检测到网页端冲突立即中止并返回 `conflicts`；
  - 上传后重新拉取远端 ZIP 进行 **SHA-256 逐字节回读校验**，校验通过才推进基线并自动清理历史批次缓存；
  - 中断后保留冻结批次，支持 `resume <round>` 幂等续传。
- **远程编译与排错闭环**：`compile` 调用服务端编译（编译超时 300s，管道超时 360s），原子下载 PDF（校验 `%PDF-` 头）与日志；编译失败直接返回 `log_tail` 供 Agent 定位修复。

---

## 快速安装与配置（Windows + Chrome）

> 推荐直接把本仓库目录交给你的 Coding Agent，让它按以下说明执行安装与绑定。

### 1. 安装运行环境并注册 Chrome Native Host

环境要求：Python 3.8+（启用 MCP 需 Python 3.10+），Google Chrome 120+。

克隆仓库并在根目录执行：

```powershell
git clone https://github.com/fazer-y/sysu-latex-sync.git
cd sysu-latex-sync
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -WithMcp
```

可选参数：
- `-ProjectUrl "https://latex.sysu.edu.cn/project/<24位项目ID>"`：安装时顺带授权首个项目（不传也会先注册通用 Native Host 并生成扩展目录）；
- `-PythonExe "<真实python.exe路径>"`：显式指定 Python（脚本已自动跳过 Windows 微软商店 `WindowsApps` 占位符）；
- `-SkillDir "<目录>"` 或 `-SkipSkill`：指定 Skill 安装目录（默认写入 `%USERPROFILE%\.gemini\config\skills\publish-sysu-paper`，若要作为项目级 Skill 可指向 `<论文项目>\.agents\skills\publish-sysu-paper`）。

> 也可以手动安装：`python -m venv "$env:LOCALAPPDATA\SYSUPaperSync\runtime"`，再执行 `pip install --upgrade ".[mcp]"` 与 `paper-sync.exe setup-bridge`。

### 2. 在 Chrome 加载后台扩展（首次只需操作一次）

1. 在日常使用的 Chrome 中登录 `https://latex.sysu.edu.cn`。
2. 打开 `chrome://extensions`，开启右上角 **开发者模式**。
3. 点击 **加载已解压的扩展程序**，粘贴选择目录：
   `%LOCALAPPDATA%\SYSUPaperSync\chrome-extension`
4. 确认扩展显示 **SYSU LaTeX 后台发布 v1.4.0**。

> 升级插件版本前，若 Chrome 正在运行，请先临时停用该扩展或关闭 Chrome，避免 `sysu-paper-native.exe` 被占用；升级完成后在 `chrome://extensions` 点击刷新即可。

### 3. 授权项目并绑定本地论文目录

```powershell
$ps = "$env:LOCALAPPDATA\SYSUPaperSync\runtime\Scripts\paper-sync.exe"
$project = "https://latex.sysu.edu.cn/project/<24位项目ID>"
$worktree = "<本地论文源码目录绝对路径>"

# 1. 授权项目 URL（可对多个项目重复执行，自动追加不覆盖）
& $ps setup-bridge --project $project

# 2. 绑定本地镜像（--from-remote 直接拉取远端源码作为基线；不会覆盖本地文件）
& $ps init --project $project --worktree $worktree --from-remote --transport background

# 3. 验证连通性
& $ps --worktree $worktree status --online
```

返回 `"connection": "ready"` 即配置完成。若之后合作者或另一台电脑更新了远端，确认两端一致后可加 `--force` 重设本地基线：

```powershell
& $ps init --project $project --worktree $worktree --from-remote --transport background --force
```

---

## CLI 接口参考（给 Agent 调用）

所有命令支持全局参数 `--worktree <本地镜像目录>`（或直接在镜像目录内运行）以及 `--root <显式状态目录>`。

| 命令 | 用途 | 关键参数 |
| --- | --- | --- |
| `setup-bridge` | 注册 Chrome Native Host 并可选追加项目白名单 | `[--project <URL>]` |
| `init` | 绑定本地目录与远端项目，建立基线 | `--project <URL>`、`--from-remote` 或 `--baseline <zip>`、`[--worktree <dir>]`、`[--transport background\|https]`、`[--force]` |
| `status` | 查看绑定信息或测试在线连通性 | `[--online]` |
| `local-changes` | 只读对比本地目录与基线 | 返回 `modified` / `added` / `missing` / `invalid_utf8` / `unchanged_count` |
| `list-files` | 查询远端项目文件清单及类型（`doc` / `file`） | 无 |
| `publish` | 冻结本轮指定文件、查冲突、上传并回读校验 | `-- <相对路径1> [相对路径2 ...]`（大小写敏感） |
| `resume` | 续传中断或 `incomplete` 的冻结批次 | `<round_id>` |
| `download` | 原子下载远端最新源码 ZIP（不改本地目录） | `<output.zip>` |
| `compile` | 触发服务端远程编译并下载 PDF / 日志 | `[--pdf <out.pdf>]`、`[--log <out.log>]` |
| `set-transport` | 切换传输模式 | `background \| https` |

### 退出码与 JSON `status` 约定

| 退出码 | 常见 `status` | Agent 处理策略 |
| --- | --- | --- |
| `0` | `ok`、`bound`、`listed`、`verified`、`no_local_changes`、`downloaded`、`compiled` | 成功 |
| `1` | `service_error`、`transport_error`、`compile_failed`、`error` | 编译失败读取 `log_tail` 修复；发布失败保留 `round` 稍后 `resume` |
| `2` | `conflict`、`incomplete` | `conflict` 时报告 `conflicts` 并 `download` 合并；`incomplete` 时执行 `resume <round>` |
| `3` | `bridge_offline`、`authorization_required`、`project_not_authorized` | 提示检查 Chrome 运行状态、登录态，或补执行 `setup-bridge --project` |
| `5` | `busy` | 同目录存在并发发布锁，稍后重试 |

---

## MCP Server 与 Agent Skill 接入

### MCP Server（stdio）

每个 `paper-sync-mcp` 实例绑定一个已 `init` 的本地目录，返回与 CLI 一致的 JSON 并附带 `exit_code`：

```json
{
  "mcpServers": {
    "sysu-paper-sync": {
      "command": "C:/Users/<用户名>/AppData/Local/SYSUPaperSync/runtime/Scripts/paper-sync-mcp.exe",
      "args": ["--worktree", "<本地论文目录绝对路径>"]
    }
  }
}
```

暴露工具：
- `publication_status(online=False)`
- `list_project_files()`
- `local_changes()`
- `publish_files(paths)`
- `resume_publication(round_id)`
- `download_snapshot(output_path)`
- `compile_project(pdf_path="", log_path="")`

### Agent Skill

仓库内置标准 Skill 模板：`skill/publish-sysu-paper/SKILL.md`，安装脚本默认会将其复制为可用 Skill（也可手动放到项目的 `.agents/skills/publish-sysu-paper/SKILL.md`）。

---

## 约束与安全边界

- **只增改，不删除**：不会自动删除或重命名远端文件；删除/重命名请在网页端操作。
- **主文档编译**：`compile` 编译的是中大 LaTeX 网页端设置的默认主文档（Main document）。
- **编码与换行**：常见 LaTeX 文本文件（`.tex`、`.bib`、`.cls`、`.sty` 等）要求 UTF-8，对比与上传时自动将 CRLF 规范化为 LF；二进制文件按原字节传输。
- **纯本地与最小权限**：Chrome 扩展仅申请 `nativeMessaging`、`alarms` 与 `https://latex.sysu.edu.cn/*` 权限；所有项目白名单与本地管道密钥保存在本机 `%LOCALAPPDATA%\SYSUPaperSync\bridge.json`，切勿提交至代码仓库。
- **可选独立 HTTPS 模式**：若持有学校单独开通的邮箱密码账号（非 NetID SSO），可配置 Node 22+ 与 `@aloth/olcli@0.19.0`，运行 `setup-https` / `set-transport https` / `login --email <邮箱>` 在无 Chrome 环境下发布。

---

## License

[MIT](LICENSE)
