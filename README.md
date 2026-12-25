# sysu-latex-sync

面向 Coding Agent 的中山大学 LaTeX（`https://latex.sysu.edu.cn`）本地同步发布与远程编译插件，支持 CLI、MCP Server 与 Agent Skill，所有接口均返回结构化 JSON 与明确退出码。

## 特性

- **复用 Chrome 登录态**：通过 Chrome MV3 扩展与 Native Messaging 复用已登录的校园网会话，无需导出 Cookie，支持多 Chrome Profile 自动切换。
- **冲突保护与回读校验**：仅上传指定文件，绝不自动删除远端文件；上传前查冲突，上传后通过 SHA-256 逐字节回读校验并自动清理历史批次，中断可 `resume` 续传。
- **远程编译**：触发服务端编译（超时 300s，管道 360s）并原子下载 PDF 与日志，编译失败直接返回 `log_tail`。
- **拉取评论与建议**：通过 `comments` / `list_comments` 读取网页端行内评论（文件、行号列号、划词原文、回复串、解决状态）及 Track Changes 修订建议。

## 安装与配置

环境要求：Windows、Python 3.8+（MCP 需 3.10+）、Chrome 120+。可直接把本仓库交给 Coding Agent 按以下步骤执行。

### 1. 安装运行环境

```powershell
git clone https://github.com/fazer-y/sysu-latex-sync.git
cd sysu-latex-sync
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -WithMcp
```

可选参数：
- `-ProjectUrl "<项目URL>"`：安装时顺带授权首个项目
- `-PythonExe "<python.exe路径>"`：显式指定 Python（脚本会自动跳过 `WindowsApps` 占位符）
- `-SkillDir "<目录>"` / `-SkipSkill`：自定义或跳过 Skill 安装

### 2. 加载 Chrome 扩展

1. 在 Chrome 中登录 `https://latex.sysu.edu.cn`。
2. 打开 `chrome://extensions`，开启 **开发者模式**。
3. 点击 **加载已解压的扩展程序**，选择目录 `%LOCALAPPDATA%\SYSUPaperSync\chrome-extension`。
4. 确认显示 **SYSU LaTeX 后台发布 v1.5.0**。

> 升级插件前若 Chrome 正在运行，建议先停用该扩展或关闭 Chrome，升级后在扩展页刷新即可。

### 3. 授权项目并绑定本地目录

```powershell
$ps = "$env:LOCALAPPDATA\SYSUPaperSync\runtime\Scripts\paper-sync.exe"
$project = "https://latex.sysu.edu.cn/project/<24位项目ID>"
$worktree = "<本地论文源码目录绝对路径>"

& $ps setup-bridge --project $project
& $ps init --project $project --worktree $worktree --from-remote --transport background
& $ps --worktree $worktree status --online
```

返回 `"connection": "ready"` 即配置完成。多项目可重复执行 `setup-bridge --project` 追加授权；远端变动后确认两端一致可加 `--force` 重设基线。

## CLI 接口

支持全局参数 `--worktree <本地目录>` 与 `--root <状态目录>`。

| 命令 | 说明 | 参数 |
| --- | --- | --- |
| `setup-bridge` | 注册 Chrome Native Host，可选追加项目白名单 | `[--project <URL>]` |
| `init` | 绑定目录并建立基线 | `--project <URL>`、`--from-remote` 或 `--baseline <zip>`、`[--worktree <dir>]`、`[--transport background\|https]`、`[--force]` |
| `status` | 查看绑定或检测在线连通性 | `[--online]` |
| `local-changes` | 只读对比本地目录与基线 | 返回 `modified` / `added` / `missing` / `invalid_utf8` |
| `list-files` | 查询远端文件清单与类型 | 无 |
| `publish` | 查冲突、上传并回读校验 | `-- <相对路径...>`（区分大小写） |
| `resume` | 续传中断或未完成批次 | `<round_id>` |
| `download` | 下载远端源码 ZIP，不修改本地目录 | `<output.zip>` |
| `compile` | 远程编译并下载 PDF / 日志 | `[--pdf <out.pdf>]`、`[--log <out.log>]` |
| `comments` | 拉取行内评论与 Track Changes 修订建议 | `[--file <相对路径>]`、`[--all]`（含已解决评论） |
| `set-transport` | 切换传输模式 | `background \| https` |

### 退出码

| 退出码 | 常见 `status` | 处理方式 |
| --- | --- | --- |
| `0` | `ok`、`bound`、`listed`、`verified`、`no_local_changes`、`downloaded`、`compiled` | 成功 |
| `1` | `service_error`、`transport_error`、`compile_failed`、`error` | 编译失败看 `log_tail`；发布失败用 `resume <round>` 重试 |
| `2` | `conflict`、`incomplete` | `conflict` 先 `download` 合并；`incomplete` 执行 `resume <round>` |
| `3` | `bridge_offline`、`authorization_required`、`project_not_authorized` | 检查 Chrome 运行状态、登录态或补执行 `setup-bridge --project` |
| `5` | `busy` | 同目录存在并发发布进程，稍后重试 |

## MCP 与 Skill

### MCP Server

每个实例绑定一个已 `init` 的目录，返回与 CLI 一致的 JSON 及 `exit_code`：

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

工具列表：`publication_status`、`list_project_files`、`local_changes`、`publish_files`、`resume_publication`、`download_snapshot`、`compile_project`、`list_comments`。

### Agent Skill

模板位于 `skill/publish-sysu-paper/SKILL.md`，安装脚本默认同步至用户目录，也可放到项目的 `.agents/skills/publish-sysu-paper/SKILL.md`。

## 说明

- 不自动删除或重命名远端文件，此类操作请在网页端完成。
- `publish` 使用整文件上传，若文档存在未解决的行内批注或未接受的 Track Changes，建议先 `comments` / `download` 核对后再发布，避免影响批注定位或覆盖建议。
- `compile` 编译网页端设置的默认主文档；常见 LaTeX 文本要求 UTF-8 并自动规范化 CRLF 为 LF。
- Chrome 扩展仅申请 `nativeMessaging`、`alarms` 与 `https://latex.sysu.edu.cn/*` 权限；本机 `bridge.json` 含管道密钥，切勿提交到仓库。
- 若有校方独立邮箱密码账号，可配合 Node 22+ 与 `@aloth/olcli@0.19.0` 使用 `setup-https` / `set-transport https` / `login` 在无 Chrome 环境下发布。

## License

[MIT](LICENSE)
