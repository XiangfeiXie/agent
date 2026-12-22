# 五款 CLI Agent 的 Agent / Subagent 实现对比

> **分析对象**：opencode（sst 当前版）、Claude Code（npm 1.0.128 打包产物）、pi、qwencli（Qwen Code）、deepseek-harness。
>
> **代码位置**：所有路径均相对于 `/home/xxf/`。其中 Claude Code 代码来自压缩后的 `claudecode/cli.js`，行号为该文件物理行号。
>
> **说明**：本文讨论的是“**主 Agent 怎么把任务交给另一个 Agent 去做**”这套能力，包括 Agent 的类型定义、子 Agent 的启动方式、上下文怎么传、工具权限怎么限制、结果怎么回传。会话标题、摘要压缩这类辅助角色只作为补充提及。

---

## 0. 关键设计数据速查表

| 关键数据 | opencode (sst) | Claude Code | pi | qwencli | deepseek-harness |
|---|---|---|---|---|---|
| 内置 Agent / 子 Agent 类型数量 | 6 个（主 Agent `build`；子 Agent `general` / `explore`；隐藏辅助 `compaction` / `title` / `summary`） | 3 个内置（`general-purpose` / `statusline-setup` / `output-style-setup`）+ 自定义/插件 Agent | 0 个内置 subagent 工具（`coding-agent` 只有基础工具） | 6 个内置（`general-purpose` / `Explore` / `statusline-setup` / `review-agent` / `claude-code` / `codex`）+ `fork` 伪 Agent | 6 个 provider（`spawn` / `fork` / `claude-code` / `codex` / `acp` / `dsh-sdk`） |
| 嵌套深度 / 套娃限制 | 默认 `experimental.subagent_depth = 2` | 不可嵌套（子 Agent 强制移除 `Task` 与 `ExitPlanMode`） | 无内置 subagent | 无通用深度参数；`fork` 不可嵌套，嵌套子 Agent 只能前台 | `maxDepth` 默认 1，深度持久化在 session header；达限注入 runtime context |
| 并发 / 后台 / 轮数上限 | 子 Agent 总是后台；可并行；压缩快照最多 20 个（运行中优先、空闲最多 10 个：`MAX_IDLE=10`、`MAX=20`） | 同步前台；并行靠同一消息多个 `Task` 调用；无后台/单轮上限参数 | 无内置 subagent；codemode 默认 2 个 worker | 后台并发默认 10（`QWEN_CODE_MAX_BACKGROUND_AGENTS`），支持按模型上限；`fork` 默认最多 200 轮 | 后台并发；`maxActiveSubagents` 控制树容量（具体值由宿主配置）；根名 `lead`，子名 1–32 位小写字母/数字/连字符，兄弟唯一 |
| 上下文继承 / 续聊 | 全新独立会话；传 `sessionID` 可续聊；默认 1 层内 | 全新上下文；一次调用无状态、不可续聊 | 宿主/SDK 自行创建多个 `Agent`，本 Agent 自身无 subagent | 普通子 Agent 全新；`fork` 继承父历史（全部/最近 N 轮）；后台可 `send_message` 续聊 | `spawn` 全新；`fork` 继承父已完成轮次；本地可续聊 + 冷恢复；外部 provider 一次性不可续聊 |
| 上下文/结果与权限边界 | 独立 session；只回传最终文本；Agent 级权限 allow/ask/deny；`subagent` 调用二次鉴权 | 独立 messages；只回传最终文本 + 用量统计；沿用父权限上下文；工具白名单过滤 | 每个 `Agent` 独立 messages/systemPrompt/tools；`beforeToolCall/afterToolCall` 审批；无内置权限策略 | 独立 `deriveConfig` 环境；子 Agent 系统提示词来自定义；`tools`/`disallowedTools`、`approvalMode`（含 `bubble`）、worktree/容器/外部执行器限制 | 独立 Session/系统提示；`SUBAGENT_DELEGATION_CONTEXT` 锁定权限沙箱；可选 `agentPreset`、`outputSchema`（结构化输出）；能力不匹配启动前拒绝 |

---

## 1. 统一对比标准

和系统提示词分析一样，这里也先用 5 个问题（S1–S5）统一理解每个项目的实现：

| 维度 | 通俗理解 | 具体看什么 |
|---|---|---|
| **S1 Agent 是什么、怎么定义** | 有哪些 Agent？主 Agent 和子 Agent 怎么区分？怎么新增一个？ | 内置 Agent 列表、配置文件/插件/代码定义；每个 Agent 有哪些字段（名字、描述、提示词、工具、模型、权限、是否后台等） |
| **S2 子 Agent 怎么启动和运行** | 模型通过什么方式叫出一个子 Agent？马上返回还是等它做完？进程内还是独立进程？ | 触发工具（如 `subagent` / `Task` / `Agent`）、参数、前台/后台、并行、续聊、进程内/外 |
| **S3 子 Agent 看到什么上下文和提示词** | 子 Agent 是“白纸一张”还是能看到父对话？它的人设是什么？结果怎么描述？ | 全新上下文 vs 继承父对话（fork）；子 Agent 的 system prompt；是否共享工具/MCP；给父 Agent 的结果格式 |
| **S4 工具、权限和资源边界** | 子 Agent 能干什么？不能干什么？能套娃吗？能开多少个？能用别的模型吗？ | 工具白名单/黑名单、权限审批模式、嵌套深度、并发上限、模型覆盖、工作目录/worktree 隔离 |
| **S5 结果回传、生命周期与辅助角色** | 子 Agent 做完后结果怎么回来？能不能继续追问、取消、查看状态？ | 同步返回 / 后台通知；续聊与恢复；取消和中断；列表查询；持久化；标题/摘要等辅助 Agent |

后面每个项目都严格按 S1–S5 展开，最后用同一张表横向对比。

---

## 2. opencode（sst 当前版）

### 2.1 一句话概括

opencode 把“Agent”做成一种通用配置：每个 Agent 有自己的提示词、模型、权限和运行模式（主 Agent / 子 Agent / 隐藏工具 Agent）。子 Agent 由 `subagent` 工具启动，**全部在后台运行**，每次启动都是独立会话，父 Agent 通过 `<background-result>` 消息收到结果。

### 2.2 S1：Agent 是什么、怎么定义

`opencode-sst/packages/core/src/agent.ts:20-34` 定义了 Agent 的基本概念：

- 默认 Agent ID 是 `build`（`const defaultID = ID.make("build")`）；
- Agent 记录包含 `id / name / description / mode / hidden / system / model / permissions / steps / request / color` 等字段；
- `mode` 区分主 Agent（如 `primary`）和子 Agent（`subagent`）；
- 只有 `mode !== "subagent"` 且非 `hidden` 的 Agent 才会出现在“可选择的主 Agent”列表里（`agent.ts:39-53`）。

内置 Agent 在 `opencode-sst/packages/core/src/plugin/agent.ts:62-124` 注册：

```ts
editor.update(Agent.defaultID, (item) => {
  item.name = Agent.Name.make("Build")
  item.description = "The default agent. Executes tools based on configured permissions."
  item.mode = "primary"
  ...
})

editor.update(Agent.ID.make("general"), (item) => {
  item.name = Agent.Name.make("General")
  item.description =
    "General-purpose agent for researching complex questions and executing multi-step tasks. ..."
  item.mode = "subagent"
  item.permissions.push({ action: "question", resource: "*", effect: "deny" })
})

editor.update(Agent.ID.make("explore"), (item) => {
  item.name = Agent.Name.make("Explore")
  item.description = "Read-only search agent for broad searches, ..."
  item.system = PROMPT_EXPLORE
  item.mode = "subagent"
  item.permissions.push({ action: "*", resource: "*", effect: "deny" }, ...)
})
```

可以看到内置了：

| Agent | 模式 | 作用 |
|---|---|---|
| `build`（显示名 Build） | primary | 默认主 Agent |
| `general`（General） | subagent | 通用子 Agent，可并行处理多步任务；禁止 `question` 权限 |
| `explore`（Explore） | subagent | 只读搜索专家，使用专用系统提示词 `PROMPT_EXPLORE`，权限全部 deny 后再单独放开只读工具 |
| `compaction` | primary + hidden | 上下文压缩 |
| `title` | primary + hidden | 生成会话标题 |
| `summary` | primary + hidden | 生成会话总结 |

用户还可以用 Markdown 文件定义自己的 Agent。`opencode-sst/packages/core/src/config/plugin/agent.ts:88-108` 会把配置合并到 Agent 上，支持字段：

```ts
if (item.model !== undefined) agent.model = { ... }
if (item.system !== undefined) agent.system = item.system
if (item.description !== undefined) agent.description = item.description
if (item.mode !== undefined) agent.mode = item.mode
if (item.hidden !== undefined) agent.hidden = item.hidden
if (item.steps !== undefined) agent.steps = item.steps
if (item.permissions !== undefined) {
  agent.permissions.push(...expandPermissions(item.permissions, global.home))
}
```

### 2.3 S2：子 Agent 怎么启动和运行

启动入口是 `subagent` 工具（`opencode-sst/packages/core/src/tool/plugin/subagent.ts`）。

**输入参数**（`subagent.ts:33-47`）：

```ts
export const Input = Schema.Struct({
  agent: Schema.String,       // 使用哪种 Agent，如 "general" / "explore"
  description: Schema.String, // 3-5 个词的显示标签
  prompt: Schema.String,      // 交给子 Agent 的任务
  model: Schema.optionalKey(Schema.String),     // 可选，"providerID/modelID#variant"
  sessionID: Schema.optionalKey(SessionSchema.ID), // 可选，给已有子 Agent 发后续消息
})
```

**运行方式：总是后台。**

`subagent.ts:54-66` 的工具说明直接写明：

```text
Spawns an agent in a child session to work on the specified task.
Subagents always run in the background: the call returns immediately with a sessionID,
and you receive a `<background-result kind="subagent">` message each time the child goes idle...
New child sessions start with fresh context, so include all relevant context and instructions
when you don't pass a sessionID.
Pass the returned sessionID to continue that specific child conversation. A follow-up to a
running child joins its current run.
```

工具执行的核心逻辑（`subagent.ts:88-210`）：

1. 检查当前会话的嵌套深度是否超限（`SubagentDepth.reached`）；
2. 查找并校验目标 Agent：不能是 `primary` 模式；还要通过权限检查 `permission.assert({ action: "subagent", resources: [agent.id] })`；
3. 如果传了 `sessionID`，确认该会话确实是当前会话的子会话（`existing.parentID === context.sessionID`）；如果切换了 Agent 类型则同步切换子会话的 Agent，也可以切换模型；
4. 没传 `sessionID` 时新建一个子会话：

   ```ts
   const child = existing ?? (yield* sessions.create({
     parentID: context.sessionID,
     title: input.description,
     agent: agent.id,
     model,
   }))
   ```

5. 给子会话发首条消息。新建时会在任务前加一句身份说明（`subagent.ts:187-190`）：

   ```ts
   text: existing === undefined
     ? ["You are a subagent spawned by another session.", input.prompt].join("\n")
     : input.prompt,
   ```

6. 通过 `subagents.start(recovery)` 启动一个后台 Job，然后立即返回：

   ```ts
   return backgroundResult(child.id, flags.current().subagent_join.enabled)
   ```

返回给模型的内容是（`subagent.ts:20-31`）：

```text
The subagent is working in the background (sessionID: ...). You will receive a
<background-result kind="subagent"> message when it goes idle...
DO NOT sleep, poll, proactively check on its progress, or duplicate this subagent's work.
Work on non-overlapping tasks, or briefly tell the user what you launched and end your response.
To send it follow-ups or change its instructions while it runs, call subagent again with this sessionID.
```

**可用子 Agent 列表动态注入工具描述**（`subagent.ts:237-255`）：

```ts
const available = (yield* agents.list())
  .filter((agent) =>
    agent.mode !== "primary" &&
    !agent.hidden &&
    Permission.evaluate(name, agent.id, selected.permissions).effect !== "deny")
  .toSorted((a, b) => a.id.localeCompare(b.id))
if (available.length === 0) return
tool.description = [
  tool.description,
  "",
  "Available subagents:",
  ...available.map((agent) =>
    `- ${agent.id}: ${agent.description ?? "This subagent should only be called when explicitly requested."}`),
].join("\n")
```

也就是说模型每次发请求时，`subagent` 工具的说明都会按“当前 Agent 有权限调用的子 Agent”重新生成。

**Code Mode 里的另一种入口**：开启脚本模式后，模型还可以在 `execute` 脚本里调用全局 `agent()` / `agent.start()`（`opencode-sst/packages/core/src/codemode/agents.ts:245-275`）：

```text
- await agent(prompt, { schema?, agent?, model?, label?, retries? }) runs one child with tools and
  no parent history, waits for it, and returns its final text or a value checked against schema.
- const w = await agent.start({ agent?, model?, label? }) starts a reusable worker that keeps its
  history for this script. await w.ask(message, { schema?, retries? }) runs one turn and returns its
  reply... await w.stop()... await w.close() disposes of it.
```

与 `subagent` 工具的区别：`agent()` 是同步等待结果的子任务，支持用 JSON Schema 校验最终返回值；`agent.start()` 是一个可复用、多轮问答的 worker；两者都支持 `Promise.allSettled` 并行跑多个子任务。

### 2.4 S3：子 Agent 看到什么上下文和提示词

- **全新上下文**：子 Agent 是独立会话，不继承父对话历史；首条消息前只加一句 `You are a subagent spawned by another session.`，其余上下文都要父 Agent 写进 `prompt`。
- **独立系统提示**：子 Agent 的系统提示来自该 Agent 的 `system` 字段；例如 `explore` 使用 `PROMPT_EXPLORE`（`opencode-sst/packages/core/src/plugin/agent.ts:8-18`）：

  ```ts
  const PROMPT_EXPLORE = `You are a file search specialist. You excel at thoroughly navigating and exploring codebases.
  ...
  - You MUST NOT create, modify, delete, move, or copy files, including temporary files and reports
  - Shell commands MUST be read-only. ...
  ```

- **模型选择**：优先级是工具参数 `model` > 子 Agent 配置的 `model` > 继承父 Agent 模型；继承父模型时会去掉 `persistent` 推理变体（`subagent.ts:132-144`，注释说明子 Agent 是独立对话，不应隐式继承持久推理状态）。
- **只回传最终文字**：后台任务结束时，`SubagentCompletion` 取子会话最后一条 assistant 文本（没有文本时用 `"Subagent completed without a text response."`），包装成父会话的合成消息（`opencode-sst/packages/core/src/session/subagent-completion.ts:76-108`）：

  ```ts
  yield* sessions.synthetic({
    ...,
    sessionID: recovery.parentSessionID,
    description: recovery.description,
    text: BackgroundResult.render(
      `kind="subagent" sessionID="${recovery.childSessionID}" state="${state}" description="${recovery.description}"`,
      formatted,
    ),
    metadata: { source: "subagent", childID: recovery.childSessionID, agent: recovery.agent, state: input.status },
  })
  ```

  父 Agent 看不到子 Agent 的中间工具输出和完整对话记录；如果子 Agent 还有正在运行的 shell 等后台工作，报告里会追加 `Background work still running:` 列表（`subagent-completion.ts:34-60`）。

### 2.5 S4：工具、权限和资源边界

- **权限按 Agent 配置**：权限规则是 `{ action, resource, effect: allow | ask | deny }` 形式。比如 `general` 禁止 `question`；`explore` 先全量 deny，再只放开 `shell / grep / glob / webfetch / websearch / read`，读取 `.env` 需要询问，并明确 deny `subagent`（禁止子 Agent 再开子 Agent）。
- **权限检查在工具层再做一次**：调用 `subagent` 时会检查发起方是否有权调用指定 Agent ID；同时 `subagent` 工具列表也只展示该 Agent 有权限调用的子 Agent。
- **嵌套深度**：`opencode-sst/packages/core/src/session/subagent-depth.ts:8-22`：

  ```ts
  const limit = Config.latest(yield* config.entries(), "experimental")?.subagent_depth ?? 2
  let current = parent
  for (let depth = 0; depth < limit; depth++) {
    if (!current.parentID) return undefined
    const next = yield* sessions.get(current.parentID)
    if (!next) return undefined
    current = next
  }
  return limit
  ```

  默认最多 2 层父子关系，可在 `experimental.subagent_depth` 配置；超过时直接报错 `Subagent depth limit reached`。

- **模型限制**：`model` 参数明确要求必须是 chat 模型（图像、决策模型不能跑子 Agent），且只有用户明确要求时才应设置。
- **运行隔离**：子 Agent 是独立 session（有自己的消息、存储、压缩上下文）；任务作为独立后台 Job 由 `SubagentJob` 管理（`opencode-sst/packages/core/src/session/subagent-job.ts`），取消时会触发中断或停止整棵子树。

### 2.6 S5：结果回传、生命周期与辅助角色

- **后台结果通知**：子 Agent 空闲（一轮结束）时，父会话收到 `<background-result kind="subagent" sessionID="..." state="...">` 合成消息；结果状态取 job 状态（`completed` / `error` / `cancelled`）。如果父会话里有多个后台任务，消息会列出仍在运行的其他任务。
- **续聊与复用**：再次调用 `subagent` 并传入之前返回的 `sessionID`，可以给正在运行或已结束的子 Agent 发后续消息；运行中的子 Agent 会“加入当前运行”（join），不会另起一份工作。
- **取消与恢复**：`subagent-job.ts` 把子 Agent 包装成后台 Job：支持取消钩子、等待持有的空闲状态（`awaitHeld`）、重启后 `rehydrate` 恢复。压缩时还会把当前仍存在的子 Agent 列表记到 `<subagents>` 元数据里（`opencode-sst/packages/core/src/session/compaction-subagents.ts`），最多保留运行中的加上最近空闲的条目（`MAX_IDLE = 10`、总数 `MAX = 20`）。
- **辅助 Agent**：`title`、`summary`、`compaction` 也是 Agent 记录，但 `hidden=true` 且权限全 deny；它们不走子 Agent 工具，而是被系统内部调用（起标题、生成总结、压缩上下文），说明 opencode 用同一套 Agent 抽象承载“主 Agent / 子 Agent / 系统内部 Agent”三种角色。

### 2.7 opencode 小结

| 维度 | 实现 |
|---|---|
| S1 定义 | Agent = 名字 + 描述 + 提示词 + 模型 + 权限 + 模式（primary/subagent）+ hidden；内置 build/general/explore + 隐藏辅助 Agent；支持 Markdown/配置自定义 |
| S2 启动 | `subagent` 工具，总是后台运行并立即返回 `sessionID`；Code Mode 另有同步 `agent()` 和可复用 `agent.start()` |
| S3 上下文 | 全新独立会话，不继承父历史；独立 system prompt；只回传最后一段 assistant 文本 |
| S4 边界 | 每个 Agent 独立权限集；`subagent` 调用二次鉴权；默认嵌套深度 2；模型可选；独立 session + 后台 Job |
| S5 回传 | `<background-result>` 合成消息；可用 `sessionID` 续聊；支持取消、重启恢复；title/summary/compaction 是隐藏内部 Agent |

---

## 3. Claude Code（npm 1.0.128 打包产物）

### 3.1 一句话概括

Claude Code 的“子 Agent”由 **`Task` 工具**（提示中称 Agent tool）触发：模型指定 `subagent_type`，主程序查找对应的 Agent 定义（内置或 `.claude/agents/*.md`），用该定义的系统提示词和工具集启动一个**一次性的子对话**，跑完后只把最终文字和统计信息作为工具结果返回。**每个子 Agent 调用都是无状态的**，不能再追问。

### 3.2 S1：Agent 是什么、怎么定义

Agent 定义的核心字段可以从解析函数和内置 Agent 看出来（`claudecode/cli.js:3488`）：

```js
{
  baseDir, agentType,          // 名称（唯一标识）
  whenToUse,                   // 什么时候该用，显示给主模型
  tools,                       // 工具列表，["*"] 表示全部
  systemPrompt,                // 子 Agent 的系统提示词
  source,                      // built-in / plugin / userSettings / projectSettings / ...
  filename,
  color?, model?               // 可选：sonnet / opus / haiku / inherit
}
```

**来源与加载**：

1. **内置 Agent**：`QT0()` 返回三个对象（`claudecode/cli.js:3487` 附近）：
   - `general-purpose`（`uu1`，`cli.js:3283`）：通用多步任务；`tools: ["*"]`，`model: "sonnet"`；
   - `statusline-setup`：配置状态栏；
   - `output-style-setup`：创建输出风格。
2. **Markdown 定义文件**：扫描 `.claude/agents/*.md` 等目录（用户级和项目级），由 `jz5()` 解析 frontmatter 的 `name/description/tools/model/color` 和正文作为 `systemPrompt`；插件也能提供带命名空间的 Agent（`COB()` 生成 `plugin:xxx:agent` 形式的 `agentType`）。
3. **合并优先级**：`IR(A)`（`claudecode/cli.js:3487` 附近）按顺序合并，后面的覆盖前面的同名 Agent：

   ```js
   let W=[built-in, plugin, userSettings, projectSettings, flagSettings, policySettings],
       J=new Map;
   for (let X of W) for (let F of X) J.set(F.agentType, F);
   ```

   即 **policy > flag > project > user > plugin > built-in**。

**主模型怎么知道有哪些 Agent？** Task 工具的描述函数 `tXB`（`claudecode/cli.js:3168`）会把当前可用 Agent 列表拼进工具说明：

```js
async function tXB(A){return`Launch a new agent to handle complex, multi-step tasks autonomously. 

Available agent types and the tools they have access to:
${A.map((Q)=>`- ${Q.agentType}: ${Q.whenToUse} (Tools: ${Q.tools.join(", ")})`).join(`
`)}

When using the Task tool, you must specify a subagent_type parameter to select which agent type to use.
...
```

### 3.3 S2：子 Agent 怎么启动和运行

**触发工具：`Task`**（代码变量 `b7 = "Task"`，`claudecode/cli.js:3300`）。

输入 schema `Wz5`（`cli.js:3300`）：

```js
var Wz5=_.object({
  description:_.string().describe("A short (3-5 word) description of the task"),
  prompt:_.string().describe("The task for the agent to perform"),
  subagent_type:_.string().describe("The type of specialized agent to use for this task")
})
```

调用过程（`cA1.call`，`claudecode/cli.js:3300`）：

```js
async*call({prompt:A,subagent_type:B},Q,Z,G){
  let I=Q.options.agentDefinitions.activeAgents,
      W=I.find((w)=>w.agentType===B);
  if(!W)throw new Error(`Agent type '${B}' not found. Available agents: ${I.map((w)=>w.agentType).join(", ")}`);
  ...
  let X=EM1(W.model,Q.options.mainLoopModel);   // 选模型
  ...
  let F=[];
  for await(let w of gu1({
    agentDefinition:W,
    promptMessages:[xA({content:A})],
    toolUseContext:Q,
    canUseTool:Z,
    isAsync:!1,
    recordMessagesToSessionStorage:!0
  })){
    F.push(w);
    ...
    // 把子 Agent 的工具调用/结果作为 tool progress 实时展示到父界面
    yield{type:"progress", toolUseID:`agent_${G.message.id}`, data:{...}}
  }
  ...
}
```

要点：

- **同步/前台执行**：Task 调用传入 `isAsync:false`，父流程会等子 Agent 跑完；没有内置“后台子 Agent + 稍后通知”的机制（1.0.128）。
- **并行方式**：工具描述 `tXB` 建议“如果需要并行，就在一条消息里同时发多个 Task 调用”。
- **每次调用独立**：工具描述明确写：
  ```text
  3. Each agent invocation is stateless. You will not be able to send additional messages to the agent,
  nor will the agent be able to communicate with you outside of its final result.
  ```
  不存在 `sessionID` 续聊参数。
- **进度回传**：子 Agent 的每一步 assistant/user 消息都会通过 `yield progress` 推给父界面（不会混入父模型的对话上下文）；子 Agent 的完整轨迹还会记录到 session storage（`recordMessagesToSessionStorage: !0`，最后调用 `tOB([...D,...f])`）。

### 3.4 S3：子 Agent 看到什么上下文和提示词

- **上下文是全新的**：调用 `gu1` 时没有传 `forkContextMessages`，所以消息列表 `D` 只有本次的 `promptMessages`（即任务文本）。它不会看到父对话历史，任务自包含。
- **系统提示词分两层**：
  1. Agent 自己的 `systemPrompt`；如果该 Agent 没写（例如某些自定义 Agent），就用默认常量 `Pq0`（`claudecode/cli.js:2433`）：

     ```js
     var Pq0="You are an agent for Claude Code, Anthropic's official CLI for Claude. Given the user's message, you should use the tools available to complete the task. Do what has been asked; nothing more, nothing less. When you complete the task simply respond with a detailed writeup.";
     ```

  2. 再经过 `jq0(T, F, O)` 追加环境信息 `C3B` 和一段统一的 Notes（`claudecode/cli.js:2433`）：

     ```js
     async function jq0(A,B,Q){
       let G=`\n${await C3B(B,Q)}`;
       return[...A,`

     Notes:
     - NEVER create files unless they're absolutely necessary for achieving your goal. ALWAYS prefer editing an existing file to creating a new one.
     ...
     - Agent threads always have their cwd reset between bash calls, as a result please only use absolute file paths.
     - In your final response always share relevant file names and code snippets. ... MUST be absolute. Do NOT use relative paths.
     - For clear communication with the user the assistant MUST avoid using emojis.`,G]
     }
     ```

- **结果格式**：Task 工具的输出 schema `Jz5`（`claudecode/cli.js:3300`）包含：
  - `content`: 子 Agent 最后一条 assistant 消息里的文本块；
  - `totalToolUseCount`、`totalDurationMs`、`totalTokens`、`usage` 等统计。
  
  也就是说父模型拿到的只有最终回答和用量统计，不是子 Agent 的中间消息；父 Agent 负责把结果转述给用户（`tXB` 中写明“The result returned by the agent is not visible to the user”）。

### 3.5 S4：工具、权限和资源边界

- **工具白名单与过滤**：`iA1(A.tools, Q.options.tools, A.source)`（`claudecode/cli.js:3238`）负责把 Agent 声明的 `tools` 解析成实际可用的工具：
  - `tools: ["*"]`：取主会话全部可用工具，再过滤掉禁用集合；
  - 普通工具名：在 `Map` 里查找有效工具，无效名字记录下来；
  - **子 Agent 特殊限制**（`cli.js:3337`）：
    ```js
    var qL0=new Set([VO.name,b7]), EL0=new Set([...qL0]),
        LRB=(A)=>A.filter((B)=>!EL0.has(B.name));
    ```
    其中 `b7` 是 `"Task"`，`VO` 是 `ExitPlanMode`。也就是说**所有子 Agent 都拿不到 `Task` 工具**，从机制上禁止“子 Agent 再开子 Agent”；`ExitPlanMode` 也不会给子 Agent。非内置来源的 Agent 还会被二次过滤。
- **模型选择**：`EM1(model, parentModel)`（`claudecode/cli.js:1017`）：

  ```js
  function EM1(A,B){
    if(process.env.CLAUDE_CODE_SUBAGENT_MODEL)return process.env.CLAUDE_CODE_SUBAGENT_MODEL;
    if(!A)return WM(y80);
    return A==="inherit"?B:WM(A);
  }
  ```

  即环境变量 `CLAUDE_CODE_SUBAGENT_MODEL` > Agent 定义里的 `model`（`"inherit"` 时用主对话模型）> 默认子 Agent 模型。

- **权限沿用父上下文**：`gu1` 接收 `toolUseContext: Q`（包含 `toolPermissionContext`）和 `canUseTool: Z`，子 Agent 执行工具时的确认/拒绝逻辑走同一套机制。
- **没有内置嵌套深度参数、并发上限、后台队列**：因为 Task 工具被移出子 Agent 工具集，天然只有一层；并发由主模型一次发多个 Task 调用实现；执行是同步等待。

### 3.6 S5：结果回传、生命周期与辅助角色

- **同步返回**：Task 工具调用结束时返回 `{ content, totalToolUseCount, totalDurationMs, totalTokens, usage }`。
- **生命周期钩子**：hooks 里定义了 `SubagentStop` 事件（“Right before a subagent (Task tool call) concludes its response”），允许外部命令在子 Agent 结束前介入。
- **轨迹与进度**：子 Agent 的中间消息以 progress 形式推给父界面，并写入 session storage；但不会进入父模型的 messages。
- **辅助/专用 Agent**：内置 `output-style-setup`、`statusline-setup` 由对应斜杠命令通过 Task 调用（例如 statusline 命令会要求主模型 `Create a Task with subagent_type "statusline-setup"`）；另外还有 `session-memory` 等内部 Agent 定义。整体上 Claude Code 的 Agent 定义是一个统一列表，内置和用户自定义 Agent 都走同一个 `Task` 启动路径。

### 3.7 Claude Code 小结

| 维度 | 实现 |
|---|---|
| S1 定义 | 内置 3 个 + `.claude/agents/*.md` 自定义 + 插件；字段：agentType/whenToUse/tools/systemPrompt/model/color；优先级 policy > flag > project > user > plugin > built-in |
| S2 启动 | `Task` 工具，参数 description/prompt/subagent_type；同步执行，一次调用无状态；并行靠多个 Task 调用 |
| S3 上下文 | 全新上下文只看 prompt；systemPrompt 默认 `Pq0` + 环境块 + 公共 Notes；只返回最终文本与用量统计 |
| S4 边界 | 工具按白名单解析；子 Agent 强制去掉 `Task` 与 `ExitPlanMode`（禁止套娃）；模型可用环境变量/Agent 配置/继承父模型 |
| S5 回传 | 同步工具结果；progress 流式展示但不进父上下文；`SubagentStop` hook；无后台通知、无续聊 |

---

## 4. pi

### 4.1 一句话概括

pi 核心采用“**只提供单 Agent 运行时，不内置子 Agent 编排**”的路线：`packages/agent` 是一个可复用的 Agent 循环库（`Agent` 类 + `runAgentLoop`），`coding-agent` 只内置文件/shell 类工具，**没有内置 `subagent` / `Task` 这样的委派工具**。想实现多 Agent 协作，要么由宿主/SDK 自己创建多个 `Agent` 实例，要么通过扩展注册工具来实现。

### 4.2 S1：Agent 是什么、怎么定义

pi 有两层：

1. **运行时层 `packages/agent`**：`Agent` 类是一个完整的单 Agent 执行单元。`packages/agent/src/agent.ts:78-100`：

   ```ts
   /** Initial state for {@link Agent}. `systemPrompt` and `tools` become the leading system message unless `messages` already starts with one. */
   ...
   const initialMessage = createInitialSystemMessage(initialState?.systemPrompt, tools.map(toToolDeclaration));
   if (messages[0]?.role !== "system" && initialMessage) messages.unshift(initialMessage);
   ```

   `Agent` 自己维护 `messages`、`model`、`tools`、`systemPrompt`，并提供 `prompt()`、`continue()`、`steer()`、`followUp()`、`abort()`、`waitForIdle()` 等方法（`agent.ts:313-410`）。

2. **CLI 层 `packages/coding-agent`**：只有一个主会话 Agent，工具定义在 `packages/coding-agent/src/core/tools/index.ts`，导出的是 `bash / powershell / edit / read / write / grep / find / ls` 等，**没有任何 agent/subagent 工具**。

    扩展可以注册自定义工具和钩子（`packages/coding-agent/src/core/extensions/types.ts:1722, 1754`：`before_agent_start`、`registerTool`），但核心没有“Agent 定义列表”这种概念。

### 4.3 S2：子 Agent 怎么启动和运行

核心没有内置启动入口。可用的底层机制只有：

- **直接创建多个 `Agent` 实例**：每个 `Agent` 有自己的 `messages` 数组和 `tools`，宿主或 SDK 可为子任务新建一个 `Agent` 并调用 `prompt()`；
- **扩展注册工具**：扩展可以用 `pi.registerTool()` 增加一个自定义工具，在工具执行函数内部再创建一个 `Agent` 或调用外部流程（这就是 pi 把“要不要子 Agent”交给扩展的原因）；
- **扩展的会话 `fork` 不是子 Agent**：`ctx.fork()`（`extensions/types.ts`）是复制/分叉当前会话（对话分支），不是启动独立子 Agent；
- **codemode 中的线索**：`packages/coding-agent/src/extensions/codemode/execute.ts:76-77` 注释提到“比如一个使用 codemode 的进程内 subagent 会占用 worker”，说明官方设想的 subagent 是由扩展/外部代码在进程内自己组装的，而不是 core 内置功能。

Agent 循环本身的能力在 `packages/agent/src/agent-loop.ts`：

- `runAgentLoop`（`:111`）负责一轮对话：流式调用模型、收集 `toolCalls`（`:268-279`）、执行工具（`:518` 起），再回到模型；
- 工具调用支持**顺序或并行**执行：`executeToolCalls` 会检查 `hasSequentialToolCall`，有需要顺序的工具就 `executeToolCallsSequential`（`:540`），否则 `executeToolCallsParallel`（`:592`）；
- 支持 `steer()`（运行中插话）和 `followUp()`（当前轮结束后的队列消息），以及 `abort()` 取消。

### 4.4 S3：子 Agent 看到什么上下文和提示词

因为核心没有子 Agent 概念，这部分取决于宿主或扩展怎么创建第二个 `Agent`：

- `Agent` 初始化时，`systemPrompt` 和 `tools` 会变成首条 system 消息（`packages/agent/src/agent.ts:86-87`）；
- `messages` 默认是空的（不传 `initialState.messages` 就是全新上下文）；想共享上下文需要宿主自己把消息复制进去；
- 没有内置的子 Agent 默认提示词、结果报告格式或完成通知协议。

### 4.5 S4：工具、权限和资源边界

- **工具边界**：每个 `Agent` 实例有自己的 `tools` 列表（`agent.ts:84-99`），宿主创建子 Agent 时可以传不同工具集；核心只执行被传入的工具，没有内置工具名过滤规则。
- **权限审批**：core 没有多 Agent 级别的权限模式；工具执行钩子 `beforeToolCall` / `afterToolCall` 可供宿主拦截（`agent.ts` AgentOptions），由扩展/宿主决定审批策略。
- **并发/深度/续聊**：没有内置深度限制、并发上限或子 Agent 注册表；多个 `Agent` 实例彼此独立，由宿主管理。
- **codemode 并发限制**：`execute.ts:65-70` 定义了共享的 QuickJS worker 上限（默认 2，可用 `PI_CODEMODE_MAX_WORKERS` 调整），并明确提到等待可能是为了“使用 codemode 的进程内 subagent”；这是运行资源约束，不是子 Agent 管理。

### 4.6 S5：结果回传、生命周期与辅助角色

- 结果就是宿主调用 `Agent.prompt()` / `continue()` 后得到的消息或事件流（`packages/agent` 通过事件 `subscribe` 暴露 `agent_start / turn_start / message_start / message_end / agent_end` 等）；
- 支持 `abort()` 取消、`waitForIdle()` 等待、`steer()` 插话、`followUp()` 排队 —— 这些是**单个 Agent 的队列控制**，不是父子 Agent 通信；
- 没有后台任务注册表、完成通知、子 Agent 列表、冷恢复这类能力；
- 辅助提示词方面只保留了上下文压缩摘要（`coding-agent/src/core/compaction`），没有 title/summary/subagent 专用提示词。

### 4.7 pi 小结

| 维度 | 实现 |
|---|---|
| S1 定义 | 没有内置“主/子 Agent 定义列表”；`packages/agent` 提供通用单 Agent 运行时，`coding-agent` 只含基础工具 |
| S2 启动 | 无内置 subagent 工具；由宿主/SDK 创建多个 `Agent` 实例或由扩展 `registerTool` 自行实现 |
| S3 上下文 | `Agent` 各自持有 messages/systemPrompt/tools；默认全新上下文，共享需宿主自己复制；无内置子 Agent 提示词模板 |
| S4 边界 | 每个 `Agent` 独立工具列表；`beforeToolCall/afterToolCall` 钩子供宿主做审批；无内置深度/权限/并发管理 |
| S5 回传 | 事件流/返回值由宿主消费；只有单 Agent 的队列与取消控制；无后台通知与子 Agent 生命周期 |

---

## 5. qwencli（Qwen Code）

### 5.1 一句话概括

qwencli 在五个项目里**内置子 Agent 功能最丰富**：支持普通子 Agent、继承上下文的 fork 子 Agent、前台/后台两种模式、团队协作（named teammates）、worktree 隔离、以及把工作交给外部 CLI（Claude Code / Codex）的能力。Agent 定义可以用 Markdown 文件（兼容 `.claude/agents/*.md` 风格）或代码内置。

### 5.2 S1：Agent 是什么、怎么定义

子 Agent 配置接口在 `qwencli/packages/core/src/subagents/types.ts:71-220`，主要字段：

```ts
export interface SubagentConfig {
  name: string;
  description: string;
  tools?: string[];            // 允许的工具白名单；省略=继承全部
  disallowedTools?: string[];  // 黑名单，在 tools 之后生效
  approvalMode?: string;       // default / plan / auto-edit / yolo / bubble
  systemPrompt: string;
  level: SubagentLevel;        // session > project > user > extension > builtin
  model?: string;              // 省略/inherit / fast / model-id / authType:model-id
  runConfig?: Partial<RunConfig>; // max_time_minutes / max_turns
  background?: boolean;        // 默认是否后台运行
  maxTurns?: number;
  mcpServers?: Record<string, unknown>;
  hooks?: Record<string, unknown>;
  executor?: SubagentExecutorSpec; // 外部执行器 { kind: 'acp' | 'codex', command, args? }
  ...
}
```

**加载优先级**（`types.ts:39-46` 注释）：`session` > `project`（`.qwen/agents/`） > `user`（`~/.qwen/agents/`） > `extension` > `builtin`。

**内置 Agent** 在 `qwencli/packages/core/src/subagents/builtin-agents.ts`：

| 名称 | 作用 | 关键配置 |
|---|---|---|
| `general-purpose` | 通用子 Agent（默认） | 系统提示词要求只完成分配任务、汇报结果/证据/改动/验证/阻塞；`tools` 省略即继承全部 |
| `Explore` | 文件搜索专家（只读） | 提示词开头明确 `READ-ONLY MODE - NO FILE MODIFICATIONS`；工具白名单 `read_file / grep / glob / shell / web_fetch / skill / lsp`，故意不给 `ask_user_question`（子 Agent 问人会卡住） |
| `statusline-setup` | 配置状态栏 | 只给 `read_file / write_file / edit` |
| `review-agent` | 代码审查分片 | 由 review 技能启动 |
| `claude-code` | 交给外部 Claude Code | `executor: { kind: 'acp', command: 'claude-agent-acp' }`，默认前台 |
| `codex` | 交给外部 Codex CLI | `executor: { kind: 'codex', command: 'codex' }`，默认前台，不支持消息与恢复 |

另外还有专门的 **fork 伪 Agent** `FORK_AGENT`（`qwencli/packages/core/src/tools/agent/fork-subagent.ts:28-40`），不是用户定义的，选择 `subagent_type: "fork"` 时使用。

### 5.3 S2：子 Agent 怎么启动和运行

**触发工具：`Agent` 工具**（`qwencli/packages/core/src/tools/agent/agent.ts:890` 的 `AgentTool`）。

参数定义 `AgentParams`（`agent.ts:285-336`）：

```ts
export interface AgentParams {
  description: string;        // 3-5 词简短描述
  prompt: string;             // 任务内容
  todo_id?: string;           // 关联的待办项 ID
  subagent_type?: string;     // 省略时默认 general-purpose；"fork" 表示 fork
  model?: string;             // 可覆盖模型（fork 不允许）
  fork_turns?: ForkTurns;     // 仅 fork：'all' 或正整数，继承最近多少轮用户消息
  fork_tools?: string[];      // 仅 fork：限制实际可执行工具（但声明保持与父一致以复用缓存）
  fork_profile?: string;      // 仅 fork：项目里的 fork 配置档
  run_in_background?: boolean;
  name?: string;              // 设置后作为团队成员（teammate）启动
  plan_mode_required?: boolean;
  read_only?: boolean;        // 团队成员只读
  isolation?: 'worktree';     // 创建临时 git worktree 隔离修改
  working_dir?: string;       // 固定在调用方已有的 worktree 中
}
```

**运行模式**（工具描述与 `execute` 逻辑，`agent.ts:1095-1151`、`3110-3306`）：

1. **普通子 Agent（默认）**：
   - 省略 `subagent_type` 或指定内置/自定义名称 → `subagentManager.loadSubagent(name)` 加载定义；
   - 默认**不带父对话上下文**，必须靠 `prompt` 自包含；
   - 顶层普通子 Agent 是否后台：显式 `run_in_background` > 定义里的 `background` > `agents.defaultBackground`（默认 `true` 后台）；
   - `run_in_background: false` 时前台执行，结果作为普通工具结果内联返回；默认后台时通过 `BackgroundTaskRegistry` 管理，完成后在下一次对话以 `<task-notification>` 通知父 Agent；
   - 嵌套子 Agent（子 Agent 再调 Agent 工具）只能前台执行，显式 `run_in_background: true` 会被拒绝（因为嵌套子 Agent 收不到后台完成通知）。
2. **fork 子 Agent**（`subagent_type: "fork"`）：
   - 是显式选择，不省略不会默认 fork；
   - 继承父对话上下文（默认 `fork_turns: "all"`，也可只取最近 N 轮真实用户消息）；
   - `systemPrompt: 'You are a forked worker process. Follow the directive in the conversation history. Execute tasks directly using available tools. Do not spawn sub-agents.'`（`fork-subagent.ts:33-34`）；
   - 用 `AsyncLocalStorage` 标记当前正在 fork 执行，禁止在 fork 里再 fork（`fork-subagent.ts:44-64`）；
   - `FORK_DEFAULT_MAX_TURNS = 200`（`:44`）防止后台无限跑；
   - 不能设置 `model`（不同模型无法复用父 prompt 缓存）。
3. **团队成员（named teammate）**：设置了 `name` 且开启团队功能时，交给 `TeamManager` 启动，支持 `read_only`、`plan_mode_required` 等团队协作约束。
4. **外部 Agent**：内置 `claude-code` / `codex` 通过 `executor` 走 ACP / Codex 协议，用自己的认证和模型设置；`SubagentManager.createAgentHeadless` 里会校验外部执行器、信任目录和安全模式（`subagent-manager.ts:926-1040`）。
5. **资源限制**：后台并发默认 10（`background-tasks.ts:54`，可用 `QWEN_CODE_MAX_BACKGROUND_AGENTS` 调整），还支持按模型设置 `agents.maxParallelAgentsByModel` 并发上限。

### 5.4 S3：子 Agent 看到什么上下文和提示词

- **普通子 Agent**：全新上下文，不收父对话历史；系统提示词来自 Agent 定义的 `systemPrompt`（内置 general-purpose / Explore 等有现成模板；自定义来自文件正文）；可以在消息里用 `${variable}` 模板（`types.ts` 注释）。
- **fork 子 Agent**：继承父对话历史（完整历史或最近 N 轮用户消息），因此适合“需要大量父上下文”的任务；因为和父共享 prompt cache，所以不宜换模型。
- **上下文构建**：`SubagentManager.createAgentHeadless()`（`subagent-manager.ts:926`）为每个子 Agent 构造一份派生 `Config`（`buildSubagentContextOverride`，`:1288-1310` 起）：
  - 用 `deriveConfig(runtimeContext, ...)` 派生独立配置；
  - 合并 per-agent `mcpServers`（覆盖同名父级服务器，受安全模式约束）；
  - 应用 per-agent hooks、工具配置、模型配置等；
  - 子 Agent 结束后通过 `dispose()` 清理专属资源（MCP 连接、hook 注册等）。
- **结果描述**：普通子 Agent 的系统提示词要求返回简洁报告，包含结果与关键证据、改动文件、验证情况、遗留问题；fork 的系统提示词要求遵循历史里的指令；父 Agent 的工具说明要求把子 Agent 结果当作“证据”看待，要自己核实后再转述用户（`agent.ts:1126-1129`）。

### 5.5 S4：工具、权限和资源边界

- **工具白名单/黑名单**：`tools` 是白名单（省略则继承父 Agent 全部工具）；`disallowedTools` 在之后生效，支持 `mcp__server` 形式屏蔽整个 MCP 服务器；`SubagentManager.resolveToolNames` / `findUnmatchedToolNames`（`subagent-manager.ts:1732, 1764`）负责校验和解析。
- **fork 的工具限制**：`fork_tools` 做的是“**声明保持不变、执行时限制**”——这样 fork 与父的工具声明完全一致，可以复用 prompt cache；`buildForkExecutionAllowlist` 会强制去掉 `ask_user_question`（`fork-subagent.ts:117-135`）。
- **权限模式**：`approvalMode` 支持 `default / plan / auto-edit / yolo / bubble`；`bubble` 是子 Agent 专属：后台运行需要确认时，把确认请求冒泡到父会话 UI，而不是自动拒绝（`types.ts:20-37, 96-106`）。
- **嵌套控制**：
  - 显式 `fork` 不能嵌套（`agent.ts:3130-3138` 直接返回错误）；
  - 嵌套子 Agent 不能后台运行（`agent.ts:3139-3146` 直接拒绝 `run_in_background: true`）；
  - fork 内部用 AsyncLocalStorage 防止递归 fork。
- **工作目录隔离**：`isolation: 'worktree'` 自动创建临时 git worktree，子 Agent 在独立工作树里改代码；没有改动时自动删除，有改动时返回 worktree 路径和分支。`working_dir` 可以固定在调用方已有的 worktree 中（由调用方负责清理）。
- **容器执行**：`executionBackend: 'container'` 只在顶层普通子 Agent 可用，不能与 fork、团队成员、外部执行器、MCP、hooks 混用；容器执行要求宿主启用对应能力，否则拒绝运行（`agent.ts:345-365`、`execution-backend.ts`）。
- **外部执行器限制**：声明 `executor` 的定义不能同时用 `tools/disallowedTools/mcpServers/hooks/model 覆盖` 等宿主能力（校验会拒绝）；安全模式禁止运行定义里自带的二进制执行器。

### 5.6 S5：结果回传、生命周期与辅助角色

- **前台普通子 Agent**：结果直接作为 Agent 工具返回值内联交给父模型（普通 tool result，不带 XML 外壳）。
- **后台子 Agent**：`BackgroundTaskRegistry`（`qwencli/packages/core/src/agents/background-tasks.ts:8-23`）说明：
  ```text
  - isBackgrounded: true entries persist across turns, emit a <task-notification> on terminal status
    (the parent's only return channel), and contribute to hasUnfinalizedTasks() so headless callers
    keep their loop alive.
  - isBackgrounded: false entries live for the duration of the parent's tool-call, ...
    deliver their result through the normal tool-result channel (no XML envelope)
  ```
  后台任务支持跨 turn 存活，完成后在下一次模型调用中以 `<task-notification>` 用户消息通知父 Agent；不能偷看/tail 子 Agent 输出，不能猜测结果，不能重复启动同一任务（`agent.ts` 工具描述 `## Working with background agents`，`:1135-1141`）。
- **团队与协作工具**：命名 teammate 走团队消息与共享任务列表；后台 Agent 可以通过 `send_message` 追加消息（运行中在下一轮边界收到，暂停的继续，已完成的在保留运行时上续聊），还有 `list_agents` 查看花名册、`task_stop` 等控制工具（工具描述 `:1126-1128` 以及 `background-tasks.ts` 中的引用）。这里的具体实现在 `core/src/agents/` / `team` 模块，本文不展开。
- **fork 和外部 Agent**：fork 完成也走通知；外部 `claude-code` / `codex` 默认前台，`codex` 明确不支持消息和恢复（`builtin-agents.ts:382-397`）。
- **辅助 Agent**：`statusline-setup`、`review-agent` 是内置定义；另有 `subagentGenerator.ts` 负责“让模型生成一个新的子 Agent 定义 Markdown”。
- **worktree 清理**：隔离 worktree 无改动自动清理，有改动保留路径和分支供父 Agent 审核合并。

### 5.7 qwencli 小结

| 维度 | 实现 |
|---|---|
| S1 定义 | `SubagentConfig` 非常完整（工具、权限、模型、后台、MCP、hooks、executor、worktree）；来源 session > project > user > extension > builtin；内置 general-purpose/Explore/statusline/review/claude-code/codex |
| S2 启动 | `Agent` 工具（参数含 subagent_type/model/fork_*/run_in_background/name/isolation/working_dir）；支持普通子 Agent、fork、团队 teammate、外部 CLI；默认后台、可前台 |
| S3 上下文 | 普通子 Agent 全新上下文；fork 显式继承父历史；`deriveConfig` + `buildSubagentContextOverride` 构建独立运行配置；系统提示词按定义 |
| S4 边界 | tools 白名单 + disallowedTools 黑名单；approvalMode（含 bubble）；fork 不能嵌套/不能改模型/执行时限制工具声明不变；worktree/容器/外部执行器差异限制；后台并发默认 10 |
| S5 回传 | 前台内联返回；后台 `<task-notification>` + 名册/消息/停止工具；可续聊；worktree 清理；辅助 Agent 与子 Agent 生成器 |

---

## 6. deepseek-harness

### 6.1 一句话概括

deepseek-harness 把子 Agent 做成了一套**提供方（Provider）体系**：同一个 `subagent` 工具可以指向不同的后端——进程内全新 spawn、进程内继承父历史的 fork、或进程外的 Claude Code / Codex / ACP / DSH SDK。它的抽象最完整：统一的能力声明、命名树、深度控制、可续聊会话、结果结算消息、以及 `send_message / list_agents / wait_agent / interrupt_agent` 控制工具。

### 6.2 S1：Agent 是什么、怎么定义

deepseek-harness 不再靠单个“Agent 定义列表”，而是把角色拆成两层：

1. **子 Agent 提供方 `SubagentProvider`**：每个后端声明三个关键属性（见下面各 provider 类）：
   - `capabilities`: 支持哪些启动能力（`agentOptions` / `agentPreset` / `outputSchema` / `depthLimit`）；
   - `inheritsParentContext`: 子 Agent 是否继承父对话历史；
   - `continuable`: 是否支持后续消息/冷恢复。
2. **委派工具 `tool-subagent`**：配置里指定用哪个 provider、工具名、模型选择、`maxDepth`、`agentPreset` 允许列表、`agentOptions` 默认值等（`deepseek-harness/packages/subagent/tool-subagent/src/index.ts:44-77`）。

内置提供方（`deepseek-harness/packages/subagent/`）：

| Provider | 进程 | 父上下文 | 可续聊 | 能力 |
|---|---|---|---|---|
| `spawn-in-process` | 进程内 | 否（全新） | 是 | agentOptions、独立 agentPreset、outputSchema、depthLimit |
| `fork-in-process` | 进程内 | 是（父已完成的轮次） | 是 | agentOptions、outputSchema、depthLimit（不支持独立 preset） |
| `claude-code` | 外部进程（官方 Agent SDK） | 否 | 否 | 无启动期能力（`NO_START_CAPABILITIES`） |
| `codex` | 外部进程（app-server） | 否 | 否 | 无启动期能力 |
| `acp` | 外部进程（ACP 协议） | 否 | 否 | 无启动期能力 |
| `dsh-sdk` | 外部进程（SDK JSON-RPC） | 否 | 否 | 仅 agentOptions |

源码中的定义非常直白，例如 `deepseek-harness/packages/subagent/subagent-fork-in-process/src/index.ts:34-43`：

```ts
class ForkInProcessProvider implements SubagentProvider {
  readonly capabilities: SubagentCapabilities = {
    agentOptions: true,
    agentPreset: false,
    outputSchema: true,
    depthLimit: true,
  }
  readonly inheritsParentContext = true
  readonly continuable = true
}
```

`spawn-in-process` 的差别只有 `inheritsParentContext = false` 和 `agentPreset: true`（`subagent-spawn-in-process/src/index.ts:34-43`）；外部 provider 都是 `NO_START_CAPABILITIES`（`out-of-process.ts` 定义），并且 `inheritsParentContext = false`。

**角色/人设不在 Agent 定义里，而在 `agentPreset`（预设组合）里**：`tool-subagent` 允许调用时传 `agent_preset` 选择一套独立的预设（persona + 工具组合等）；`spawn` 支持独立预设，`fork` 只继承父预设组合。

### 6.3 S2：子 Agent 怎么启动和运行

**触发工具：`subagent`（可配置工具名）**，定义在 `deepseek-harness/packages/subagent/tool-subagent/src/index.ts`。

参数（`:249-269`）：

```ts
parameters: {
  description: { type: 'string', required: true }, // 3-5 词显示描述
  name: { type: 'string' },                         // 可选，子 Agent 名字（默认 agent-1/agent-2...）
  prompt: { type: 'string', required: true },       // 任务
  agent_preset: { type: 'string', enum: [...] },    // 可选（配置允许时）
  provider / model / reasoning_effort,              // 可选（开启 modelSelection 时）
}
```

**执行逻辑**（`:288-360`）：

```ts
async execute(args, exec) {
  const parent = exec.agent
  ...
  const started = await ctx.subagents.startActivation({
    provider: config.provider,
    label: args.description,
    ...args.name === undefined ? {} : { name: args.name },
    ...request,
    signal: exec.signal,
    delivery: 'parent',
  })
  return { kind: 'activation' as const, name: started.name }
}
```

核心特点：

- **立即返回**：工具返回的是 `started subagent <name>`，真正的结果由子 Agent 运行时在完成时通过完成通知（settlement message）送回父 Agent；
- **并发安全**：`isConcurrencySafe: () => true`，引导文本（`:225`）要求模型“把独立委派放在同一条 assistant 消息里并发发起，继续做其他不冲突的工作；只等结果时结束当前轮，不要 sleep/轮询”；
- **两种投递模式**：`SubagentActivationSpec.delivery` 可为 `'parent'`（完成通知进入父模型）或 `'caller'`（只把结果返回给调用方程序，不通知父模型），后者给工作流/程序调用方用。

**Manager 内部如何创建**（`deepseek-harness/packages/subagent/subagent/src/manager.ts`）：

- `startLocal`（`:330`）负责进程内子 Agent：检查深度、预留兄弟名字、创建子 Session、写入 `subagent/descriptor` 和执行事件、提交初始任务；
- `startExternal`（`:455`）负责外部后端：同样预留名字、解析目录、调用 provider 的 `start()`，记录外部子 Agent；
- `materializeTracked`（`:1000-1120`）：
  - 如果 provider 继承上下文（fork），读取父会话到某个 `turn/end` 之前的事件作为 `seed`（`:1024-1071`），创建子 Agent 时把 seed 作为初始历史；
  - 否则用 `agents.create({ sessionId, meta })` 创建全新子 agent；
  - 如果是独立 preset，通过 `applyChildComposition` 挂载子作用域；
  - 配置了 `outputSchema` 时挂载结构化输出运行时（`structured.ts`）。

### 6.4 S3：子 Agent 看到什么上下文和提示词

- **spawn（全新）**：独立 Session、自己的 system prompt、**不继承父对话上下文**（`spawn-in-process/src/index.ts` 注释：“child starts fresh — it never sees the parent conversation”）。任务提示词必须自包含。
- **fork（继承父历史）**：读取父会话日志直到最后一个 `turn/end` 之前的全部事件作为初始 seed（`manager.ts:1024-1071`），所以子 Agent 能看到父对话已完成的轮次，但看不到正在进行中的当前轮；fork 是一次性快照，之后父级的更新不会同步给子 Agent。
- **子 Agent 的系统提示**：
  - 部署级系统提示默认与父相同；
  - 如果给子 Agent 指定了 `agentPreset`，会在子 Agent 自己的作用域里加载该预设的 persona / 工具组合等；
  - 冷恢复时支持用历史 descriptor 里的 `persona` 通过 `PERSONA_PREFIX_SECTION` 覆盖 persona（`child-agent.ts:213-219`）；
  - 子 Agent 的授权说明作为 **runtime context** 注入（`child-agent.ts:167-174, 207-211`）：
    ```ts
    export const SUBAGENT_DELEGATION_CONTEXT
      = 'You are a delegated subagent: your permission scope was fixed when you were started and cannot be '
        + 'widened from inside this session — operations that require approval are rejected automatically. '
        + 'When the task needs access beyond that scope, do not retry the denied operation; state the '
        + 'limitation in your reply so the delegating agent can handle it. Messages from other agents begin with '
        + '"Agent <name> sent a message:". ...'
    ```
- **结果交付引导**：任务 prompt 末尾自动追加一段 `withResultDeliveryGuidance`（`continuation-messages.ts:79-96`），告诉子 Agent：“父级不会收到你的完整记录、工具输出和推理，最终回答会自动交付，请在最终回答里包含结果和证据”。
- **结构化输出**：启动时如果传了 `outputSchema` 且 provider 支持，会给子 Agent 挂一个专属 `structured_output` 工具和提示段，要求子 Agent 最终必须调用该工具提交符合 schema 的结果（`structured.ts:20-28, 110-120`）；结果进入 `SubagentResult.structured`。
- **默认结果**：`SubagentResult.output` 是子 Agent 最后一条非空 assistant 消息；状态 `stopReason` 有 `completed / aborted / error / max-tokens / refusal`（`subagent/src/types.ts:236+`、`lifecycle.ts:70-100`）。

### 6.5 S4：工具、权限和资源边界

- **深度控制**：
  - 每个子 Agent 的深度 = 父深度 + 1，持久化在 session header 的 `delegationDepth` 里，恢复后不会变浅（`child-agent.ts:64-78`、`depth.ts:31-40`）；
  - `tool-subagent` 的 `maxDepth` 默认读取 Host 设置（默认 1），支持 `'provider-managed'` 交给进程外后端自己管；超限时启动直接 `DEPTH_EXCEEDED`；
  - 达到上限时还会向系统提示注入 runtime context：“Delegation depth ... Do not call `subagent` at this depth; carry out the work directly.”（`tool-subagent/src/index.ts:382-392`）。
- **能力协商**：每个 provider 声明 `capabilities`；请求里用了 provider 不支持的能力（例如对外部 `claude-code` 指定 `agentOptions` 或 `maxDepth`）会在启动前就被拒绝，而不是悄悄忽略。
- **并发与命名**：
  - 根 Agent 固定叫 `lead`；每个子 Agent 名字在同一父级下唯一（默认 `agent-1`、`agent-2`...；名字需匹配 `^[a-z][a-z0-9-]{0,31}$`，即 1–32 位小写字母/数字/连字符且以字母开头，`lead` 保留），完整名字是根到当前的路径（如 `reviewer/checker`）（`names.ts:1-66`）。
  - `maxActiveSubagents` 控制整个子 Agent 树的并发容量（`capacityOf` 返回 running/limit；默认值由宿主配置提供）。
- **权限与沙箱**：
  - 子 Agent 启动时捕获父级的权限/沙箱/审批策略（`captureDelegatedPolicyOverrides`），启动后不能自行扩大权限（`SUBAGENT_DELEGATION_CONTEXT` 明确写了这一点）；
  - 拥有独立 preset 的子 Agent 可以在自己的 scope 里覆盖 persona、工具限制（`tools.restrict`）等；
  - 外部进程会把父环境变量里的敏感凭据清洗掉，只有显式配置的 `env` 才会传给子进程；超时/终止由外部进程管理器负责。
- **工作目录**：
  - 默认继承父 Agent 当前目录；`cwd` 可显式指定，相对路径按父目录解析；
  - 在父的 execution host 上启动的本地子 Agent 只能停留在父目录，否则报 `EXEC_HOST_CWD_UNSUPPORTED`。

### 6.6 S5：结果回传、生命周期与辅助角色

- **完成通知（settlement）**：`SubagentManager.notifySettlement()`（`manager.ts:1334-1356`）在子 Agent 清理完成后，给父 Agent 发送一条由 `createSettlementMessage` 生成的 user 消息（`continuation-messages.ts:132-180`）：

  ```text
  Background subagent <name> finished and will do no further work unless you send it more.
  Its closing message:
  <子 Agent 最终文本>
  Structured result: <结构化结果，如果有>
  ```

  同时会根据结束原因生成不同摘要（`was stopped before it finished` / `ran out of room` / `failed` / `declined` 等）。如果父 Agent 空闲，这条消息会唤醒它开始新一轮；如果正在运行，则以 steer 方式插入。

- **多 Agent 协作工具**（`deepseek-harness/packages/subagent/tool-subagent-control/src/`）：
  - `send_message`（`index.ts:45`）：给子 Agent 发消息，运行中的在下一步收到，空闲的会开启新一轮；本地可续聊子 Agent 结束后也能继续对话；
  - `list_agents`（`list-agents.ts:47`）：列出整棵子 Agent 树（根 + 可续聊后代）及状态（running/inactive）和容量；
  - `wait_agent`（`wait-agent.ts:91`）：等待下一个输入事件（agent 消息、完成通知、用户插话），避免忙等；
  - `interrupt_agent`（`index.ts:122`）：请求子 Agent 停止当前工作，权限校验基于真实祖先关系；
  - 同时向 system prompt 注入树身份说明（`index.ts:88-110`）：根 Agent 是 `lead`；子 Agent 看到“You are a subagent delegated by agent X...”，并被告知用 `send_message` 向委派者回报自包含结果。

- **持久化与冷恢复**：可续聊子 Agent 是持久 Session，需要 session persistence + session query；冷恢复时从子 Agent 自己的 session log 读取描述符（descriptor）和模型选择，不能用不可续聊的目标继续对话（`manager.ts:1433-1460`）。外部 provider 不支持续聊（`continuable` 未开启），完成后不能发消息。
- **生命周期事件**：`subagent/start`、`subagent/end` 提供给插件/宿主观察 `runId / provider / parentSessionId / id / local / stopReason / lastAssistantMessage` 等信息（`lifecycle.ts`、`types.ts:120-138`）。

### 6.7 deepseek-harness 小结

| 维度 | 实现 |
|---|---|
| S1 定义 | Provider 体系：spawn/fork 进程内 + claude-code/codex/acp/dsh-sdk 进程外；能力、上下文继承、可续聊由 provider 声明；角色人设通过 agentPreset 提供 |
| S2 启动 | `subagent` 工具立即返回 name，后台并发执行；workflow 等程序调用方可走 `delivery:'caller'` 直接等结果 |
| S3 上下文 | spawn 全新上下文；fork 继承父已完成轮次快照；子 Agent 有独立 session/prompt/预设；结果引导 + 可选 structured_output；默认只交付最终 assistant 文本 |
| S4 边界 | 持久化深度（默认 maxDepth 1）+ runtime context 提醒；provider 能力协商；权限/沙箱策略启动时锁定；唯一名字/路径；并发上限；外部进程环境清洗 |
| S5 回传 | settlement 完成通知消息；`send_message/list_agents/wait_agent/interrupt_agent`；可续聊子 Agent 支持冷恢复；生命周期事件 |

---

## 7. 横向对比总表

| 维度 | opencode (sst) | Claude Code | pi | qwencli | deepseek-harness |
|---|---|---|---|---|---|
| **S1 定义方式** | Agent 记录（mode primary/subagent、hidden、system、model、permissions）；内置 build/general/explore + Markdown 自定义 | Agent 定义（agentType、whenToUse、tools、systemPrompt、model、color）；内置 3 个 + `.claude/agents/*.md` + 插件，多来源按优先级合并 | 没有内置 Agent 定义列表；`packages/agent` 提供通用单 Agent 运行时，`coding-agent` 只含文件/shell 工具 | `SubagentConfig` 字段最全（工具、审批模式、MCP、hooks、executor、worktree）；内置多个 + `.qwen/agents` / `.claude/agents` | `SubagentProvider` 注册表（spawn/fork/claude-code/codex/acp/dsh-sdk），能力/上下文继承/续聊由 provider 声明；角色靠 `agentPreset` |
| **S2 启动方式** | `subagent` 工具总是后台，立即返回 `sessionID`；Code Mode `agent()` 同步等待 / `agent.start()` 可复用 worker | `Task` 工具（参数 description/prompt/subagent_type）同步执行；多个 Task 调用并行；每次无状态 | 无内置子 Agent 启动工具；宿主/SDK 建多个 `Agent` 实例或扩展 `registerTool` 实现 | `Agent` 工具：普通子 Agent（默认后台）、fork（`subagent_type:"fork"`）、团队 teammate（`name`）、外部 CLI；支持前台/后台、worktree 隔离 | `subagent` 工具指定 provider；spawn 全新 / fork 继承历史 / 外部进程；立即返回名字，后台运行；支持 caller 直接等待结果 |
| **S3 上下文与提示词** | 独立子会话，无父历史；子 Agent 用自身 `system`（Explore 专用）；只回最终文本 | 全新 prompt 上下文；默认 `Pq0` + 环境块 + Notes；只返回最终文本 + 用量统计 | 每个 `Agent` 自己持有 messages/systemPrompt/tools；默认全新，共享需宿主复制 | 普通子 Agent 全新上下文；fork 继承父历史（全部或最近 N 轮）且改工具声明保持缓存一致；`deriveConfig` 派生独立配置；MCP/hooks 可覆盖 | spawn 全新；fork 继承父已完成的 `turn/end` 之前历史快照；独立 system/preset；`SUBAGENT_DELEGATION_CONTEXT` 授权说明；可选 `structured_output` schema |
| **S4 工具权限边界** | Agent 级权限规则 allow/ask/deny；subagent 调用二次鉴权；默认嵌套深度 2；模型可选 | 工具按 Agent 的 tools 解析；所有子 Agent 强制移除 `Task` 与 `ExitPlanMode`（不可套娃）；模型可用环境变量/定义/继承 | 每个 `Agent` 工具列表独立；`beforeToolCall/afterToolCall` 供宿主审批；无内置深度/并发/权限策略 | `tools` 白名单 + `disallowedTools` 黑名单；`approvalMode`（bubble 冒泡）；fork 禁嵌套/禁改模型；worktree/容器/外部执行器限制；后台并发默认 10 | 深度持久化（默认 maxDepth 1）+ 达限提示；provider 能力不匹配直接拒绝；权限/沙箱启动时锁定；唯一命名树；并发容量 `maxActiveSubagents`；外部进程清理环境变量 |
| **S5 结果回传与生命周期** | 后台 `<background-result>` 合成消息；传回 `sessionID` 可续聊；Job 取消/恢复；隐藏 title/summary/compaction Agent | 同步返回 Task 结果（内容+工具数+时长+token+usage）；progress 实时展示但不入父上下文；`SubagentStop` hook；无续聊/后台 | 事件流/返回消息由宿主处理；单 Agent 的 `steer/followUp/abort/waitForIdle`；无子 Agent 通知/续聊 | 前台内联返回；后台 `<task-notification>` 通知，可跨 turn；名册/消息/停止工具与团队协作；worktree 清理；辅助 Agent | settlement 完成通知 user 消息；`send_message/list_agents/wait_agent/interrupt_agent`；可续聊 + 冷恢复；生命周期事件 |

---

## 8. 共同点与主要差异

### 8.1 五家都在遵循的设计原则

1. **子 Agent 默认拿“干净上下文”**
   - opencode、Claude Code、qwencli 普通子 Agent、deepseek-harness spawn 都是全新上下文；
   - 只有明确需要承接父对话时才提供 fork（qwencli 的 `subagent_type:"fork"`、deepseek-harness 的 fork provider）；pi 留给宿主自己复制。
   - 这样做的目的：避免把父对话大量无关内容拖进子 Agent，省上下文，也让子 Agent 更专注。

2. **每个子 Agent 有独立提示词、独立工具集**
   - opencode `explore`：只读提示词 + 权限全 deny 后放开只读工具；
   - Claude Code 内置 Agent 各自有 systemPrompt 和 tools；
   - qwencli `Explore` 明确 `READ-ONLY MODE`，工具白名单不含 `ask_user_question`；
   - deepseek-harness 通过 preset + toolFilter + scope 控制。
   - 共同思路：**用提示词说明“你只做什么”，再用工具/权限保证“你真做不了别的”**。

3. **只回传结果，不回传过程**
   - 四家有子 Agent 的项目都把“最终回答 +（可选）结构化结果”交回父 Agent，中间工具输出和完整轨迹不进入父上下文；
   - 提示词里会要求子 Agent 把必要证据、改动文件、验证结果写进最终回答，因为父 Agent 看不到过程。

4. **提示词层面都有委派纪律**
   - 不要重复子 Agent 正在做的工作；
   - 独立任务才并行，代码修改要给不同子 Agent 不重叠的写范围；
   - 不要睡觉/轮询/偷看/预测子 Agent 结果；
   - 父 Agent 要核实子 Agent 结论后再转述用户。

5. **防止无限套娃**
   - opencode：默认 `subagent_depth = 2`；
   - Claude Code：直接从所有子 Agent 工具集中移除 `Task` 和 `ExitPlanMode`；
   - qwencli：fork 不能嵌套、嵌套子 Agent 不能后台、fork 内部用 AsyncLocalStorage 防递归；
   - deepseek-harness：持久化深度 + `maxDepth`（默认 1）+ 达限 runtime context 提醒；
   - pi：无内置子 Agent，自然没有该问题。

### 8.2 主要差异

| 关注点 | 差异 |
|---|---|
| **功能完整度** | qwencli 和 deepseek-harness 最完整（后台、续聊、fork、外部 CLI、权限模式、并发控制）；opencode 中等（后台 + 续聊 + 深度 + Code Mode）；Claude Code 简洁（同步一次性）；pi 只提供底层 Agent 运行时 |
| **后台运行** | opencode 全部后台；qwencli 默认后台、可前台；deepseek-harness 全部后台（caller 模式可直接等）；Claude Code 1.0.128 同步前台；pi 无 |
| **继承父上下文** | qwencli 通过 `subagent_type:"fork"` 显式选择；deepseek-harness 用独立 fork provider；opencode 不支持继承；Claude Code 不支持；pi 交给宿主 |
| **续聊/恢复** | opencode 用 `sessionID` 续聊；qwencli 后台 Agent 可 `send_message`；deepseek-harness 可续聊 + 冷恢复；Claude Code 明确无状态；pi 无 |
| **外部 Agent 接入** | qwencli 内置 `claude-code` / `codex` 执行器；deepseek-harness 提供 claude-code / codex / acp / dsh-sdk 四类 provider；opencode 仅 Code Mode 的 `agent()`/`agent.start()`；Claude Code 靠插件 Agent；pi 无 |
| **隔离方式** | qwencli 有 `isolation: 'worktree'`、`working_dir`、容器后端；deepseek-harness 有独立 session + 外部进程 + 权限策略；opencode 独立 session；Claude Code 进程内共享工作目录 |
| **提示词集成深度** | opencode 用 Instructions 把可用子 Agent 列表动态注入工具描述；Claude Code 把 Agent 列表拼进 Task 工具描述；qwencli 工具描述非常长，详细说明后台/续聊/偷看禁忌；deepseek-harness 把子 Agent 协作身份和 `send_message` 指引放进 runtime context |

---

## 9. 对我们的启发（暂不实现）

如果以后要在 `agent/agent.py` 里加一个简单的 subagent 能力，从五家的共同点里可以提炼出最小可用设计：

1. **入口工具**：`subagent(description, prompt, agent_type="general"|"explore")`，返回最终结果即可；第一版不做后台和续聊；
2. **上下文**：子 Agent 使用独立的 `create_agent` 实例，全新上下文，不继承父对话；
3. **提示词与工具**：每个子 Agent 类型有自己的系统提示词和工具列表，`explore` 类只读、不能调 `subagent`（避免递归）；
4. **提示词纪律**：主 Agent 提示词里写清楚“独立任务才能并行、不要把子 Agent 的结果当作已验证事实、子 Agent 只返回最终结论和证据”；
5. **边界**：至少加一个最大嵌套深度（例如 1）和“子 Agent 不能再开子 Agent”的检查，等真正需要再多层时再放开。
