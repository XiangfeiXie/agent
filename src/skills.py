"""极简技能加载器：读取 .agent/skills/<name>/SKILL.md。"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from langchain_core.tools import BaseTool, tool

SKILLS_DIR = Path(".agent") / "skills"
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path
    body: str


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str] | None:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return None

    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if ":" not in line or line[:1].isspace():
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip().strip("\"'")
    body = "\n".join(lines[end + 1 :]).strip()
    return meta, body


def load_skills(cwd: str | Path) -> tuple[Skill, ...]:
    """扫描 <cwd>/.agent/skills/*/SKILL.md，返回合格的技能列表。"""
    root = Path(cwd).resolve() / SKILLS_DIR
    if not root.is_dir():
        return ()

    skills: list[Skill] = []
    for skill_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            continue
        try:
            raw = skill_md.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[skills] 无法读取 {skill_md}: {exc}", file=sys.stderr)
            continue
        parsed = _parse_frontmatter(raw)
        if parsed is None:
            print(f"[skills] 跳过 {skill_md}: 缺少 --- frontmatter ---", file=sys.stderr)
            continue
        meta, body = parsed
        name = meta.get("name") or skill_dir.name
        description = meta.get("description", "").strip()
        if not SKILL_NAME_RE.match(name):
            print(f"[skills] 跳过 {skill_md}: 非法技能名 {name!r}", file=sys.stderr)
            continue
        if not description:
            print(f"[skills] 跳过 {skill_md}: 缺少 description", file=sys.stderr)
            continue
        skills.append(
            Skill(
                name=name,
                description=description,
                path=skill_md.resolve(),
                body=body,
            )
        )
    return tuple(skills)


def make_skill_tool(skills: tuple[Skill, ...]) -> BaseTool:
    """创建 skill 工具：按名称加载一个可用技能的完整正文。"""

    @tool
    def skill(name: str) -> str:
        """加载一个可用技能的完整说明。只能使用 <available_skills> 列表中列出的技能名。"""
        for item in skills:
            if item.name == name:
                return f'<skill_content name="{item.name}">\n{item.body}\n</skill_content>'
        available = "、".join(item.name for item in skills) or "（当前没有可用技能）"
        return f"错误: 未知技能 {name!r}。可用技能: {available}"

    return skill
