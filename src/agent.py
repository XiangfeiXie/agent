"""一个简单的 DeepSeek ReAct Agent（基于 LangGraph + LangChain）。

用法:
    python src/agent.py "计算 (123 + 456) * 789 并告诉我现在是几点"
    python src/agent.py          # 进入交互模式，输入 exit / quit 退出
"""

import ast
import json
import operator
import os
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, NotRequired

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentState,
    HumanInTheLoopMiddleware,
    ModelCallLimitMiddleware,
    ModelRequest,
    SummarizationMiddleware,
    after_model,
    dynamic_prompt,
)
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from model_runtime import UsageTracker, build_llm, make_usage_middleware
from prompt_builder import (
    GENERAL_SUBAGENT_ROLE_PROMPT,
    build_system_prompt,
    load_prompt_context,
    with_role_prompt,
)
from skills import make_skill_tool
from workspace_tools import make_workspace_tools

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

USAGE_TRACKER = UsageTracker()
APPROVAL_TOOLS = ("write_file", "edit_file", "run_shell")


# ---------- LangGraph State 演示 ----------

class DemoState(AgentState):
    """在默认 AgentState 上增加 turn_count，演示自定义 LangGraph State。"""

    turn_count: NotRequired[int]


@after_model(state_schema=DemoState, name="CountModelTurnsMiddleware")
def count_model_turns(state: DemoState, runtime: Any) -> dict[str, int]:
    """每次模型返回后把状态里的 turn_count 加 1。"""
    return {"turn_count": int(state.get("turn_count", 0)) + 1}


# ---------- 工具 ----------

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_node(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("指数过大")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_node(node.operand))
    raise ValueError("不支持的表达式")


@tool
def calculator(expression: str) -> str:
    """计算数学表达式，支持 + - * / // % ** 和括号。例如: "(123 + 456) * 789"。"""
    try:
        tree = ast.parse(expression, mode="eval")
        result = _eval_node(tree.body)
        return str(result)
    except Exception as e:  # noqa: BLE001
        return f"计算失败: {e}"


@tool
def get_current_time() -> str:
    """获取当前本地日期和时间。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S %A")


# ---------- 子 Agent 配置 ----------

ALL_TOOLS = {
    "calculator": calculator,
    "get_current_time": get_current_time,
}

# 子 Agent 图的最大 LangGraph 递归步数，防止工具循环停不下来。
SUBAGENT_RECURSION_LIMIT = 20


@dataclass(frozen=True)
class SubagentSpec:
    """一种子 Agent 的定义：描述、角色提示词和可用工具。"""

    name: str
    description: str
    role_prompt: str
    tool_names: tuple[str, ...]


SUBAGENT_SPECS: dict[str, SubagentSpec] = {
    "general": SubagentSpec(
        name="general",
        description="通用子 Agent：使用独立上下文完成边界清晰的小任务（可使用 calculator 和 get_current_time）。",
        role_prompt=GENERAL_SUBAGENT_ROLE_PROMPT,
        tool_names=("calculator", "get_current_time"),
    ),
}


# ---------- Agent ----------

def _tool_name(tool_entry) -> str:
    """兼容 request.tools 中 BaseTool 和 dict 两种工具表示。"""
    if isinstance(tool_entry, dict):
        return str(tool_entry.get("name") or tool_entry.get("function", {}).get("name", ""))
    return str(getattr(tool_entry, "name", ""))


def _message_text(message: AIMessage) -> str:
    """从 AIMessage 中提取纯文本（兼容字符串和内容块列表两种形式）。"""
    content = message.content
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "\n".join(part for part in parts if part).strip()
    return str(content).strip()


def _build_child_agent(spec: SubagentSpec, llm, base_prompt_context, tools_by_name: dict):
    """为一种子 Agent 构建独立的 LangGraph 图（create_agent 编译产物）。"""
    child_tools = [tools_by_name[name] for name in spec.tool_names]
    # 子 Agent 没有 skill 工具，因此不把技能目录注入它的提示词
    child_context = replace(with_role_prompt(base_prompt_context, spec.role_prompt), skills=())

    @dynamic_prompt
    def assemble_child_prompt(request: ModelRequest) -> str:
        return build_system_prompt([_tool_name(t) for t in request.tools], child_context)

    return create_agent(
        model=llm,
        tools=child_tools,
        middleware=[assemble_child_prompt, make_usage_middleware(USAGE_TRACKER)],
    )


def _subagent_tool_description(specs: dict[str, SubagentSpec]) -> str:
    lines = [
        "把一个边界清晰、可以独立完成的任务交给子 Agent 处理。",
        "子 Agent 使用独立上下文，看不到当前对话历史，prompt 必须写清背景、目标和期望输出。",
        "子 Agent 只返回最终结果，不返回中间工具调用过程。",
        "",
        "可用的子 Agent 类型:",
        *[f"- {spec.name}: {spec.description}" for spec in specs.values()],
    ]
    return "\n".join(lines)


def _build_subagent_tool(specs: dict[str, SubagentSpec], child_agents: dict):
    """把“调用子 Agent 图”包装成父 Agent 可见的 subagent 工具。"""

    def subagent(description: str, prompt: str, agent_type: str = "general") -> str:
        """把一个独立任务交给指定类型的子 Agent，并返回它的最终回答。"""
        spec = specs.get(agent_type)
        if spec is None:
            return f"未知的子 Agent 类型: {agent_type}。可用类型: {', '.join(specs)}"

        child = child_agents[spec.name]
        final_text = ""
        print(f"    ↳ 子 Agent[{spec.name}] 开始: {description}")
        try:
            # 同步调用子 Agent 图：独立上下文，只把最终文本作为工具结果返回给父 Agent
            for chunk in child.stream(
                {"messages": [HumanMessage(content=prompt)]},
                {"recursion_limit": SUBAGENT_RECURSION_LIMIT},
                stream_mode="updates",
            ):
                for _node, update in chunk.items():
                    if not update or not update.get("messages"):
                        continue
                    for msg in update["messages"]:
                        if isinstance(msg, AIMessage):
                            if msg.tool_calls:
                                for tc in msg.tool_calls:
                                    print(f"    ↳ 子 Agent[{spec.name}] 调用工具 {tc['name']}({tc['args']})")
                            text = _message_text(msg)
                            if text:
                                final_text = text
                        elif isinstance(msg, ToolMessage):
                            print(f"    ↳ 子 Agent[{spec.name}] 工具结果: {msg.content}")
        except Exception as exc:  # noqa: BLE001
            return f"子 Agent 执行失败: {exc}"
        return final_text or "子 Agent 已完成但没有返回文本。"

    return tool("subagent", description=_subagent_tool_description(specs))(subagent)


def build_agent():
    llm = build_llm()
    prompt_context = load_prompt_context(os.getcwd())

    workspace_tools = make_workspace_tools(prompt_context.cwd)
    skill_tool = make_skill_tool(prompt_context.skills)
    tools_by_name = {
        **ALL_TOOLS,
        **{item.name: item for item in workspace_tools},
        "skill": skill_tool,
    }
    if not prompt_context.skills:
        tools_by_name.pop("skill", None)

    # 预先为每种类型构建独立的子 Agent 图；子 Agent 的工具里不含 subagent，天然禁止套娃
    child_agents = {
        name: _build_child_agent(spec, llm, prompt_context, tools_by_name)
        for name, spec in SUBAGENT_SPECS.items()
    }
    subagent_tool = _build_subagent_tool(SUBAGENT_SPECS, child_agents)

    parent_tools = [*ALL_TOOLS.values(), *workspace_tools]
    if prompt_context.skills:
        parent_tools.append(skill_tool)
    parent_tools.append(subagent_tool)

    @dynamic_prompt
    def assemble_system_prompt(request: ModelRequest) -> str:
        # 每次模型调用前根据当前可用工具重新组装；基础/上下文在会话开始时加载
        return build_system_prompt([_tool_name(t) for t in request.tools], prompt_context)

    middleware = [
        assemble_system_prompt,
        count_model_turns,
        make_usage_middleware(USAGE_TRACKER),
        ModelCallLimitMiddleware(run_limit=20, exit_behavior="end"),
        SummarizationMiddleware(
            model=llm,
            trigger=("tokens", int(os.getenv("CONTEXT_TRIGGER_TOKENS", "48000"))),
            keep=("messages", int(os.getenv("CONTEXT_KEEP_MESSAGES", "8"))),
        ),
        HumanInTheLoopMiddleware(
            interrupt_on={
                name: {"allowed_decisions": ["approve", "reject"]}
                for name in APPROVAL_TOOLS
            }
        ),
    ]

    return create_agent(
        model=llm,
        tools=parent_tools,
        middleware=middleware,
        state_schema=DemoState,
        checkpointer=InMemorySaver(),
    )


def _extract_interrupt(chunk) -> dict | None:
    """从 LangGraph stream 的 update chunk 中提取人工审批中断值。"""
    for node, update in chunk.items():
        candidates = None
        if node == "__interrupt__":
            candidates = update
        elif isinstance(update, dict) and "__interrupt__" in update:
            candidates = update["__interrupt__"]
        if not candidates:
            continue
        if not isinstance(candidates, (list, tuple)):
            candidates = [candidates]
        for item in candidates:
            value = getattr(item, "value", item)
            if isinstance(value, dict):
                return value
    return None


def _confirm_tool_requests(value: dict) -> dict:
    """把 HumanInTheLoopMiddleware 的中断值转成用户审批结果。"""
    requests = value.get("action_requests") or []
    decisions = []
    for req in requests:
        name = req.get("name") or req.get("tool") or "?"
        args = req.get("args") or req.get("arguments") or {}
        description = req.get("description") or ""
        print(f"\n⚠️  需要审批: {name}")
        if description:
            print(f"   说明: {description}")
        print(f"   参数: {json.dumps(args, ensure_ascii=False)}")
        answer = input("是否允许执行? [y/N]: ").strip().lower()
        if answer in {"y", "yes"}:
            decisions.append({"type": "approve"})
        else:
            decisions.append({"type": "reject", "message": "用户拒绝了该工具调用。"})
    return {"decisions": decisions}


def run(agent, question: str, thread_id: str = "default") -> str:
    USAGE_TRACKER.reset()
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": 30,
    }
    stream_input = {"messages": [HumanMessage(content=question)]}
    final = ""
    seen_tool_calls: set[str] = set()

    while True:
        interrupt_value = None
        for chunk in agent.stream(stream_input, config=config, stream_mode="updates"):
            interrupt_value = _extract_interrupt(chunk) or interrupt_value
            for node, update in chunk.items():
                if node == "__interrupt__" or not isinstance(update, dict):
                    continue
                if not update.get("messages"):
                    continue
                for msg in update["messages"]:
                    if isinstance(msg, AIMessage):
                        if msg.tool_calls:
                            for tc in msg.tool_calls:
                                tc_id = tc.get("id") if isinstance(tc, dict) else None
                                if tc_id:
                                    if tc_id in seen_tool_calls:
                                        continue
                                    seen_tool_calls.add(tc_id)
                                print(f"  🔧 调用工具 {tc['name']}({tc['args']})")
                        if msg.content:
                            final = msg.content if isinstance(msg.content, str) else str(msg.content)
                    elif isinstance(msg, ToolMessage):
                        print(f"  📎 工具结果: {msg.content}")
        if interrupt_value is None:
            break
        stream_input = Command(resume=_confirm_tool_requests(interrupt_value))

    usage_text = USAGE_TRACKER.format()
    if usage_text:
        print(f"  {usage_text}")
    snapshot = agent.get_state(config)
    state_values = snapshot.values or {}
    print(
        f"  🧠 会话状态: messages={len(state_values.get('messages', []))}, "
        f"turn_count={state_values.get('turn_count', 0)}"
    )
    return final


def main():
    agent = build_agent()

    if len(sys.argv) > 1:
        question = " ".join(sys.argv[1:])
        answer = run(agent, question, thread_id="oneshot")
        print(f"\n🤖 {answer}")
        return

    print("DeepSeek Agent 已就绪，输入问题开始对话（exit 退出；多轮上下文会保留）\n")
    while True:
        try:
            question = input("你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question:
            continue
        if question.lower() in {"exit", "quit", "q"}:
            break
        answer = run(agent, question, thread_id="interactive")
        print(f"\n🤖 {answer}\n")


if __name__ == "__main__":
    main()
