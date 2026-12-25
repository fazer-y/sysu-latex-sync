---
name: publish-sysu-paper
description: >-
  Sync local LaTeX edits with SYSU LaTeX (latex.sysu.edu.cn), inspect and reply to review
  comments and tracked changes before editing, publish changes via comment-preserving OT diffs,
  download remote snapshots on conflict, and run remote LaTeX compilation to fetch PDF and logs.
  Use whenever the user asks to check comments, reply or resolve comments, sync, publish, list,
  download, or remotely compile a SYSU LaTeX / Overleaf paper.
---

# 中大 LaTeX 同步发布、评论协作与远程编译（SYSU Paper Sync）

通过 Chrome `background` 传输模式（复用已登录的校园网会话，支持多 Chrome Profile 自动切换；使用期间可关闭论文网页标签页，但必须保持 Chrome 浏览器进程运行）管理本地与 `https://latex.sysu.edu.cn` 的同步、评论协作与远程编译。

## 路径与项目绑定

- **CLI（Windows）**：`$ps = "$env:LOCALAPPDATA\SYSUPaperSync\runtime\Scripts\paper-sync.exe"`
- **MCP（Windows）**：`%LOCALAPPDATA%\SYSUPaperSync\runtime\Scripts\paper-sync-mcp.exe --worktree <本机镜像绝对路径>`
- **已绑定项目**（按本机实际项目填写）：
  - `<项目名称>`：`<本机论文镜像路径>` → `https://latex.sysu.edu.cn/project/<24位项目ID>`

所有命令均输出结构化 JSON，可在镜像目录内直接运行或加 `--worktree <本机镜像路径>` 从任意目录运行。

## 标准协作流程（按顺序执行，不可跳过第 1 步）

### 第 1 步：改稿前先核对连通性、本地差异与评论

```powershell
& $ps --worktree <本机镜像> status --online
& $ps --worktree <本机镜像> local-changes
& $ps --worktree <本机镜像> comments
```

- 确认 `status --online` 返回 `"connection": "ready"`。
- `local-changes` 只读对比本地目录与基线，返回 `modified`、`added`、`missing`、`invalid_utf8`。
- `comments` 默认返回未解决的行内评论（含 `thread_id`、`doc_id`、`file`、起止行列号、划词原文 `quote`、上下文 `context`、消息串 `messages`）及未接受的 Track Changes 修订建议 `changes`。加 `--file <相对路径>` 仅查单文件，加 `--all` 含已解决评论。
- **处理规则**：若 `open_comment_count > 0` 或 `change_count > 0`，先向作者汇总所有未处理评论与修订建议（必要时 `download` 核对远端最新正文），确认后再修改，禁止跳过评论直接改稿覆盖。

### 第 2 步：本地修改与范围核验

完成本地修改后再次运行 `local-changes`，确认 `modified`/`added` 仅包含本轮预期改动且 `invalid_utf8` 为空。

### 第 3 步：按轮发布（OT 增量保留行内评论）

```powershell
& $ps --worktree <本机镜像> publish -- main.tex reference.bib figures/fig1.pdf
```

- 仅传入本轮确认要发布的项目相对路径（严格区分大小写）。
- **评论保护**：已存在的文本文件默认走 Overleaf OT 最小差异补丁（`applyOtUpdate`），自动保留行内评论并跟随平移行列号；带批注文档若 OT 更新失败直接报错 `ot_error`，绝不退回整文件覆盖。新文件与二进制文件走文件上传。
- 发布前后自动做冲突检测与 SHA-256 回读校验，通过后推进基线并自动清理历史批次缓存。

### 第 4 步：回复评论与远程编译验证

1. **回复 / 关闭 / 重开评论**：
   ```powershell
   & $ps --worktree <本机镜像> reply-comment --thread <thread_id> --content "<修改说明>"
   # 仅在作者明确要求时执行，禁止擅自关闭老师评论：
   & $ps --worktree <本机镜像> resolve-comment --thread <thread_id> --doc-id <doc_id>
   & $ps --worktree <本机镜像> reopen-comment --thread <thread_id> --doc-id <doc_id>
   ```
2. **远程编译并下载 PDF / 日志**：
   ```powershell
   & $ps --worktree <本机镜像> compile --pdf <输出.pdf> --log <输出.log>
   ```
   - 编译成功原子写入校验 `%PDF-` 头的 PDF 与日志（编译超时 300s）；失败（退出码 `1`）返回 `compile_failed` 及 `log_tail`。

## 退出码与状态处理

| 退出码 | 常见 `status` | 处理策略 |
| --- | --- | --- |
| `0` | `ok`、`bound`、`listed`、`verified`、`no_local_changes`、`downloaded`、`compiled`、`replied`、`resolved`、`reopened` | 成功 |
| `1` | `compile_failed`、`ot_error`、`service_error`、`transport_error`、`error` | `compile_failed` 看 `log_tail` 修复；发布中断保留 `round` 执行 `resume <round>`；`ot_error` 先核对远端状态再重试 |
| `2` | `conflict`、`incomplete` | `conflict` 报告冲突路径，先 `download <tmp.zip>` 合并再发；`incomplete` 执行 `resume <round>` |
| `3` | `bridge_offline`、`authorization_required`、`project_not_authorized` | 提示保持 Chrome 运行、确认 `latex.sysu.edu.cn` 登录有效或执行 `setup-bridge --project` |
| `5` | `busy` | 同目录有并发发布进程，稍后重试 |

## CLI 与 MCP 接口对照

| 用途 | CLI 命令 | MCP 工具 |
| --- | --- | --- |
| 连通性检查 | `status [--online]` | `publication_status(online)` |
| 本地差异 | `local-changes` | `local_changes()` |
| 远端文件清单 | `list-files` | `list_project_files()` |
| 拉取评论与建议 | `comments [--file <p>] [--all]` | `list_comments(file_path, include_resolved)` |
| 回复评论 | `reply-comment --thread <t> --content <c>` | `reply_comment(thread_id, content)` |
| 解决 / 重开评论 | `resolve-comment` / `reopen-comment` | `resolve_comment` / `reopen_comment` |
| 发布指定文件 | `publish -- <paths...>` | `publish_files(paths)` |
| 续传中断批次 | `resume <round_id>` | `resume_publication(round_id)` |
| 下载远端快照 | `download <out.zip>` | `download_snapshot(output_path)` |
| 远程编译 | `compile [--pdf <p>] [--log <l>]` | `compile_project(pdf_path, log_path)` |

## 首次绑定与重设基线

```powershell
& $ps setup-bridge --project https://latex.sysu.edu.cn/project/<24位项目ID>
& $ps init --project https://latex.sysu.edu.cn/project/<24位项目ID> --worktree <本机镜像目录> --from-remote --transport background
# 合作者或另一台电脑已在远端更新且确认两端一致后，可加 --force 重设基线：
& $ps init --project https://latex.sysu.edu.cn/project/<24位项目ID> --worktree <本机镜像目录> --from-remote --transport background --force
```

## 约束边界

- 本工具只增改指定文件，不自动删除或重命名远端文件；删除/重命名请在网页端操作。
- `compile` 编译网页端设置的默认主文档。
