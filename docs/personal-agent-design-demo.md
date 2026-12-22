# 个人 Agent 设计说明（Demo）

本文说明 `/home/xxf/agent` 这个演示用 CLI Agent 的完整设计，覆盖四个部分：

1. **系统提示词**：怎么拆段、怎么动态组装；
2. **模型调用**：怎么创建模型、统计用量、限制调用次数；
3. **上下文管理**：多轮会话记忆、自动摘要压缩、子 Agent 上下文隔离；
4. **工具、权限审批与技能**：文件/Shell 工具、人工审批、SKILL.md 技能体系；
5. **子 Agent（Subagent）**：父图怎么调用子图。

另外第 2、3 节专门说明这些能力背后用到的 **LangChain 通用能力** 与 **LangGraph State 机制**。

## 0. 关键参数速查表

| 类别 | 关键数据 |
|---|---|
| 模型调用 | 默认模型 `deepseek-chat`；`temperature=0`；`timeout=60s`；`max_retries=2`；`MODEL_MAX_TOKENS` 默认不设置 |
| 调用上限 | `ModelCallLimitMiddleware(run_limit=20)`（单次提问最多 20 次模型调用）；主图 `recursion_limit=30`；子图 `recursion_limit=20` |
| 上下文压缩 | `CONTEXT_TRIGGER_TOKENS=48000` 触发摘要；`CONTEXT_KEEP_MESSAGES=8` 保留最近消息数；`SummarizationMiddleware` 自动维护 `AI/Tool` 消息对 |
| 会话记忆 | `InMemorySaver` checkpointer；交互模式 `thread_id="interactive"`；单次提问 `thread_id="oneshot"`；进程退出后清空 |
| LangGraph State | 自定义 `DemoState(AgentState)` 增加 `turn_count: NotRequired[int]`；`@after_model` 每次模型返回后 +1；`create_agent(state_schema=DemoState)`；`run()` 结束用 `agent.get_state(config)` 打印 `messages` 条数和 `turn_count` |
| 子 Agent | 内置 1 种类型 `general`；可用工具 2 个（`calculator` / `get_current_time`）；仅 1 层（子 Agent 无 `subagent` 工具）；同步执行 |
| 工具数量 | 默认父 Agent 8 个：`calculator`、`get_current_time`、`list_directory`、`read_file`、`write_file`、`edit_file`、`run_shell`、`subagent`；存在技能时再 +1（`skill`，共 9 个） |
| 审批工具 | 3 个：`write_file`、`edit_file`、`run_shell`；仅允许 `approve` / `reject` |
| 工具限制 | 常规输出截断 8,000 字符；`read_file` 默认 200 行、单次最多 20,000 字符、文件 ≤2MB；目录最多 200 项；Shell 超时 1–120 秒（默认 30 秒） |
| 提示词上下文 | 项目说明总预算 20,000 字符；技能目录 `.agent/skills/*/SKILL.md`，技能数量由目录决定（无硬上限）；名称需匹配 `^[a-z0-9]+(?:-[a-z0-9]+)*$` 且 `description` 必填；启动时加载一次 |

## 目录结构

```text
agent/
├── src/
│   ├── agent.py            # 入口：工具、中间件、父子 Agent 组装、run/main
│   ├── model_runtime.py    # ChatOpenAI 配置与 token 用量中间件
│   ├── prompt_builder.py   # 系统提示词分段组装
│   ├── workspace_tools.py  # 工作区文件工具与 run_shell
│   └── skills.py           # SKILL.md 技能加载与 skill 工具
├── docs/
│   ├── personal-agent-design-demo.md   # 本文
│   ├── system-prompt-comparison.md
│   ├── agent-subagent-comparison.md
│   ├── model-context-comparison.md
│   └── tools-skills-comparison.md
├── .env                    # API Key 与模型配置
├── requirements.txt
└── README.md
```

运行时入口是 `src/agent.py`，从项目根目录执行：

```bash
cd /home/xxf/agent
.venv/bin/python src/agent.py "计算 (123 + 456) * 789，并告诉我现在几点"
.venv/bin/python src/agent.py   # 交互模式
```

---

## 1. 整体流程

```text
启动 build_agent()
  ├─ build_llm()                             src/model_runtime.py
  ├─ load_prompt_context(cwd)                src/prompt_builder.py
  │     ├─ 基础段 / SYSTEM.md
  │     ├─ 项目说明 AGENTS.override.md > AGENTS.md > CLAUDE.md
  │     ├─ APPEND_SYSTEM.md
  │     └─ 技能目录 .agent/skills/*/SKILL.md
  ├─ make_workspace_tools(cwd)               src/workspace_tools.py
  ├─ make_skill_tool(skills)                 src/skills.py
  ├─ 构建子 Agent 图（general）
  └─ create_agent(...) 编译成父 LangGraph 图
        state_schema = DemoState（在默认 AgentState 上增加 turn_count）
        middleware = [
          @dynamic_prompt 动态组装系统提示词
          count_model_turns（@after_model 累加 state.turn_count）
          usage 中间件（统计 token）
          ModelCallLimitMiddleware（模型调用次数上限）
          SummarizationMiddleware（上下文压缩）
          HumanInTheLoopMiddleware（敏感工具审批）
        ]
        checkpointer = InMemorySaver()

用户提问 run(agent, question, thread_id)
  └─ agent.stream(..., config={"configurable": {"thread_id": ...}})
        ├─ 模型调用 → 工具调用 → 模型调用 → ...
        ├─ 若遇到需要审批的工具：LangGraph 中断 → CLI 询问 y/N → Command(resume=...) 继续
        ├─ 结束时打印 token 用量
        └─ agent.get_state(config) 读取当前 thread 的 State，打印 messages 条数和 turn_count
```

---

## 2. LangChain 通用能力实现总览

我们的 demo 没有自己写 Agent 主循环，而是把“模型循环 + 工具调度 + 中间件扩展 + 状态管理”交给 LangChain 1.x 的 `create_agent` 与 middleware 体系；`src/` 里只保留和本 Agent 业务相关的内容。

### 2.1 能力与组件对应表

| 通用能力 | 使用的 LangChain 组件/机制 | 我们的实现位置 | 在流程中的作用 |
|---|---|---|---|
| Agent 编排（ReAct 循环） | `create_agent` 把模型节点、工具节点和条件边编译成 LangGraph `CompiledStateGraph` | `src/agent.py:281-287` | 自动处理“模型 → 调用工具 → 把工具结果交回模型 → 继续”的多步循环 |
| 模型接入 | `langchain_openai.ChatOpenAI` | `src/model_runtime.py:12-28` | 通过 OpenAI 兼容协议调用 DeepSeek，配置温度、超时、重试等 |
| 工具定义与 schema | `@tool`（`langchain_core.tools`）以及 `tool(name, description=...)` | `calculator/get_current_time`：`src/agent.py:91-106`；文件/Shell 工具：`src/workspace_tools.py:35-145`；`skill`：`src/skills.py:86-100`；`subagent`：`src/agent.py:193-229` | 把普通 Python 函数转为带参数 schema 的工具；`create_agent` 会把工具 schema 发给模型 |
| 动态系统提示词 | `@dynamic_prompt`（底层基于 `wrap_model_call`） | `src/agent.py:258-261` | 每次调用模型前从 `request.tools` 获取当前工具列表，调用 `build_system_prompt` 生成 `SystemMessage` |
| 模型调用拦截 | `@wrap_model_call` | `src/model_runtime.py:74-99` | 包住模型调用，读取 `usage_metadata` 更新 `UsageTracker`，不改变返回结果 |
| 自定义 State 更新 | `AgentState` + `@after_model(state_schema=DemoState)` | `src/agent.py:51-60`、`src/agent.py:285` | 每次模型返回后把 `turn_count` 加 1，演示 middleware 读写图状态 |
| 上下文自动压缩 | `SummarizationMiddleware` | `src/agent.py:268-272` | 在模型调用前检查 token，超过阈值时把旧消息替换为摘要 + 最近消息 |
| 调用次数上限 | `ModelCallLimitMiddleware` | `src/agent.py:267` | 单次提问内模型调用超过 20 次时让图结束，防止工具循环失控 |
| 人工审批 | `HumanInTheLoopMiddleware` | `src/agent.py:273-278` | 对敏感工具调用触发 LangGraph 中断，等待 `Command(resume=...)` |
| 会话持久化与恢复 | `InMemorySaver` + `thread_id` + `Command(resume=...)` | `src/agent.py:286`、`src/agent.py:329-375` | 每个 thread 保存图 State；多轮记忆、审批中断恢复都依赖它 |
| 流式观察执行过程 | `agent.stream(..., stream_mode="updates")` | `src/agent.py:341` | 每个节点执行后产出 state 增量，CLI 用它打印工具调用、结果和最终回答 |
| 子图 / 子 Agent | 再次调用 `create_agent` 编译独立子图 | `src/agent.py:164-178`、`src/agent.py:193-229` | 子 Agent 有自己的图、State 和中间件，父 Agent 通过普通工具调用它 |
| 状态读取 | `agent.get_state(config)` | `src/agent.py:369-374` | 运行结束后读取该 thread 的最新 checkpoint State 并打印摘要 |

### 2.2 middleware 在模型调用链上的位置

`create_agent` 生成的图在执行时大致经过这些时机，我们分别挂了不同中间件：

```text
一次模型调用
  │
  ├─ before_model 类钩子
  │    ├─ SummarizationMiddleware：估算消息 token，必要时压缩 messages
  │    └─ ModelCallLimitMiddleware：检查 / 累计模型调用次数
  │
  ├─ wrap_model_call 类钩子
  │    ├─ @dynamic_prompt：修改本次请求的 system message
  │    └─ usage 中间件：调用 handler(request) 后统计 token
  │
  ├─ 真正的 ChatOpenAI 模型调用
  │
  ├─ after_model 类钩子
  │    ├─ count_model_turns：把 state["turn_count"] + 1
  │    └─ HumanInTheLoopMiddleware：若命中审批工具则触发 interrupt
  │
  └─ 模型返回带 tool_calls → 进入工具节点执行 → 回到模型节点
```

说明：

- 不是所有中间件都修改图的 State：例如 `@dynamic_prompt` 只影响本次模型请求，usage 中间件只改外部计数器；
- `count_model_turns` 与 `SummarizationMiddleware` 会返回 state 更新字典，LangGraph 会把字典合并进当前 thread 的 State 并写入 checkpoint；
- 这些中间件按 `middleware=[...]` 的顺序注册，避免我们自己手写 `StateGraph` 的节点和条件边。

---

## 3. LangGraph State 机制说明

### 3.1 默认的 AgentState

`create_agent` 编译出的图默认使用 LangGraph 的 `AgentState`（一个 `TypedDict`）：

```python
class AgentState(TypedDict):
    messages: Required[Annotated[list[AnyMessage], add_messages]]
    jump_to: NotRequired[Annotated[JumpTo | None, EphemeralValue, PrivateStateAttr]]
    structured_response: NotRequired[Annotated[ResponseT, OmitFromInput]]
```

关键点是 `messages` 上的 reducer `add_messages`：

- 图节点返回 `{"messages": [新消息]}` 时，LangGraph 不是覆盖整个列表，而是把新消息合并进已有列表；
- 因此同一个 `thread_id` 下，用户消息、模型消息、工具结果会按顺序累积；
- 如果新消息带已有消息的 `id`，则会替换对应旧消息；
- `jump_to`、`structured_response` 是 LangChain 内部/可选字段，本 demo 没有用到。

### 3.2 我们的自定义 State：DemoState + turn_count

`src/agent.py:49-60` 在默认 `AgentState` 上增加了一个业务字段：

```python
class DemoState(AgentState):
    """在默认 AgentState 上增加 turn_count，演示自定义 LangGraph State。"""

    turn_count: NotRequired[int]


@after_model(state_schema=DemoState, name="CountModelTurnsMiddleware")
def count_model_turns(state: DemoState, runtime: Any) -> dict[str, int]:
    """每次模型返回后把状态里的 turn_count 加 1。"""
    return {"turn_count": int(state.get("turn_count", 0)) + 1}
```

`build_agent()` 里通过 `state_schema=DemoState` 把它挂到父 Agent 图上（`src/agent.py:281-287`）：

```python
    middleware = [
        assemble_system_prompt,
        count_model_turns,
        ...
    ]

    return create_agent(
        model=llm,
        tools=parent_tools,
        middleware=middleware,
        state_schema=DemoState,
        checkpointer=InMemorySaver(),
    )
```

`@after_model` 钩子返回的 `{"turn_count": ...}` 是一个 **state 局部更新**：LangGraph 会把它合并进当前 thread 的 State，并随 checkpoint 保存。效果：

- 再问一次时，`turn_count` 从上次的值继续累加（因为同一个 `thread_id` 的 checkpoint 还在）；
- 一次提问里如果发生“模型 → 工具 → 模型”两次模型调用，`turn_count` 会加 2；
- 单次模式使用新的 `oneshot` thread，`turn_count` 从 0 开始。

`run()` 结束时通过 `agent.get_state(config)` 读取当前 thread 的最新 State（`src/agent.py:369-374`）：

```python
    snapshot = agent.get_state(config)
    state_values = snapshot.values or {}
    print(
        f"  🧠 会话状态: messages={len(state_values.get('messages', []))}, "
        f"turn_count={state_values.get('turn_count', 0)}"
    )
```

实际输出示例：

```text
你> 请记住暗号是青苹果
  🔢 用量: 1 次模型调用, ...
  🧠 会话状态: messages=2, turn_count=1

你> 暗号是什么？
  🔢 用量: 1 次模型调用, ...
  🧠 会话状态: messages=4, turn_count=2
```

### 3.3 一条消息在 State 中的完整流转

```text
run(agent, question, thread_id)
  │
  ├─ 1. agent.stream({"messages": [HumanMessage(question)]}, config)
  │       configurable.thread_id 选中 thread 的旧 checkpoint
  │       add_messages 把新 HumanMessage 追加到 state["messages"]
  │
  ├─ 2. before_model 钩子
  │       SummarizationMiddleware：token 超阈值时，把旧 messages
  │       替换为 summary 消息 + 最近保留消息
  │       ModelCallLimitMiddleware：检查本 run 的模型调用次数
  │
  ├─ 3. wrap_model_call / model node
  │       @dynamic_prompt 用 request.tools 组装 SystemMessage（不改图 state）
  │       调用 ChatOpenAI，usage 中间件统计 token
  │
  ├─ 4. after_model 钩子
  │       count_model_turns 返回 {"turn_count": old + 1}
  │       HumanInTheLoopMiddleware 若命中审批工具则 interrupt 并保存 checkpoint
  │       AIMessage 追加进 state["messages"]
  │
  ├─ 5. 工具节点（如有 tool_calls）
  │       执行工具 → ToolMessage 追加进 state["messages"]
  │       被拒绝的调用也生成 ToolMessage（内容是拒绝原因）
  │       回到模型节点继续下一轮
  │
  └─ 6. 模型输出最终文本
          图结束，checkpoint 保存最终 State
          run() 用 get_state(config) 读取 messages 条数和 turn_count 打印
```

### 3.4 各组件对 State 的影响

| 组件 | 读取 State | 写入 State | 说明 |
|---|---|---|---|
| `run()` | 通过 `thread_id` 选择 checkpoint | 追加 `HumanMessage` | 每次输入触发一轮新的图执行 |
| `@dynamic_prompt` | 只读 `request.tools`（不直接读图 state） | 否 | 只影响本次模型请求的 `SystemMessage` |
| usage 中间件 | 否 | 否 | 更新外部 `UsageTracker`，不改变图 State |
| `count_model_turns` | 读取 `state.get("turn_count", 0)` | 返回 `{"turn_count": +1}` | 每次模型返回后执行，随 checkpoint 持久化 |
| `ModelCallLimitMiddleware` | 内部维护本 run 调用计数 | 否（按自身机制结束 / 限制执行） | 超过 `run_limit=20` 时终止本次执行 |
| `SummarizationMiddleware` | 读取 `state["messages"]` 和 token 估算 | 返回新的 `{"messages": [...]}` | 触发时用摘要消息 + 最近消息替换旧历史 |
| `HumanInTheLoopMiddleware` | 读取模型返回的 tool calls | 中断时由 LangGraph 保存待恢复状态；恢复后继续写消息 | 审批决策通过 `Command(resume=...)` 送回，拒绝会生成拒绝 ToolMessage |
| 工具节点 | 读取 `AIMessage.tool_calls` | 追加 `ToolMessage` | 工具执行结果进入下一轮模型上下文 |
| 子 Agent 图 | 自成一个独立 State（默认 `AgentState`） | 只在自己的子图内更新 | 没有 checkpointer，每次从空消息开始，不共享父图 State；父图只收到最终文本的 ToolMessage |
| `agent.stream(..., stream_mode="updates")` | 读取每个节点返回的局部更新 | 否 | CLI 通过它观察节点的 state 增量（如新增 `AIMessage` / `ToolMessage`） |
| `agent.get_state(config)` | 读取该 thread 最新 checkpoint | 否 | 用于调试和展示最终 State 摘要 |

### 3.5 当前 demo 的 State 边界

- 只扩展了一个自定义字段 `turn_count`；消息列表直接使用 LangChain 默认的 `AgentState.messages` 和 `add_messages` reducer；
- 没有手写 `StateGraph`，图的节点/条件边由 `create_agent` 生成；
- 子 Agent 不共享父图 State，也没有挂 `DemoState`（它使用默认 `AgentState`，且没有 checkpointer）；
- `InMemorySaver` 只在进程内存中保存 checkpoint，进程退出即丢失；
- 没有使用 `structured_response`、`runtime.context/context_schema`、state 历史回放（time travel）等更高级能力；
- 如果以后需要更复杂的状态，可以在 `DemoState` 里继续加字段（例如 `plan`、`todo_state`、`user_preferences`），并通过 middleware 或自定义节点读写。

---

## 4. 系统提示词设计

系统提示词由 `src/prompt_builder.py` 以**纯函数**方式拼装，再由 `src/agent.py` 的 `@dynamic_prompt` 中间件在每次调用模型前取用。

### 4.1 提示词由哪些段落组成

按固定顺序：

```text
基础段
→ <tool_guidance>...</tool_guidance>
→ <env>...</env>
→ Project-specific instructions and guidelines:
   <project_instructions path="...">...</project_instructions>
→ 可用技能 <available_skills>...</available_skills>      （有技能时）
→ <additional_instructions>...</additional_instructions>  （有追加要求时）
```

#### 基础段

`src/prompt_builder.py:25-32`：

```python
DEFAULT_BASE_PROMPT = """你是运行在本地命令行环境中的中文 AI 助手，帮助用户完成编程、查询和分析任务。

# 工作约定
- 需要精确计算、获取当前时间等能力时，优先调用已提供的工具，不要凭空猜测或编造结果。
- 回答清晰简洁，使用 GitHub Flavored Markdown；提到文件时写清路径。
- 先调查再行动；不知道或不确定时如实说明，必要时调用工具确认。
- 修改或删除文件、执行不可逆或对外可见的操作前先向用户确认（如果有对应工具）。
- 遵循 <project_instructions> 中的项目约定；若项目约定与安全规则冲突，以安全规则为准。"""
```

基础段不写具体工具名，也不写日期目录，整个会话保持稳定。当前目录存在 `SYSTEM.md` 时会被替换。

#### 工具指导段

`src/prompt_builder.py:42-53` 登记每个工具的一句话使用说明：

```python
TOOL_GUIDANCE: dict[str, str] = {
    "calculator": "需要精确的数学计算（四则运算、乘方、取余、括号等）时调用 calculator，不要心算。",
    "get_current_time": "用户询问当前时间或日期时调用 get_current_time，不要猜测。",
    "subagent": "当有一个边界清晰、可以独立完成的任务时，调用 subagent 交给子 Agent 处理；...",
    "list_directory": "需要查看工作目录结构时调用 list_directory；路径必须在工作目录内。",
    "read_file": "需要查看工作目录内文本文件时调用 read_file；大文件用 offset/limit 分页读取。",
    "write_file": "创建或整体覆盖文件时调用 write_file；只做局部修改时优先用 edit_file。",
    "edit_file": "对已有文件做精确文本替换时调用 edit_file；old_text 必须在文件中唯一匹配。",
    "run_shell": "需要执行命令、运行测试或查看命令输出时调用 run_shell；命令在工作目录内执行，破坏性命令需用户确认。",
    "skill": "当任务匹配 <available_skills> 中某个技能的描述时，先调用 skill 工具加载该技能的完整说明，再按说明执行。",
}
```

`src/prompt_builder.py:169-175`：

```python
def _tool_guidance(tool_names: Iterable[str]) -> str:
    active = set(tool_names)
    lines = [f"- {name}: {TOOL_GUIDANCE[name]}" for name in TOOL_GUIDANCE if name in active]
    if not lines:
        return ""
    return "\n".join(lines)
```

只有本次请求实际带的工具才会写进提示词；没有匹配到任何工具时整段省略。

#### 环境与项目说明

`src/prompt_builder.py:177-187` 生成 `<env>`：

```python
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
```

`src/prompt_builder.py:56-58, 86-113, 189-196` 负责项目说明文件：

- 文件名优先级：`AGENTS.override.md` → `AGENTS.md` → `CLAUDE.md`；
- 从当前目录向上逐级查找到根目录，根目录规则在前、当前目录规则在后；
- 去重、总长 20000 字符截断；
- 包装为 `<project_instructions path="...">...</project_instructions>`。

#### 技能目录

`src/prompt_builder.py:199-220`：

```python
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
        "<available_skills>\n" + "\n".join(blocks) + "\n</available_skills>"
    )
```

#### 定制段

`APPEND_SYSTEM.md` 或显式 `append_prompt` 追加为：

```text
<additional_instructions>
追加的要求内容
</additional_instructions>
```

### 4.2 固定顺序拼装

`src/prompt_builder.py:222-262`：

```python
def build_prompt_sections(tool_names, context, now=None):
    sections = [("base", context.base_prompt.strip())]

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
        sections.append(("additional_instructions", f"<additional_instructions>\n{context.append_prompt.strip()}\n</additional_instructions>"))

    return sections

def build_system_prompt(tool_names, context, now=None) -> str:
    return "\n\n".join(text for _name, text in build_prompt_sections(tool_names, context, now) if text)
```

### 4.3 上下文加载：PromptContext

`src/prompt_builder.py:66-76`：

```python
@dataclass(frozen=True)
class PromptContext:
    cwd: Path
    base_prompt: str
    append_prompt: str = ""
    project_files: tuple[tuple[str, str], ...] = ()
    base_source: str = "default"
    append_source: str = "none"
    skills: tuple[Skill, ...] = ()
```

`src/prompt_builder.py:119-157` 的 `load_prompt_context()` 一次性加载：

- 基础段：显式 `base_override` > 当前目录 `SYSTEM.md` > `DEFAULT_BASE_PROMPT`；
- 追加段：显式 `append_prompt` > 当前目录 `APPEND_SYSTEM.md` > 空；
- 项目文件：`_load_project_files(cwd)`；
- 技能：`load_skills(cwd)`。

### 4.4 接入 LangChain / LangGraph

`src/agent.py:258-287` 在 `build_agent()` 里注册 `@dynamic_prompt` 中间件：

```python
    @dynamic_prompt
    def assemble_system_prompt(request: ModelRequest) -> str:
        # 每次模型调用前根据当前可用工具重新组装；基础/上下文在会话开始时加载
        return build_system_prompt([_tool_name(t) for t in request.tools], prompt_context)

    middleware = [
        assemble_system_prompt,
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
```

- `create_agent` 编译出 LangGraph 图，图里的模型节点每次调用前都会经过中间件；
- `@dynamic_prompt` 拿到 `request.tools`（本次实际携带的工具），调用 `build_system_prompt`，返回的字符串被 LangChain 包成 `SystemMessage` 放在消息最前面；
- 因为工具调用后 LangGraph 会回到模型节点，**一次提问可能多次组装提示词**；
- `_tool_name()`（`src/agent.py:141-145`）兼容 `BaseTool` 对象和 dict 两种工具表示。

**为什么不传静态 `system_prompt`**：静态提示词在创建 Agent 时固定，而工具段、技能目录需要按当前工具列表动态拼接。

---

## 5. 模型调用设计

### 5.1 创建模型

`src/model_runtime.py:12-28`：

```python
def build_llm() -> ChatOpenAI:
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        raise SystemExit("缺少 DEEPSEEK_API_KEY，请在 agent/.env 中配置。")

    max_tokens = os.getenv("MODEL_MAX_TOKENS")
    return ChatOpenAI(
        model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
        api_key=api_key,
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        temperature=float(os.getenv("MODEL_TEMPERATURE", "0")),
        timeout=float(os.getenv("MODEL_TIMEOUT", "60")),
        max_retries=int(os.getenv("MODEL_MAX_RETRIES", "2")),
        **({"max_tokens": int(max_tokens)} if max_tokens else {}),
    )
```

- DeepSeek 使用 OpenAI 兼容协议，通过 `ChatOpenAI(base_url=...)` 接入；
- 超时、重试、温度、最大输出都从环境变量读取，默认值适合演示；
- `src/agent.py:43` 从项目根目录加载 `.env`。

### 5.2 Token 用量统计

`src/model_runtime.py:31-101` 定义了 `UsageTracker` 和基于 `@wrap_model_call` 的中间件：

```python
@dataclass
class UsageTracker:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cache_read_tokens: int = 0

    def reset(self): ...
    def add_message(self, message):
        usage = getattr(message, "usage_metadata", None)
        if not isinstance(usage, dict):
            return
        self.calls += 1
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens))
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.total_tokens += total_tokens
        ...

def make_usage_middleware(tracker: UsageTracker):
    @wrap_model_call
    def usage_middleware(request, handler):
        response = handler(request)
        result = getattr(response, "result", None)
        if isinstance(result, (list, tuple)):
            for message in result:
                tracker.add_message(message)
        else:
            tracker.add_message(response)
        return response
    return usage_middleware
```

- `@wrap_model_call` 包住每次模型调用，拿到 `response.result` 中的消息并读取 `usage_metadata`（包括输入、输出、总计、缓存命中）；
- `USAGE_TRACKER`（`src/agent.py:45`）是全局共享对象，父 Agent 与子 Agent 共用同一份统计；
- 每次 `run()` 开始重置，结束时打印：

```text
🔢 用量: 2 次模型调用, 输入 2716 / 输出 93 / 总计 2809 tokens（缓存命中 1280）
```

### 5.3 可靠性与调用上限

- `build_llm()` 的 `timeout` / `max_retries` 提供超时和网络/服务端错误重试；
- `ModelCallLimitMiddleware(run_limit=20, exit_behavior="end")` 限制**单次提问**内模型调用次数，防止工具循环停不下来；
- 子 Agent 图没有挂这个限制，而是通过 LangGraph 的 `recursion_limit = 20` 限制步数；
- 主图调用时也设置 `recursion_limit = 30`（`src/agent.py:331-334`）。

---

## 6. 上下文管理设计

### 6.1 多轮会话记忆：Checkpointer + thread_id

`src/agent.py:286` 创建 `create_agent(..., checkpointer=InMemorySaver())`；`run()` 中：

```python
def run(agent, question: str, thread_id: str = "default") -> str:
    USAGE_TRACKER.reset()
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": 30,
    }
    stream_input = {"messages": [HumanMessage(content=question)]}
    ...
    for chunk in agent.stream(stream_input, config=config, stream_mode="updates"):
        ...
```

- 交互模式固定使用 `thread_id="interactive"`，LangGraph 会把每轮消息追加到同一个 thread 的状态里，实现多轮对话记忆；
- 单次提问使用 `thread_id="oneshot"`；
- 当前使用 `InMemorySaver`（内存），进程退出后会话历史清空，演示够用；后续可以替换成持久化 checkpointer。

### 6.2 上下文压缩：SummarizationMiddleware

`src/agent.py:268-272`：

```python
SummarizationMiddleware(
    model=llm,
    trigger=("tokens", int(os.getenv("CONTEXT_TRIGGER_TOKENS", "48000"))),
    keep=("messages", int(os.getenv("CONTEXT_KEEP_MESSAGES", "8"))),
),
```

- 在每次模型调用前（`before_model`）估算消息 token 数，超过阈值时把较早历史交给模型生成摘要并替换，同时保留最近若干条消息，且不会拆开 `AI/Tool` 消息对；
- 摘要提示词由 LangChain 内置，默认结构化输出 `SESSION INTENT / SUMMARY / ARTIFACTS / NEXT STEPS`；
- 摘要用同一个 DeepSeek 模型完成，失败会自动重试；
- 可以用环境变量 `CONTEXT_TRIGGER_TOKENS`、`CONTEXT_KEEP_MESSAGES` 调整测试（演示中曾用很低阈值验证摘要确实触发）；
- 摘要后旧消息被替换为一条 `Here is a summary of the conversation to date: ...` 的 `HumanMessage`，新问题仍可正常引用摘要中的信息。

### 6.3 子 Agent 上下文隔离

- 每个子 Agent 是独立的 `create_agent` 图，没有挂 checkpointer，也没有传入父对话；
- 每次调用只从 `{"messages": [HumanMessage(content=prompt)]}` 开始（`src/agent.py:207-211`），看不到父对话历史；
- 子 Agent 的 `PromptContext` 由父上下文经 `with_role_prompt` 派生，并显式清空 `skills`（`src/agent.py:166-168`）：
  ```python
  child_context = replace(with_role_prompt(base_prompt_context, spec.role_prompt), skills=())
  ```
- 子 Agent 的步数上限由 `SUBAGENT_RECURSION_LIMIT = 20` 控制。

### 6.4 提示词上下文与工具输出压缩

- 项目规则、环境、技能目录在 `load_prompt_context()` 加载一次，放入 `PromptContext`，每次动态提示词组装时复用；
- 文件工具输出在 `src/workspace_tools.py` 中统一截断（`MAX_OUTPUT_CHARS = 8000`、`MAX_READ_CHARS = 20000`、目录最多 200 项），避免把超大文件或命令输出塞进上下文。

---

## 7. 工具设计

### 7.1 基础工具

`src/agent.py:91-106` 保留两个简单工具：

```python
@tool
def calculator(expression: str) -> str:
    """计算数学表达式，支持 + - * / // % ** 和括号。例如: "(123 + 456) * 789"。"""
    ...

@tool
def get_current_time() -> str:
    """获取当前本地日期和时间。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S %A")
```

`calculator` 用 AST 白名单求值，避免 `eval` 执行任意代码。

### 7.2 工作区工具（workspace_tools.py）

`src/workspace_tools.py:35-145` 的 `make_workspace_tools(cwd)` 生成一组绑定当前工作目录的工具：

| 工具 | 作用 | 是否需审批 | 限制 |
|---|---|---|---|
| `list_directory(path=".")` | 列出目录内容 | 否 | 最多显示 200 项 |
| `read_file(path, offset=1, limit=200)` | 按行号读取文本 | 否 | 文件 ≤2MB；每次最多 200 行、2 万字符 |
| `write_file(path, content)` | 创建/覆盖文件 | **是** | 仅限工作目录内 |
| `edit_file(path, old_text, new_text)` | 精确替换 | **是** | `old_text` 必须唯一匹配 |
| `run_shell(command, timeout=30)` | 执行 Shell 命令 | **是** | 1–120 秒超时；输出截断 |

**路径边界**（`src/workspace_tools.py:25-32`）：

```python
def _resolve_in_workspace(root: Path, raw_path: str) -> Path:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = root / candidate
    target = candidate.resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"路径超出工作目录: {raw_path}")
    return target
```

**输出截断**（`src/workspace_tools.py:16-22`）：

```python
def _truncate(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    head = max_chars // 2
    tail = max_chars - head
    omitted = len(text) - head - tail
    return f"{text[:head]}\n\n[... 已截断 {omitted} 个字符 ...]\n\n{text[-tail:]}"
```

**Shell 工具**：`subprocess.run(command, shell=True, cwd=root, capture_output=True, text=True, timeout=timeout)`，返回 `exit_code` 和合并后的 stdout/stderr；超时返回明确错误。因为是演示项目，Shell 只靠“工作目录 + 执行前审批”约束，没有 OS 级沙箱。

### 7.3 工具注册与提示词联动

`src/agent.py:232-257`：

```python
workspace_tools = make_workspace_tools(prompt_context.cwd)
skill_tool = make_skill_tool(prompt_context.skills)
tools_by_name = {
    **ALL_TOOLS,
    **{item.name: item for item in workspace_tools},
    "skill": skill_tool,
}
if not prompt_context.skills:
    tools_by_name.pop("skill", None)

child_agents = {
    name: _build_child_agent(spec, llm, prompt_context, tools_by_name)
    for name, spec in SUBAGENT_SPECS.items()
}
subagent_tool = _build_subagent_tool(SUBAGENT_SPECS, child_agents)

parent_tools = [*ALL_TOOLS.values(), *workspace_tools]
if prompt_context.skills:
    parent_tools.append(skill_tool)
parent_tools.append(subagent_tool)
```

- 父 Agent 工具 = 基础工具 + 工作区工具 +（有技能时的）skill 工具 + subagent 工具；
- 没有技能时不注册 `skill` 工具，提示词中也不会出现它的指导；
- 工具配置与提示词的工具指导共用同一套名字，新增工具时只需要：定义 `@tool` 函数、加入工具列表、在 `TOOL_GUIDANCE` 补一句说明。

### 7.4 工具执行结果的打印

`run()` 遍历 LangGraph 的 updates：

- 模型返回带 `tool_calls` 的 `AIMessage` → 打印 `🔧 调用工具 name(args)`；
- 工具执行完的 `ToolMessage` → 打印 `📎 工具结果: ...`；
- 用 `seen_tool_calls` 避免 HITL 恢复后同一次工具调用被重复打印。

---

## 8. 权限与人工审批设计

### 8.1 需要审批的工具

`src/agent.py:46`：

```python
APPROVAL_TOOLS = ("write_file", "edit_file", "run_shell")
```

`src/agent.py:273-278` 注册 LangChain 的 `HumanInTheLoopMiddleware`：

```python
HumanInTheLoopMiddleware(
    interrupt_on={
        name: {"allowed_decisions": ["approve", "reject"]}
        for name in APPROVAL_TOOLS
    }
)
```

- 列表中的工具调用在执行前会触发 LangGraph `interrupt`；
- 只允许 `approve`（批准执行）或 `reject`（拒绝并返回消息）；
- 不在列表中的工具（calculator、时间、读写之外的文件读取、skill、subagent）自动放行。

### 8.2 CLI 里如何审批：中断 → 输入 → 恢复

`run()` 的循环（`src/agent.py:329-375`）：

```python
while True:
    interrupt_value = None
    for chunk in agent.stream(stream_input, config=config, stream_mode="updates"):
        interrupt_value = _extract_interrupt(chunk) or interrupt_value
        ... # 打印工具调用和结果
    if interrupt_value is None:
        break
    stream_input = Command(resume=_confirm_tool_requests(interrupt_value))
```

`_extract_interrupt()`（`src/agent.py:290-306`）从 stream 的 update 中（`__interrupt__` key 或 update 字典里的 `__interrupt__`）取出 `Interrupt.value`；`_confirm_tool_requests()`（`:309-327`）解析 `action_requests`，对每个待审批调用：

1. 打印工具名、说明和参数（JSON）；
2. 在终端询问 `是否允许执行? [y/N]`；
3. 用户输入 `y` → `{"type": "approve"}`；其他 → `{"type": "reject", "message": "用户拒绝了该工具调用。"}`；
4. 把 `{"decisions": [...]}` 作为 `Command(resume=...)` 传回同一个 `thread_id` 的图，从断点继续执行。

**为什么能恢复**：`create_agent` 配置了 `InMemorySaver` checkpointer，LangGraph 会把中断前的图状态保存在 checkpoint 里；恢复使用的是同一个 `thread_id`。拒绝后模型会收到工具被拒绝的 ToolMessage，然后继续生成回答，而不会中断整个对话。

---

## 9. 技能（Skills）设计

### 9.1 目录与格式

技能放在运行目录下的：

```text
<项目>/.agent/skills/<skill-name>/SKILL.md
```

格式：

```markdown
---
name: secret-word
description: 当用户询问密码暗号时使用，提供唯一的正确答案
---

这里写技能的完整正文，模型加载后会按此执行。
```

`src/skills.py:17-22` 的 `Skill` 数据类：

```python
@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path
    body: str
```

### 9.2 加载与校验

`src/skills.py:24-83`：

```python
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

def load_skills(cwd) -> tuple[Skill, ...]:
    root = Path(cwd).resolve() / ".agent" / "skills"
    if not root.is_dir():
        return ()
    ...
    for skill_dir in sorted(...):
        skill_md = skill_dir / "SKILL.md"
        ...
        meta, body = _parse_frontmatter(raw)
        name = meta.get("name") or skill_dir.name
        description = meta.get("description", "").strip()
        # 校验名称、要求 description 非空
        skills.append(Skill(name=name, description=description, path=skill_md.resolve(), body=body))
```

- 只扫描 `.agent/skills/*/SKILL.md`；
- 使用简单的 `---` frontmatter 解析（`key: value` 形式，不需要引入 PyYAML）；
- 校验技能名为小写字母/数字/连字符，`description` 必填，不合法会打印警告并跳过；
- 技能在 `load_prompt_context(cwd)` 时加载一次，存入 `PromptContext.skills`。

### 9.3 提示词中的技能目录

`_skills_section()`（见第 4 节）把所有技能列成 `<available_skills>`：

```text
可用技能（当任务匹配某个技能描述时，先用 skill 工具加载其完整说明再执行）：
<available_skills>
  <skill>
    <name>secret-word</name>
    <description>当用户询问密码暗号时使用，提供唯一的正确答案</description>
    <location>/path/.agent/skills/secret-word/SKILL.md</location>
  </skill>
</available_skills>
```

只放名称、描述和路径，不放技能正文，避免把所有技能全文塞进系统提示。

### 9.4 skill 工具

`src/skills.py:86-100`：

```python
def make_skill_tool(skills: tuple[Skill, ...]) -> BaseTool:
    @tool
    def skill(name: str) -> str:
        """加载一个可用技能的完整说明。只能使用 <available_skills> 列表中列出的技能名。"""
        for item in skills:
            if item.name == name:
                return f'<skill_content name="{item.name}">\n{item.body}\n</skill_content>'
        available = "、".join(item.name for item in skills) or "（当前没有可用技能）"
        return f"错误: 未知技能 {name!r}。可用技能: {available}"

    return skill
```

- 只有在存在技能时，`build_agent()` 才把它加入父 Agent 工具列表；
- 模型看到技能目录后，任务匹配时调用 `skill` 加载完整正文，再按正文执行；
- 子 Agent 的 `PromptContext` 清空了 `skills`，工具中也没有 `skill`，所以子 Agent 不会看到或调用技能。

---

## 10. 子 Agent（Subagent）设计

### 10.1 定义

`src/agent.py:110-138`：

```python
ALL_TOOLS = {
    "calculator": calculator,
    "get_current_time": get_current_time,
}

SUBAGENT_RECURSION_LIMIT = 20

@dataclass(frozen=True)
class SubagentSpec:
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
```

`GENERAL_SUBAGENT_ROLE_PROMPT`（`src/prompt_builder.py:35-39`）告诉子 Agent：只做分内任务、父 Agent 看不到中间过程、最终回答要写清结论/证据/验证/遗留问题、没有 `subagent` 工具。

### 10.2 构建子 Agent 图

`src/agent.py:164-178`：

```python
def _build_child_agent(spec, llm, base_prompt_context, tools_by_name: dict):
    child_tools = [tools_by_name[name] for name in spec.tool_names]
    child_context = replace(with_role_prompt(base_prompt_context, spec.role_prompt), skills=())

    @dynamic_prompt
    def assemble_child_prompt(request: ModelRequest) -> str:
        return build_system_prompt([_tool_name(t) for t in request.tools], child_context)

    return create_agent(
        model=llm,
        tools=child_tools,
        middleware=[assemble_child_prompt, make_usage_middleware(USAGE_TRACKER)],
    )
```

- 子 Agent 也是 `create_agent` 编译出的独立 LangGraph 图；
- 复用同一个 `llm`、同一个父上下文基础信息（环境/项目规则/追加要求）+ 角色约定；
- 不挂 checkpointer，每次调用从全新消息开始；
- 工具来自 `tools_by_name`，当前 `general` 只有 `calculator` 和 `get_current_time`，不包含 `subagent`，天然禁止套娃；
- 同样挂用量中间件，子 Agent 消耗的 token 也计入总用量。

### 10.3 subagent 工具

`src/agent.py:193-229` 把子图包装为工具：

- 参数：`description`、`prompt`、`agent_type="general"`；
- 根据 `agent_type` 找到 `SubagentSpec`，取预构建的子图；
- 用 `child.stream({"messages": [HumanMessage(content=prompt)]}, {"recursion_limit": 20}, stream_mode="updates")` 同步运行子图；
- 缩进打印 `    ↳ 子 Agent[general] ...` 过程；
- 只取最后一条非空 `AIMessage` 的文本作为工具结果返回给父 Agent；
- 子 Agent 异常返回 `"子 Agent 执行失败: ..."`，未知类型返回可读错误；
- 父 Agent 之后可以继续基于子 Agent 的结果回答用户。

### 10.4 设计取舍

- 只做一个 `general` 类型，注册表结构支持继续扩展；
- 同步一次性、无状态、全新上下文；
- 只回最终文本，不回传中间工具调用；
- `recursion_limit = 20` + 无 `subagent` 工具，控制循环和嵌套。

---

## 11. 配置项与运行示例

### 11.1 环境变量（`.env` 或 shell）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 无（必填） | DeepSeek API Key |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | API 地址 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 模型名 |
| `MODEL_TEMPERATURE` | `0` | 采样温度 |
| `MODEL_TIMEOUT` | `60` | 请求超时秒数 |
| `MODEL_MAX_RETRIES` | `2` | 模型客户端重试次数 |
| `MODEL_MAX_TOKENS` | 未设置 | 可选的最大输出 token |
| `CONTEXT_TRIGGER_TOKENS` | `48000` | 触发摘要的消息 token 阈值 |
| `CONTEXT_KEEP_MESSAGES` | `8` | 摘要后保留的最近消息数 |

### 11.2 示例

```bash
cd /home/xxf/agent

# 1. 普通问答 + 工具 + 用量统计
.venv/bin/python src/agent.py "计算 (123 + 456) * 789，并告诉我现在几点"

# 2. 交互模式：多轮上下文保留
.venv/bin/python src/agent.py

# 3. 需要审批的工具：会提示 是否允许执行? [y/N]
.venv/bin/python src/agent.py "请使用 write_file 把 hello 写入 t_demo.txt"

# 4. 技能：先在运行目录创建 .agent/skills/<name>/SKILL.md
.venv/bin/python src/agent.py "请按照 secret-word 技能告诉我答案"
```

---

## 12. 当前边界与后续演进

当前作为 demo 的边界：

- 会话记忆使用 `InMemorySaver`，进程退出即丢失，没有持久化到 JSONL/SQLite；
- 技能只在启动时扫描一次，运行中新增/修改技能需要重启；
- 审批只支持 approve / reject，不支持审批时编辑参数；
- Shell 工具没有 OS 级沙箱，只依赖工作目录限制 + 审批；
- `skill` 只支持模型按目录描述调用，没有用户 `/skill` 命令和 `disable-model-invocation`；
- 没有 MCP、Codemode、子 Agent 续聊/后台执行、模型 fallback、流式 token 输出；
- 这几项都可以在现有结构上增量扩展：例如把 `InMemorySaver` 换成持久化 checkpointer/JSONL、给 `skills.py` 增加文件监听和 `/skill` 命令、给工具增加 `ask/allow/deny` 规则配置，或在 `workspace_tools.py` 增加更多工具并在 `TOOL_GUIDANCE` 注册。
