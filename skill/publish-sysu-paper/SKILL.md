---
name: publish-sysu-paper
description: >-
  Publish local LaTeX manuscript edits to SYSU LaTeX (latex.sysu.edu.cn), inspect local changes
  or remote project files, download remote snapshots on conflict, and trigger remote LaTeX
  compilation to download the compiled PDF and build log. Use whenever the user asks to sync,
  publish, list, download, or remotely compile a SYSU LaTeX / Overleaf paper.
---

# 中大 LaTeX 同步发布与远程编译（SYSU Paper Sync）

通过 `background` 传输模式（Chrome 后台扩展复用已登录的学校会话，支持多 Chrome Profile 自动切换）将本地论文修改安全发布到 `https://latex.sysu.edu.cn`，并支持远程编译下载 PDF 与日志。只要普通 Chrome 运行且 `latex.sysu.edu.cn` 登录有效，即可直接调用 CLI 或 MCP。

- **CLI 路径（Windows）**：`%LOCALAPPDATA%\SYSUPaperSync\runtime\Scripts\paper-sync.exe`（PowerShell 用 `& "$env:LOCALAPPDATA\SYSUPaperSync\runtime\Scripts\paper-sync.exe"`）
- **MCP 路径（Windows）**：`%LOCALAPPDATA%\SYSUPaperSync\runtime\Scripts\paper-sync-mcp.exe --worktree <本机镜像绝对路径>`
- **已绑定项目**（按实际项目填写）：
  - `<项目名称>`：`<本机论文镜像路径>` → `https://latex.sysu.edu.cn/project/<24位项目ID>`

---

## 日常使用流程

所有命令既可在镜像目录内直接运行，也可从任意目录加全局参数 `--worktree <本机镜像路径>` 运行。

### 1. 检查连接与本地改动
```powershell
$ps = "$env:LOCALAPPDATA\SYSUPaperSync\runtime\Scripts\paper-sync.exe"
& $ps --worktree <本机镜像> status --online
& $ps --worktree <本机镜像> local-changes
```
- `status --online` 返回 `connection: "ready"` 表示后台桥接与学校登录均有效。
- `local-changes` 只读对比本地镜像与上次校验基线，返回 `modified`、`added`、`missing` 和 `invalid_utf8`。

### 2. 按轮发布本轮修改
```powershell
& $ps --worktree <本机镜像> publish -- main.tex reference.bib figures/result.pdf
```
- 仅传入本轮确认要发布的项目相对路径（注意区分大小写，与磁盘文件名完全一致）。
- **退出码与 JSON `status` 处理**：
  - `0` + `verified`：已上传并重新下载远端源码完成 SHA-256 回读校验，基线已推进，本轮临时包已自动清理。
  - `0` + `no_local_changes`：所选文件与上次已确认版本一致，无需上传。
  - `2` + `conflict`：合作者在网页端修改了同名文件。先报告具体冲突路径，可用 `download` 拉取远端源码合并后再发布：
    ```powershell
    & $ps --worktree <本机镜像> download <临时目录>\remote-snapshot.zip
    ```
  - `2` + `incomplete` 或 `1`（网络/服务错误）：保留返回的 `round`，随后执行：
    ```powershell
    & $ps --worktree <本机镜像> resume <round>
    ```
  - `3`（`bridge_offline` / `authorization_required` / `project_not_authorized`）：提示用户保持普通 Chrome 运行并确认学校登录有效，或为新项目运行 `setup-bridge`。
  - `5`（`busy`）：同一镜像已有并发发布进程，稍后重试。

### 3. 远程编译并下载 PDF / 日志
```powershell
& $ps --worktree <本机镜像> compile --pdf <输出.pdf> --log <输出.log>
```
- 在中大 LaTeX 服务器触发编译（编译超时 300s），成功后原子写入本地 PDF（校验 `%PDF-` 头并返回字节数与 SHA-256）。
- 若编译失败，退出码为 `1`，返回 `status: "compile_failed"` 与 `log_tail`（日志末尾关键报错行），可直接定位并修复 LaTeX 语法错误。

### 4. 查询远端文件清单与评论建议
```powershell
& $ps --worktree <本机镜像> list-files
& $ps --worktree <本机镜像> comments              # 仅未解决评论 + Track Changes 建议
& $ps --worktree <本机镜像> comments --all        # 含已解决评论
& $ps --worktree <本机镜像> comments --file main.tex
```
- `comments` 返回每条评论的文件、起止行列号、划词原文 `quote`、上下文 `context`、消息串 `messages` 以及 Track Changes `changes`。
- 若文档存在未处理的网页端评论或 Track Changes，建议先 `comments` / `download` 核对后再 `publish`，避免整文件替换影响批注定位。

---

## 首次绑定或重设基线

1. 授权该项目 URL 给 Chrome 后台扩展（不覆盖已有项目授权）：
   ```powershell
   & $ps setup-bridge --project https://latex.sysu.edu.cn/project/<24位项目ID>
   ```
2. 绑定本机镜像（可直接 `--from-remote` 自动拉取远端快照作为基线，或用 `--baseline <基线.zip>` 指定本地 ZIP）：
   ```powershell
   & $ps init --project https://latex.sysu.edu.cn/project/<24位项目ID> --worktree <本机镜像目录> --from-remote --transport background
   & $ps --worktree <本机镜像目录> status --online
   ```
3. 若合作者或另一台电脑已在远端更新，确认两端内容一致后可加 `--force` 重设本地基线：
   ```powershell
   & $ps init --project https://latex.sysu.edu.cn/project/<24位项目ID> --worktree <本机镜像目录> --from-remote --transport background --force
   ```
4. 注意：本工具只增改指定文件，**不会自动删除远端文件**；如需删除或重命名远端文件，请在网页端操作。
