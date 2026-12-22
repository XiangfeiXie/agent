"""演示用工作区工具：目录/文件读写编辑、Shell 和技能加载。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from langchain_core.tools import BaseTool, tool

MAX_OUTPUT_CHARS = 8000
MAX_READ_CHARS = 20_000
MAX_DIR_ENTRIES = 200
MAX_SHELL_TIMEOUT = 120


def _truncate(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    head = max_chars // 2
    tail = max_chars - head
    omitted = len(text) - head - tail
    return f"{text[:head]}\n\n[... 已截断 {omitted} 个字符 ...]\n\n{text[-tail:]}"


def _resolve_in_workspace(root: Path, raw_path: str) -> Path:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = root / candidate
    target = candidate.resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"路径超出工作目录: {raw_path}")
    return target


def make_workspace_tools(cwd: str | Path) -> list[BaseTool]:
    """用当前工作目录构建文件与 Shell 工具（路径限制在工作目录内）。"""
    root = Path(cwd).resolve()

    @tool
    def list_directory(path: str = ".") -> str:
        """列出工作目录下某个目录的内容（目录名带 / 后缀）。"""
        try:
            target = _resolve_in_workspace(root, path)
            if not target.is_dir():
                return f"错误: 不是目录: {path}"
            entries = sorted(target.iterdir(), key=lambda p: p.name.lower())
            if not entries:
                return "（空目录）"
            lines = [
                f"{entry.name}/" if entry.is_dir() else entry.name
                for entry in entries[:MAX_DIR_ENTRIES]
            ]
            if len(entries) > MAX_DIR_ENTRIES:
                lines.append(f"...（共 {len(entries)} 项，仅显示前 {MAX_DIR_ENTRIES} 项）")
            return "\n".join(lines)
        except Exception as exc:  # noqa: BLE001
            return f"列出目录失败: {exc}"

    @tool
    def read_file(path: str, offset: int = 1, limit: int = 200) -> str:
        """读取工作目录内的文本文件，返回带行号的内容；可用 offset/limit 分页。"""
        try:
            if offset < 1 or limit < 1:
                return "错误: offset 和 limit 必须是正整数"
            target = _resolve_in_workspace(root, path)
            if not target.is_file():
                return f"错误: 文件不存在: {path}"
            if target.stat().st_size > 2 * 1024 * 1024:
                return f"错误: 文件过大（超过 2MB），暂不支持一次性读取: {path}"
            try:
                lines = target.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                return f"错误: 不是 UTF-8 文本文件: {path}"
            start = offset - 1
            selected = lines[start : start + limit]
            if not selected:
                return f"（文件共 {len(lines)} 行，offset={offset} 超出范围）"
            numbered = "\n".join(
                f"{start + i + 1}: {line}" for i, line in enumerate(selected)
            )
            end = start + len(selected)
            suffix = "" if end >= len(lines) else f"\n...（共 {len(lines)} 行，可继续用 offset={end + 1} 读取）"
            return _truncate(numbered, MAX_READ_CHARS) + suffix
        except Exception as exc:  # noqa: BLE001
            return f"读取文件失败: {exc}"

    @tool
    def write_file(path: str, content: str) -> str:
        """创建或整体覆盖工作目录内的文件，返回写入的字符数。"""
        try:
            target = _resolve_in_workspace(root, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return f"已写入 {path}（{len(content)} 字符）"
        except Exception as exc:  # noqa: BLE001
            return f"写入文件失败: {exc}"

    @tool
    def edit_file(path: str, old_text: str, new_text: str) -> str:
        """对工作目录内的文件做精确文本替换；old_text 必须唯一匹配，new_text 必须不同。"""
        try:
            if not old_text:
                return "错误: old_text 不能为空"
            if old_text == new_text:
                return "错误: old_text 和 new_text 相同"
            target = _resolve_in_workspace(root, path)
            if not target.is_file():
                return f"错误: 文件不存在: {path}"
            content = target.read_text(encoding="utf-8")
            count = content.count(old_text)
            if count == 0:
                return f"错误: 未在 {path} 中找到 old_text"
            if count > 1:
                return f"错误: old_text 在 {path} 中匹配到 {count} 处，请提供更长的上下文使其唯一"
            target.write_text(content.replace(old_text, new_text, 1), encoding="utf-8")
            return f"已编辑 {path}"
        except Exception as exc:  # noqa: BLE001
            return f"编辑文件失败: {exc}"

    @tool
    def run_shell(command: str, timeout: int = 30) -> str:
        """在项目工作目录中执行 Shell 命令，返回退出码和输出（可能需要用户审批）。"""
        try:
            if not command.strip():
                return "错误: 命令不能为空"
            if timeout < 1 or timeout > MAX_SHELL_TIMEOUT:
                return f"错误: timeout 需在 1-{MAX_SHELL_TIMEOUT} 秒之间"
            completed = subprocess.run(
                command,
                shell=True,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            output = (completed.stdout or "") + (completed.stderr or "")
            return f"exit_code: {completed.returncode}\n{_truncate(output.strip())}"
        except subprocess.TimeoutExpired:
            return f"命令执行超时（{timeout} 秒）"
        except Exception as exc:  # noqa: BLE001
            return f"执行命令失败: {exc}"

    return [list_directory, read_file, write_file, edit_file, run_shell]
