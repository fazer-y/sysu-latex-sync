"""MCP adapter for one explicitly bound manuscript directory."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from paper_sync import find_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", type=Path, required=True)
    args = parser.parse_args()
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError:
        parser.exit(1, "Install the mcp extra with Python 3.10 or newer.\n")
    try:
        root = find_root(args.worktree.expanduser().resolve())
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")
    server = FastMCP("SYSU LaTeX")

    async def invoke(*arguments):
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "paper_sync", "--root", str(root), *arguments,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=dict(os.environ, PYTHONUTF8="1"))
        try:
            output, err = await proc.communicate()
        except asyncio.CancelledError:
            if proc.returncode is None:
                proc.terminate()
                await proc.wait()
            raise
        try:
            return dict(json.loads(output), exit_code=proc.returncode)
        except (ValueError, TypeError):
            detail = (err.decode("utf-8", errors="replace").strip() if err else "") or "The CLI did not return JSON."
            return {"status": "error", "exit_code": proc.returncode, "detail": detail[:500]}

    @server.tool()
    async def publication_status(online: bool = False) -> dict:
        """Show the bound mirror. With online=true, verify access to the school project."""
        return await invoke("status", *(["--online"] if online else []))

    @server.tool()
    async def list_project_files() -> dict:
        """Query file paths and entity types from the bound school project without changing it."""
        return await invoke("list-files")

    @server.tool()
    async def local_changes() -> dict:
        """Compare the local mirror against the last verified baseline without changing anything."""
        return await invoke("local-changes")

    @server.tool()
    async def publish_files(paths: list[str]) -> dict:
        """Publish selected project-relative files after a requested editing round, and verify the remote bytes."""
        if not paths:
            return {"status": "error", "exit_code": 1, "detail": "Select at least one file."}
        return await invoke("publish", "--", *paths)

    @server.tool()
    async def resume_publication(round_id: str) -> dict:
        """Recheck and resume a previously frozen round for this project."""
        return await invoke("resume", round_id)

    @server.tool()
    async def download_snapshot(output_path: str) -> dict:
        """Download the current remote project ZIP to output_path without modifying the local mirror."""
        if not output_path:
            return {"status": "error", "exit_code": 1, "detail": "Provide an output ZIP path."}
        return await invoke("download", output_path)

    @server.tool()
    async def compile_project(pdf_path: str = "", log_path: str = "") -> dict:
        """Compile the bound project on SYSU LaTeX and optionally save the compiled PDF and build log."""
        arguments = ["compile"]
        if pdf_path:
            arguments.extend(["--pdf", pdf_path])
        if log_path:
            arguments.extend(["--log", log_path])
        return await invoke(*arguments)

    @server.tool()
    async def list_comments(file_path: str = "", include_resolved: bool = False) -> dict:
        """Fetch review comments (with file, doc_id, line/col, quoted text, messages) and tracked-change suggestions."""
        arguments = ["comments"]
        if file_path:
            arguments.extend(["--file", file_path])
        if include_resolved:
            arguments.append("--all")
        return await invoke(*arguments)

    @server.tool()
    async def reply_comment(thread_id: str, content: str) -> dict:
        """Reply to an existing review comment thread after addressing the feedback."""
        return await invoke("reply-comment", "--thread", thread_id, "--content", content)

    @server.tool()
    async def resolve_comment(thread_id: str, doc_id: str = "") -> dict:
        """Mark a review comment thread as resolved (only when explicitly requested by the author)."""
        arguments = ["resolve-comment", "--thread", thread_id]
        if doc_id:
            arguments.extend(["--doc-id", doc_id])
        return await invoke(*arguments)

    @server.tool()
    async def reopen_comment(thread_id: str, doc_id: str = "") -> dict:
        """Reopen a previously resolved review comment thread."""
        arguments = ["reopen-comment", "--thread", thread_id]
        if doc_id:
            arguments.extend(["--doc-id", doc_id])
        return await invoke(*arguments)

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
