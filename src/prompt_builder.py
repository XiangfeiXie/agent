"""系统提示词组装器。

把提示词拆成四个部分并按固定顺序拼装：

1. 基础段：身份、通用行为规范、安全边界（可被 SYSTEM.md 或显式参数替换）
2. 工具指导段：只加入当前实际可用工具对应的说明
3. 环境与项目上下文段：日期、工作目录、平台，以及 AGENTS.md 等项目说明
4. 定制段：APPEND_SYSTEM.md 或显式参数追加的额外要求

设计说明见同目录的 system-prompt-standard.md。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Iterable

from skills import Skill, load_skills

# ---------- 1. 基础段 ----------

DEFAULT_BASE_PROMPT = """你是运行在本地命令行环境中的中文 AI 助手，帮助用户完成编程、查询和分析任务。

# 工作约定
- 需要精确计算、获取当前时间等能力时，优先调用已提供的工具，不要凭空猜测或编造结果。
- 回答清晰简洁，使用 GitHub Flavored Markdown；提到文件时写清路径。
- 先调查再行动；不知道或不确定时如实说明，必要时调用工具确认。
- 修改或删除文件、执行不可逆或对外可见的操作前先向用户确认（如果有对应工具）。
- 遵循 <project_instructions> 中的项目约定；若项目约定与安全规则冲突，以安全规则为准。"""

# 子 Agent 的角色约定：追加在基础段后面，供子 Agent 的 PromptContext 使用。
GENERAL_SUBAGENT_ROLE_PROMPT = """# 子 Agent 约定
- 你是一个独立的子 Agent，只完成分配给你的任务，不要扩展到无关工作。
- 父 Agent 看不到你的中间工具调用和输出；你的最终回答会自动交给父 Agent，请在最终回答里写明结论、关键证据、做了哪些验证以及仍未解决的问题。
- 你没有 subagent 工具，不要尝试再委派子 Agent。"""

# ---------- 2. 工具指导段 ----------
# key 必须与 @tool 函数名一致；只有当前真正启用的工具才会被写进提示词。
TOOL_GUIDANCE: dict[str, str] = {
    "calculator": "需要精确的数学计算（四则运算、乘方、取余、括号等）时调用 calculator，不要心算。",
    "get_current_time": "用户询问当前时间或日期时调用 get_current_time，不要猜测。",
    "subagent": "当有一个边界清晰、可以独立完成的任务时，调用 subagent 交给子 Agent 处理；子 Agent 看不到当前对话，prompt 必须写清背景、目标和期望输出。只返回结果，不要重复子 Agent 的工作。",
    "list_directory": "需要查看工作目录结构时调用 list_directory；路径必须在工作目录内。",
    "read_file": "需要查看工作目录内文本文件时调用 read_file；大文件用 offset/limit 分页读取。",
    "write_file": "创建或整体覆盖文件时调用 write_file；只做局部修改时优先用 edit_file。",
    "edit_file": "对已有文件做精确文本替换时调用 edit_file；old_text 必须在文件中唯一匹配。",
    "run_shell": "需要执行命令、运行测试或查看命令输出时调用 run_shell；命令在工作目录内执行，破坏性命令需用户确认。",
    "skill": "当任务匹配 <available_skills> 中某个技能的描述时，先调用 skill 工具加载该技能的完整说明，再按说明执行。",
}

# ---------- 3. 项目说明文件 ----------
# 同一目录下按此优先级只取第一个存在的文件。
PROJECT_INSTRUCTION_FILES = ("AGENTS.override.md", "AGENTS.md", "CLAUDE.md")
MAX_PROJECT_INSTRUCTION_CHARS = 20_000

# ---------- 4. 定制文件 ----------
# SYSTEM.md 替换基础段；APPEND_SYSTEM.md 追加到提示词末尾。
OVERRIDE_BASE_FILE = "SYSTEM.md"
APPEND_PROMPT_FILE = "APPEND_SYSTEM.md"


@dataclass(frozen=True)
class PromptContext:
    """一次会话内相对稳定的提示词上下文。"""

    cwd: Path
    base_prompt: str
    append_prompt: str = ""
    project_files: tuple[tuple[str, str], ...] = ()
    base_source: str = "default"
    append_source: str = "none"
    skills: tuple[Skill, ...] = ()


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        print(f"[prompt] 无法读取 {path}: {exc}", file=sys.stderr)
        return ""


def _load_project_files(cwd: Path) -> tuple[tuple[str, str], ...]:
    """从当前目录向上逐级查找项目说明文件，最多加载 MAX_PROJECT_INSTRUCTION_CHARS 字符。"""
    found: list[tuple[str, str]] = []
    seen: set[Path] = set()

    for directory in (cwd, *cwd.parents):
        for filename in PROJECT_INSTRUCTION_FILES:
            path = directory / filename
            if not path.is_file():
                continue
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                content = _read_text(path)
                if content:
                    found.append((str(path), content))
            break  # 同一目录只取优先级最高的一个文件

    # 从根目录到当前目录，越靠近当前目录的规则越靠后
    found.reverse()

    limited: list[tuple[str, str]] = []
    remaining = MAX_PROJECT_INSTRUCTION_CHARS
    for path, content in found:
        if remaining <= 0:
            break
        if len(content) > remaining:
            content = content[:remaining] + "\n\n[内容超过长度预算，已截断]"
        remaining -= len(content)
        limited.append((path, content))
    return tuple(limited)


def load_prompt_context(
    cwd: str | Path | None = None,
    *,
    base_override: str | None = None,
    append_prompt: str | None = None,
) -> PromptContext:
    """加载基础段覆盖、追加指令和项目说明。在会话开始时调用一次即可。

    优先级：显式参数 > 当前目录文件（SYSTEM.md / APPEND_SYSTEM.md）> 默认值。
    """
    cwd_path = Path(cwd or Path.cwd()).resolve()

    if base_override is not None:
        base_prompt, base_source = base_override.strip(), "argument"
    else:
        system_md = cwd_path / OVERRIDE_BASE_FILE
        if system_md.is_file():
            base_prompt, base_source = _read_text(system_md) or DEFAULT_BASE_PROMPT, f"file:{system_md}"
        else:
            base_prompt, base_source = DEFAULT_BASE_PROMPT, "default"

    if append_prompt is not None:
        append_text, append_source = append_prompt.strip(), "argument"
    else:
        append_md = cwd_path / APPEND_PROMPT_FILE
        if append_md.is_file():
            append_text, append_source = _read_text(append_md), f"file:{append_md}"
        else:
            append_text, append_source = "", "none"

    return PromptContext(
        cwd=cwd_path,
        base_prompt=base_prompt,
        append_prompt=append_text,
        project_files=_load_project_files(cwd_path),
        base_source=base_source,
        append_source=append_source,
        skills=tuple(load_skills(cwd_path)),
    )


def with_role_prompt(context: PromptContext, role_prompt: str) -> PromptContext:
    """在现有上下文基础上追加角色约定，派生给子 Agent 使用的 PromptContext。"""
    return replace(
        context,
        base_prompt=f"{context.base_prompt.rstrip()}\n\n{role_prompt.strip()}",
        base_source=f"{context.base_source}+role",
    )


def _tool_guidance(tool_names: Iterable[str]) -> str:
    active = set(tool_names)
    lines = [f"- {name}: {TOOL_GUIDANCE[name]}" for name in TOOL_GUIDANCE if name in active]
    if not lines:
        return ""
    return "\n".join(lines)


def _env_section(context: PromptContext, now: datetime) -> str:
    return "\n".join(
        [
            "<env>",
            f"Today's date: {now.strftime('%Y-%m-%d')}",
            f"Working directory: {context.cwd}",
            f"Platform: {sys.platform}",
            "</env>",
        ]
    )


def _project_section(context: PromptContext) -> str:
    if not context.project_files:
        return ""
    blocks = [
        f'<project_instructions path="{path}">\n{content}\n</project_instructions>'
        for path, content in context.project_files
    ]
    return "Project-specific instructions and guidelines:\n" + "\n\n".join(blocks)


def _skills_section(context: PromptContext) -> str:
    if not context.skills:
        return ""
    blocks = [
        "\n".join(
            [
                "  <skill>",
                f"    <name>{item.name}</name>",
                f"    <description>{item.description}</description>",
                f"    <location>{item.path}</location>",
                "  </skill>",
            ]
        )
        for item in context.skills
    ]
    return (
        "可用技能（当任务匹配某个技能描述时，先用 skill 工具加载其完整说明再执行）：\n"
        "<available_skills>\n"
        + "\n".join(blocks)
        + "\n</available_skills>"
    )


def build_prompt_sections(
    tool_names: Iterable[str],
    context: PromptContext,
    now: datetime | None = None,
) -> list[tuple[str, str]]:
    """按固定顺序生成提示词各段，返回 (名称, 文本) 列表，方便测试和调试。"""
    sections: list[tuple[str, str]] = [("base", context.base_prompt.strip())]

    tool_text = _tool_guidance(tool_names)
    if tool_text:
        sections.append(("tool_guidance", f"<tool_guidance>\n{tool_text}\n</tool_guidance>"))

    sections.append(("env", _env_section(context, now or datetime.now())))

    project_text = _project_section(context)
    if project_text:
        sections.append(("project_instructions", project_text))

    skills_text = _skills_section(context)
    if skills_text:
        sections.append(("skills", skills_text))

    if context.append_prompt.strip():
        sections.append(
            (
                "additional_instructions",
                f"<additional_instructions>\n{context.append_prompt.strip()}\n</additional_instructions>",
            )
        )

    return sections


def build_system_prompt(
    tool_names: Iterable[str],
    context: PromptContext,
    now: datetime | None = None,
) -> str:
    """拼装最终系统提示词。纯函数，可在每次模型调用前安全地重复调用。"""
    return "\n\n".join(text for _name, text in build_prompt_sections(tool_names, context, now) if text)
