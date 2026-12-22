# 五款 CLI Agent 的工具与技能设计对比

> **分析对象**：opencode（sst 当前版）、Claude Code（npm 1.0.128 打包产物）、pi、qwencli（Qwen Code）、deepseek-harness。
>
> **代码位置**：路径均相对于 `/home/xxf/`。Claude Code 来自压缩后的 `claudecode/cli.js`，行号为该文件物理行号。
>
> **范围**：本文讨论工具从“定义 → 暴露给模型 → 执行调度 → 结果/错误处理 → 权限与安全”的完整链路，以及“技能”能力（SKILL.md、斜杠命令、MCP、Codemode、扩展插件等）。系统提示词、子 Agent、模型调用与上下文管理分别在其他文档中分析。

---

## 0. 关键设计数据速查表

| 关键数据 | opencode (sst) | Claude Code | pi | qwencli | deepseek-harness |
|---|---|---|---|---|---|
| 内置工具数量 / 组织 | 29 个 tool plugin `.ts` 文件（`read/write/edit/patch/glob/grep/shell/skill/subagent/websearch/...`） | 16 个内置工具（`Task/Bash/Glob/Grep/ExitPlanMode/Read/Edit/MultiEdit/Write/NotebookEdit/WebFetch/TodoWrite/WebSearch/BashOutput/KillShell/SlashCommand`）+ MCP 资源工具/MCP 动态工具 | 8 类内置工具（`bash/powershell/read/write/edit/grep/find/ls`） | 工具源目录 126 个 `.ts` 文件（`read-file/write/edit/glob/grep/shell/skill/agent/...` + MCP 工具） | 按包提供（`tool-fs` 5 个、`tool-bash/tool-pwsh`、`tool-web` 2 个、`tool-lsp`、`tool-skill`、MCP、subagent 等） |
| 工具输出截断 / 落盘 | 2,000 行 / 50 KiB；完整输出写 `tool-output/` 文件保留 7 天 | Bash 输出默认 30,000 / 上限 150,000；MCP 大响应警告 | 2,000 行 / 50KB；grep 单行 500 字符；bash 完整输出写临时文件并返回路径 | 预览 2,000 字符；全局默认 30,000 字符；单文件落盘上限 50MB、会话 500MB | fs `read` 2,000 行；bash 截断 + `spillPath`；压缩阶段工具结果裁剪 8,192 / 4,096 / 1,024 字符 |
| 并行 / 调度上限 | 模型侧并行 tool calls；CodeMode 可 `Promise.allSettled`；Shell 超时转后台 | 以 `isConcurrencySafe` 等标记判断；Bash 支持后台 + `BashOutput` / `KillShell` | 工具 `executionMode` 决定顺序/并行；同文件写队列串行；codemode 256MB / 2 worker / 4 并发模型调用 / 等待 60s | 安全工具并行，默认并发上限 10（`QWEN_CODE_MAX_TOOL_CONCURRENCY`）；skill 串行、agent 并发、shell 按只读判断 | 并行组默认上限 10（`DEFAULT_MAX_PARALLEL_TOOL_CALLS`），exclusive 屏障；PTC 程序内 `maxParallelSubCalls` / `maxSubCallsPerMinute` |
| 权限模式 / 沙箱 | allow / ask / deny 规则（agent/session/managed/saved/hook/unattended）；无内置 OS 沙箱 | 4 种权限模式（default / acceptEdits / plan / bypassPermissions）+ allow/ask/deny 规则 + Bash 沙箱配置（network/filesystem） | 无内置逐调用审批模式/沙箱；项目信任门控 + 扩展 `tool_call`/`tool_result` 钩子拦截 | 5 种审批模式（plan/default/auto-edit/auto/yolo，auto 带 LLM 分类器）；bwrap/landlock/sandbox-exec/docker/podman 沙箱 | 3 种沙箱模式（默认 read-only / workspace-write / danger-full-access）；pre-execute/guards/审批 + 单次升级审批 |
| 技能来源 / 限制 | 目录 / URL / 内置；`SKILL.md`；`<available_skills>` 增量；单技能最多附 10 个文件 | 1.0.128 无 SKILL.md；自定义斜杠命令 + 插件 + MCP + hooks | 用户/项目/自定义路径；`name ≤64`、`description ≤1024`；`disable-model-invocation`；`<available_skills>` 用 read 按需读 | project/user/extension/bundled；frontmatter 支持 `allowedTools/hooks/model/disable-model-invocation/paths`；`<available_skills>` system-reminder 增量 | provider 注册表；rank 100（project-dsh）/200（project-agents）/300（custom）/400（user-dsh）/500（user-agents）/600（bundled）；技能目录描述默认最多 500 字符 |
| MCP / 扩展 | MCP 工具/资源/instructions 自动注册；CodeMode `execute` + durable + `agent()/llm()`；插件命令 | MCP tools/resources/instructions + hooks 事件（Pre/PostToolUse 等）+ 插件（命令/Agent/MCP） | MCP `mcp.json` + 4 种 exposure（codemode/deferred/direct/hidden）；扩展 API + 大量事件；Codemode QuickJS；提示模板 | MCP 连接池/OAuth/项目审批+配置哈希；扩展管理器支持 Git/npm/归档/多格式转换 + Hooks 全生命周期 | MCP manager/client 两阶段工具 swap + 名称规范化哈希；PTC `run_code` 根注册表；Cordis 插件扩展一切 |

---

## 1. 统一对比标准

把“工具与技能”想成一条流水线：**先定义工具 → 决定给模型看哪些工具 → 模型调用后怎么执行和调度 → 结果怎么还给模型 → 哪些操作需要用户批准或沙箱限制 → 技能/MCP/脚本/插件怎么接进来**。

对应 5 个统一问题（T1–T5）：

| 维度 | 通俗理解 | 具体看什么 |
|---|---|---|
| **T1 工具定义与暴露** | 工具长什么样？怎么注册？模型能看到哪些？ | 工具对象的字段（名称、描述、参数/输出 schema、执行函数）、内置/自定义/插件工具、命名空间、隐藏或延迟暴露、按 Agent/权限过滤 |
| **T2 执行与调度** | 工具调用进来后怎么跑？能不能并行？ | 参数校验、执行流程、并行/顺序调度规则、线程/进程隔离、超时与取消、后台执行、嵌套/脚本工具调用 |
| **T3 结果与错误处理** | 结果怎么返回给模型？太长怎么办？报错怎么说？ | 结果格式、输出截断与落盘、错误信息、Schema 校验、模型可见与展示内容分离 |
| **T4 权限、审批与沙箱** | 哪些工具能直接跑？哪些要问用户？有没有安全边界？ | allow/ask/deny 规则、审批模式、确认 UI 流程、项目信任、文件系统/命令沙箱、外部目录限制 |
| **T5 技能与扩展** | 除了单个工具，还有哪些可复用能力？怎么接入？ | SKILL.md 技能发现/加载/触发、斜杠命令/提示模板、MCP、Codemode/脚本、扩展插件、Hooks |

---

## 2. opencode（sst 当前版）

### 2.1 一句话概括

opencode 把工具做成了**可插拔的 `Tool.Service` 注册表**：每个内置工具都是一个独立插件，通过 `ctx.tool.transform` 注册；权限用统一的 `{action, resource, effect}` 规则系统，并在工具体内主动 `permission.assert`；技能用 SKILL.md + 增量 Instructions，MCP 工具自动注册进同一注册表，Code Mode 还把多个工具收进一个 JavaScript 沙盒脚本里调用。

### 2.2 T1 工具定义与暴露

**工具的注册方式**：每个内置工具都是一个 plugin，在 `ctx.tool.transform((editor) => editor.add({...}))` 里声明。例如 `read` 工具（`opencode-sst/packages/core/src/tool/plugin/read.ts:51-61`）：

```ts
yield* ctx.tool
  .transform((editor) =>
    editor.add({
      name,
      options: flags.current().full_codemode.enabled
        ? { codemode: { pinned: true, description: description(true), idempotent: true } }
        : { codemode: false },
      description: description(false),
      input: Input,
      output: ReadToolFileSystem.Output,
      execute: (input, context) => {
        return Effect.gen(function* () {
          ...
        })
      },
    }),
  )
```

一个工具声明包括：

- `name`：工具名（最终可按 namespace 拼成带前缀的名字）；
- `description`：给模型看的说明；
- `input` / `output`：Effect Schema（也支持 JSON Schema，见 `tool/runtime.ts` 的 `codecFor`）；
- `options.codemode`：是否/如何进入 Code Mode（`false`、`true` 或带自定义描述的配置对象）；
- `execute(input, context)`：具体实现，内部通常会调用 `permission.assert(...)`。

**注册表和快照过滤**：`opencode-sst/packages/core/src/tool.ts:620-646`

```ts
const policy = input ?? PermissionPolicy.empty
const codeModeEnabled = codeModeAvailable(policy)
const mode = options?.mode ?? CodeModeTool.plain
...
const hidden = options?.tools?.hidden
const keepDirect = options?.tools?.direct
const direct = new Map<string, Tool.Info>()
const codemodeEntries: Array<[string, Tool.Info]> = []
for (const [name, tool] of data.tools) {
  if (hidden?.has(name)) continue
  if (PermissionPolicy.isActionDenied(policy, tool.options?.permission ?? name)) continue
  if (codeModeEnabled && defaultCodeMode(tool) && !keepDirect?.has(name)) {
    codemodeEntries.push([name, tool])
    continue
  }
  direct.set(name, tool)
}
```

这段是“模型最终看到哪些工具”的核心逻辑：

1. `hidden` 里的工具直接隐藏；
2. 当前权限策略对该工具是 **deny** 的，整个工具从请求中移除；
3. 开启 Code Mode 且工具支持 Code Mode（且没被 `direct` 强制保留）的，不直接声明给模型，而是收进 `execute` 脚本的工具目录里；
4. 其余进入 `direct` 列表，按名称排序后作为普通工具 schema 发给模型。

**内置工具**：`packages/core/src/tool/plugin/` 下有 `read / write / edit / patch / glob / grep / shell / todo / skill / subagent / websearch / question / cancel / cd / cross-session / session-search / session-interrupt / mcp-resource / image-generate / video-generate / codemode-worker / codemode-agents / opencode` 等 29 个 `.ts` 插件文件；`opencode` 工具用于操作自身 API，`mcp-resource` 提供 MCP 资源列表/读取工具。

### 2.3 T2 执行与调度

**统一执行管线**：`tool.ts:258-332` 中，执行一个工具调用的步骤是：

1. `beforeExecute` 触发插件 hook `tool.execute.before`（可修改工具名/参数）；
2. 解码输入（`decode`），按 schema 校验；
3. 调用 `tool.execute`；
4. `settle` 校验输出 schema 并规范化内容；
5. 触发 `tool.execute.after` hook，可替换结果；
6. 做图片内容规范化（调用 `normalizeImages`）；
7. 返回标准化结果。

核心调用链（`tool/runtime.ts:73-90`）：

```ts
export const execute = (tool: Tool.Info<any, any>, input: unknown, context: Tool.Context) =>
  Effect.gen(function* () {
    const decoded = yield* decode(tool, input, context.codemode === true)
    // 工具实现声明 Tool.Error，但插件运行时可能抛出任意异常，在这里统一收口
    const result = yield* tool.execute(decoded, context).pipe(Effect.mapError(settleError))
    return yield* settle(tool, result, context.codemode === true)
  })
```

**并行/后台能力**：

- **模型侧并行**：基础系统提示要求“互不依赖的工具调用可以并行”，Anthropic 原生工具调用本身支持一条 assistant 消息里多个 tool_use；
- **Code Mode 并行**：在 `execute` 脚本里，模型可以用 `Promise.allSettled` 并发调用多个工具，`codemode/agents.ts` 的指南也明确推荐这种批量方式；
- **Shell 工具后台运行**：`shell.ts` 的 `Input` 有 `timeout` 和 `background` 参数；前台默认等待 2 分钟、上限 10 分钟，超时后命令会**转入后台**而不是直接杀掉，并返回 `shellID`，之后通过通知告知完成（`shell.ts:20-23, 76-105`）；
- **Code Mode 执行模型**：`execute` 工具本身是“源码级”的——`codemode/tool.ts` 负责解析并执行 JS 程序，工具目录通过 `CodeModeCatalog` 提供给脚本；支持 durable 的执行阶段（`start` / `wait` / `cancel`）、REPL 会话、快照保存与恢复，以及 `ServerHandoff`（计划性交接时阻止新脚本并保存运行中的脚本）；
- **嵌套调用权限**：在 Code Mode 中工具 A 调用工具 B 时，会调用 `permission.nested(call, parent)`，让嵌套调用的权限弹窗挂在父调用那一行上（`tool.ts:387-406`）。

**取消与中断**：每个工具调用的 `context` 带 `cancel` 信号；shell 被中断时最多等 500ms 让进程退出，然后返回已有输出；durable 工具在取消时走自己的 `cancel` 阶段。

### 2.4 T3 结果与错误处理

**输出截断与落盘**：`opencode-sst/packages/core/src/tool-output.ts`

```ts
export const MAX_LINES = 2_000
export const MAX_BYTES = 50 * 1024 // 50 KiB
export const RETENTION = Duration.days(7)
export const DIRECTORY = "tool-output"
```

- 文本超过 2000 行或 50 KiB 时触发截断：把完整输出写到 `tool-output/tool_<id>` 文件（保留 7 天，定期清理），返回内容保留头尾各一部分并附上 `full output saved to <path>`；
- 截断标记写入 `metadata.truncated = true` 和 `metadata.outputPath`；
- 图片内容会被 `normalizeImages` 校验 MIME、base64 解码等，不合格内容替换为提示文本。

**错误处理**：

- 输入/输出校验失败、工具内部错误都统一转成 `Tool.Error`；权限的 `BlockedError` / `CorrectedError` 会保留原始拒绝原因或用户纠正反馈（`tool/runtime.ts:92-120`）；
- 错误消息会尽量带上“期望的输入格式”或字段级校验问题，便于模型修正参数；
- MCP 工具错误（`MCP.ToolCallError`、服务不可用）在注册的 MCP wrapper 中统一转换成 `ToolFailure`（`tool/mcp.ts:117-139`）。

### 2.5 T4 权限、审批与沙箱

opencode 有一套完整的**规则化权限系统**，核心概念在 `opencode-sst/packages/core/src/permission.ts`：

- 规则格式：`{ action, resource, effect: "allow" | "ask" | "deny" }`，`action` 是工具名或权限动作（如 `read`、`edit`、`shell`、`external_directory`、`skill`、`subagent`、`websearch`），`resource` 支持通配符，文件路径类动作按平台处理大小写（`permission/policy.ts:10-51`）；
- 生效范围：Agent 配置的 `permissions` + 会话级 `session.permissions` 组成基础策略；`PermissionPolicy` 支持 `override`（后匹配覆盖前者）、`fallback`（用于已保存的“始终允许”审批，只在 base 结果为 `ask` 时生效，不会覆盖显式 deny/allow）；
- 评估流程（`permission.ts:254-314`）：

```ts
const base = yield* configured(input.sessionID, input.agent)
if (PermissionPolicy.evaluateAll(base, input.action, input.resources, options) === "deny")
  return { effect: "deny" as const, policy: base }
const policy = ManagedPolicy.toolPolicy(statements, input, options)
if (policy?.effect === "deny") return { effect: "deny" as const, message: policy.message, policy: base }
const effective = saveDenied ? base : PermissionPolicy.fallback(base, yield* savedPolicy())
const effect = PermissionPolicy.evaluateAll(effective, input.action, input.resources, options)
const event = yield* hooks.trigger("permission", "evaluate", { ... effect })
```

1. 基础策略一旦 deny，直接拒绝（deny 优先于一切）；
2. 托管策略（ManagedPolicy）可给出 deny 或 ask，且可禁止“始终允许”保存；
3. 已保存的“allow always”规则作为 fallback；
4. 插件 hook 可以在 `permission/evaluate` 中修改结果（如 allow 降级为 ask）；
5. 无人在场的场景（`Unattended` 规则集）下，需要 ask 的请求会被直接拒绝，除非显式允许。

**ask 流程**：`assert(input)` 遇到 `ask` 会创建一个 pending 请求，发布 `Permission.Event.Asked` 事件给 UI，随后等待用户回复（allow / allow always / deny / 带反馈的纠正）；用户拒绝会以 `DeclinedError` 中断调用，用户纠正会作为 `CorrectedError` 反馈给模型（`permission.ts:345-430`）。

**工具体内调用**：权限检查不是集中式“执行前统一检查”，而是**每个工具在真正产生副作用前自己调用 `permission.assert`**：

- `read`：读文件前检查 `read` 权限；如果是 skill 虚拟文件，还要检查 `skill` 权限（`read.ts:68-90`）；
- `edit` / `write`：检查 `edit` 权限，外部路径走 `external_directory`（`edit.ts` 头部注释）；
- `shell`：按命令内容评估 shell 权限（`shell.ts` 引入 `ShellPermissions`）；
- `subagent`：检查 `subagent` 权限且资源为子 Agent ID；
- `skill`：检查 `skill` 权限及技能定义的 approval 规则；
- MCP 工具：以 `mcp_<server>_<tool>` 形式作为 action 请求权限；
- Code Mode 中嵌套调用自动关联父调用。

另外 Agent 可以预设权限，比如 `explore` 子 Agent 先 `{action:"*", resource:"*", effect:"deny"}`，再单独放开只读工具（见 `plugin/agent.ts:84-107`）。

### 2.6 T5 技能与扩展

**技能（Skills）**：`opencode-sst/packages/core/src/skill.ts`

- **来源**：`DirectorySource`（本地目录）、`UrlSource`（远程 index.json 拉取，`skill/discovery.ts` 校验安全路径并下载到缓存）、`EmbeddedSource`（内置）；技能通过 `SKILL.md` 描述，技能文件也可通过 `skill://<id>/<file>` 虚拟路径读取；
- **可见性过滤**：`Skill.available(skills, policy)` 过滤掉当前权限策略 deny 的技能；
- **提示注入**：`skill/instructions.ts` 生成 `<available_skills>` 列表，作为 Instructions 增量块支持整体替换/新增/修改/移除的差异更新（`<skill><id>..<name>..<description>..`）；
- **加载工具**：`tool/plugin/skill.ts` 的 `skill` 工具接收 skill ID，先 `permission.assert({ action: "skill", ... })`，再返回 `Skill.prepare` 结果——`<skill_content name="...">` 正文 + 相对路径基目录 + 最多 10 个附带文件列表（`skill.ts:126-170`）；读取 `skill://...` 文件时走 `read` 工具（虚拟文件系统）；
- **用户调用**：用户也可以直接触发 skill，提示词中会写明 `<skill_content>` 形状与 skill 工具返回一致。

**MCP**：

- `mcp/index.ts` 管理 MCP 服务器状态、生命周期、连接池、OAuth 凭据、工具/资源/提示列表、服务器 instructions；支持 stdio 与 Streamable HTTP 等传输；
- `tool/mcp.ts` 把 MCP 暴露的每个工具**自动注册**进 `Tool.Service`，名字带命名空间（`namespace(server)`），首调用时 `permission.assert({ action: name(server, tool), resources: ["*"], save: ["*"], metadata: { input } })`；工具返回的 `content` 转成 opencode 的 Tool.Content（文本/图片/文件），`structured` 作为结构化输出，`isError` 转成 `ToolFailure`；
- 资源类工具 `list_mcp_resources` / `read_mcp_resource` 在 `tool/plugin/mcp-resource.ts` 中注册，各自检查 `opencode_list_mcp_resources` / `opencode_read_mcp_resource` 权限；`mcp/instructions.ts` 把服务器 instructions 注入上下文。

**Code Mode**：`codemode/` 是 opencode 比较独特的能力：

- 普通工具带 `options.codemode` 标记时，会被收进 `execute` 工具的目录（`CodeModeCatalog`），模型写一段 JS 程序在沙盒里运行，内部通过 `tools.<name>(args)` 调用多个工具；
- `codemode/tool.ts` 负责脚本执行、权限复用（嵌套调用）、durable 阶段（`start/wait/cancel`）、快照持久化与恢复、REPL 状态；
- 还提供 `agent() / agent.start() / llm()` 这类“把子 Agent 和纯模型调用也变成脚本能力”的全局函数（`codemode/agents.ts:245-275`，详见 Agent/Subagent 文档）。

**插件与命令**：`plugin/` 提供 `ctx.tool.transform` 注册/更新/删除工具、`templates`、斜杠命令（`plugin/command.ts`），一切能力均可通过插件接入。

### 2.7 opencode 小结

| 维度 | 实现 |
|---|---|
| T1 定义与暴露 | `Tool.Service` + `ctx.tool.transform(editor.add)`；schema/description/execute/options.codemode；snapshot 按 hidden、权限 deny、Code Mode 分流过滤；支持 namespace、内置 29 个工具插件文件 |
| T2 执行与调度 | before/after hook → 输入解码 → execute → 输出 settle → 图片规范化；模型可并行 tool calls；shell 超时转后台；Code Mode 沙盒脚本、durable 阶段、嵌套权限 |
| T3 结果与错误 | `ToolOutput` 超 2000 行/50KiB 截断并落盘保留 7 天；输入/输出校验与 `Tool.Error` 统一；图片校验；MCP 错误转换 |
| T4 权限与沙箱 | `{action, resource, effect}` 规则 + wildcard/路径大小写；agent/session/managed/saved/hook/unattended 多层策略；工具内 `permission.assert`；ask/allow always/deny/纠正反馈；外部目录、MCP、skill、subagent 各有权限 |
| T5 技能与扩展 | Directory/URL/Embedded 技能来源 + SKILL.md + `<available_skills>` 增量 Instructions + `skill` 工具加载 `<skill_content>`；MCP 工具/资源/instructions 自动接入；Code Mode `execute`/脚本/durable；插件命令体系 |

---

## 3. Claude Code（npm 1.0.128 打包产物）

### 3.1 一句话概括

Claude Code 的工具对象自带完整的“元数据 + 行为”：不仅有 schema/执行，还有 `isReadOnly / isConcurrencySafe / isDestructive / isOpenWorld / checkPermissions / validateInput` 以及渲染方法。工具暴露前会按权限规则和启用状态过滤；权限采用“模式 + 规则 + 路径敏感检查 + hooks 干预”的组合；1.0.128 没有 Agent Skills 的 SKILL.md 机制，对应“技能”的是自定义斜杠命令、插件、MCP、Hooks 与输出风格。

### 3.2 T1 工具定义与暴露

每个工具是一个对象，从 `Edit` / `TodoWrite` / MCP 工具定义可以看清字段（`claudecode/cli.js:1140, 1345, 1097`）：

```js
var DY={
  name: eI,                      // 工具名，例如 "Edit"
  async description(){ return "A tool for editing files" },
  async prompt(){ return SeA },
  userFacingName: mk2,
  isEnabled(){ return !0 },
  inputSchema: Mk2,              // Zod schema
  outputSchema: Ok2,
  isConcurrencySafe(){ return !1 },
  isReadOnly(){ return !1 },
  getPath(A){ return A.file_path },
  async checkPermissions(A,B){ ... },
  async validateInput(A,B){ ... },
  async*call(A, context){ ... }, // 执行
  renderToolUseMessage, renderToolUseProgressMessage, ...
}
```

主要属性作用：

- `isEnabled()`：是否注册；
- `isReadOnly()` / `isDestructive()` / `isOpenWorld()` / `isConcurrencySafe()`：给调度器和权限层判断风险与并行安全性；
- `validateInput()`：参数语义校验（比如 Edit 要求 old_string ≠ new_string、文件不能被忽略、不能覆盖非空文件等）；
- `checkPermissions()`：每次调用返回 `allow / ask / deny / passthrough`；
- `call()`：async generator，执行中可 `yield {type:"progress", ...}`，最后 `yield {type:"result", ...}`。

**工具列表组装**：`claudecode/cli.js:3337`

```js
iE=(A,B)=>{
  let Q=[cA1,vQ,fE,MS,VO,r4,DY,GE,vF,xO,FJ,...B?[ZG]:[],lu1,cu1,du1,Ff,...[],...[]],
      Z=Xb(A),
      G=Q.filter((I)=>{return !Z.some((W)=>W.ruleValue.toolName===I.name&&W.ruleValue.ruleContent===void 0)}),
      Y=G.map((I)=>I.isEnabled());
  return G.filter((I,W)=>Y[W])
}
```

变量解析出的内置工具包括：

- 文件/搜索类：`Read`、`Edit`(`eI`)、`MultiEdit`、`Write`、`Glob`、`Grep`、`NotebookEdit`、`LS` 等；
- 命令类：`Bash`、`BashOutput`、`KillShell`；
- 网络类：`WebFetch`、`WebSearch`；
- 协作/流程类：`Task`、`TodoWrite`、`ExitPlanMode`、`SlashCommand`；
- MCP 类：`ListMcpResourcesTool`、`ReadMcpResourceTool`，以及每个 MCP server 的动态工具。

`iE` 做两件事：先去掉被**整工具 deny 规则**覆盖的工具，再过滤 `isEnabled()` 为 false 的。MCP 工具动态加载（`cli.js:1127`）：

```js
let B=await A.client.request({method:"tools/list"},O31);
return B.tools.map(G=>({
  ...Uy2,
  name:`mcp__${RD(A.name)}__${RD(G.name)}`,
  isMcp:!0,
  async description(){return G.description??""},
  async prompt(){return G.description??""},
  isConcurrencySafe(){return G.annotations?.readOnlyHint??!1},
  isReadOnly(){return G.annotations?.readOnlyHint??!1},
  isDestructive(){return G.annotations?.destructiveHint??!1},
  isOpenWorld(){return G.annotations?.openWorldHint??!1},
  inputJSONSchema:G.inputSchema,
  async*call(Y,I,W,J){ ... }
})).filter(er4)
```

即 MCP 工具的只读/并发安全/破坏性/开放世界属性直接来自 MCP 协议里的 annotations；工具名统一 `mcp__<server>__<tool>` 命名空间化。

### 3.3 T2 执行与调度

**执行协议**：工具 `call` 是异步生成器，调用方可以边执行边收到 `progress`（用于 UI 展示），完成后收到 `result`；执行结果通过 `mapToolResultToToolResultBlockParam` 映射为 Anthropic `tool_result` 内容块。

**并行/顺序**：

- 工具对象通过 `isConcurrencySafe()` 声明是否可并发（如 `BashOutput`、`ListMcpResourcesTool`、`ReadMcpResourceTool` 为 true，`Edit`、`TodoWrite`、MCP 通用工具为 false）；模型也可以在一条 assistant 消息中并行发出多个工具调用；
- `Bash` 工具支持 `run_in_background`，返回 shell id 后进程继续运行；`BashOutput` 可以按 shell id 取增量输出（支持正则过滤），`KillShell` 终止后台 shell；
- `Task` 工具同步运行子 Agent，进度通过 `progress` 事件推回父 UI（详见 Agent/Subagent 文档）；
- 工具调用前后会经过 hooks：`PreToolUse` 可以返回 `permissionDecision: allow / deny / ask` 阻断或放行，`PostToolUse` 可以携带 `additionalContext`；hooks 也支持 `async` 异步执行（默认超时 15s，`cli.js:812`）。

**参数校验**：工具 `validateInput` 返回 `{result:false, behavior:"ask", message, errorCode}` 或通过；例如 Edit（`cli.js:1140`）校验 old/new 不同、目标不在忽略目录、不覆盖非空文件等，失败时模型会看到明确原因。

### 3.4 T3 结果与错误处理

- **输出限制**：Bash 工具输出受 `BASH_MAX_OUTPUT_LENGTH` 控制：默认 30000，最大 150000（`cli.js:719` 的 `qz1` 配置校验器）；超过会截断并提示；
- **MCP 大响应提示**：`Cy2`（`cli.js:1097`）在 MCP 响应估算超过阈值时显示 `Large MCP response (~X tokens), this can fill up context quickly` 警告；
- **错误路径**：工具 `call` 抛出异常会被统一包装为 `tool_result` 错误内容（`is_error`），`validateInput`/`checkPermissions` 失败返回结构化的 ask/deny 消息和错误码；
- **结果映射**：工具结果通过 `mapToolResultToToolResultBlockParam` 转成 Anthropic 工具结果块；图片等以内容块传递；
- **Hooks 修改结果**：`PostToolUse` / `PostToolUseFailure` 能向消息追加 `additionalContext`；工具渲染函数与模型可见内容分离（`renderToolResultMessage` 用于 UI 展示，`mapToolResultToToolResultBlockParam` 用于发给模型）。

### 3.5 T4 权限、审批与沙箱

**权限上下文**（`claudecode/cli.js:891`）：

```js
var Jq=()=>({
  mode:"default",
  additionalWorkingDirectories:new Map,
  alwaysAllowRules:{},
  alwaysDenyRules:{},
  alwaysAskRules:{},
  isBypassPermissionsModeAvailable:!1
})
```

**四种权限模式**（`cli.js:752`）：`default`、`acceptEdits`、`plan`、`bypassPermissions`；`bypassPermissions` 还会检查功能开关和组织策略是否允许。

**规则检查流程**（以编辑文件权限 `Gd` 为例，`cli.js:3586`）：

1. 如果工具提供 `getPath`，先取目标路径并规范化（包括解析符号链接/相对路径）；
2. 依次检查 **deny 规则**（命中即 `deny`，附带规则原因）；
3. **ask 规则**（命中即 `ask`）；
4. 特殊敏感保护：编辑 Claude Code 设置文件或 slash 命令 → `ask`；编辑敏感文件 → `ask`；
5. `acceptEdits` 模式下，如果目标在工作目录允许范围内 → `allow`；
6. **allow 规则**（命中即 `allow`）；
7. 都没命中 → `ask`，并给出可选操作建议（如“切换到 acceptEdits”或“添加目录”），由 UI 弹窗询问用户（`Gh1` 生成 suggestions）；
8. 没有 `getPath` 的工具（如通用工具）默认 `ask`。

读文件/搜索等工具也类似：只读类可能有更宽松的默认行为，但敏感路径仍然会要求确认。

**MCP 工具权限**：通用 MCP 工具 `Uy2` 的 `checkPermissions` 返回 `passthrough`（需要权限确认），MCP 资源列表/读取工具则直接 `allow`（只读安全）；`ReadMcpResourceTool` / `ListMcpResourcesTool` 标记 `isReadOnly: true`、`isConcurrencySafe: true`。

**Sandbox 配置**：`claudecode/cli.js:1357` 定义了 Bash 沙箱配置 schema（`network` 的 allow/deny、`filesystem.read/write`、`allowUnixSockets`、`allowLocalBinding`、`ignoreViolations`、`unsandboxedCommands`）；Bash 调用参数里还可以带 `dangerouslyOverrideSandbox`。沙箱包装主要在 Bash 执行层实现，文件工具本身通过权限规则限制。

**Hooks 参与权限**：`PreToolUse` 的 `hookSpecificOutput.permissionDecision` 可以直接 `allow / deny / ask` 并带原因；hook 输出 schema 在 `cli.js:812` 定义；`PostToolUse` / `PostToolUseFailure` 在工具执行后注入上下文或处理失败。

### 3.6 T5 技能与扩展

在 `claude-code@1.0.128` 中，没有后来版本那种 `SKILL.md` Agent Skills 系统（在 `cli.js` 中搜索不到 `SKILL.md` / skills 机制）。它的“技能/扩展”由以下几类组成：

1. **斜杠命令（Slash Commands）**：来自项目/用户目录的 Markdown 提示文件（`.claude/commands` 等），通过 `SlashCommand` 工具执行；`ZI1`（`cli.js:3581`）会筛选出可被模型调用的 prompt 型命令，`w3B`（`cli.js:2238` 附近）生成 `SlashCommand` 工具描述，列出可用命令（带 token 预算，最多一定长度）；还有内置斜杠命令（`/compact`、`/clear`、`/statusline`、`/agents` 等）；
2. **插件（Plugins）**：插件可以贡献命令（commands）、Agent 定义（`agentsPath`，带 `plugin:xxx:agent` 命名空间）、MCP 配置等；插件启用由设置和 `ENABLE_PLUGINS` 控制，Agent 加载器 `jRB` 会合并内置、插件、用户、项目、flag、policy 各级 Agent；
3. **MCP 集成**：MCP server 的 tools 自动注册为 `mcp__<server>__<tool>`，resources 有 `ListMcpResourcesTool` / `ReadMcpResourceTool`，连接时 MCP server 的 `instructions` 作为 `# MCP Server Instructions` 进入系统提示（见系统提示词文档）；
4. **Hooks**：支持 `PreToolUse、PostToolUse、Notification、UserPromptSubmit、SessionStart、SessionEnd、Stop、SubagentStop、PreCompact` 等事件（`cli.js:752` 的 `Eo1`），可执行 shell 命令并返回决定或附加内容；
5. **输出风格 / 子 Agent**：Output Styles 修改系统提示语气段；Agent 定义（内置 general-purpose 等 + `.claude/agents/*.md`）通过 `Task` 工具调用（详见系统提示词和 Subagent 文档）。

### 3.7 Claude Code 小结

| 维度 | 实现 |
|---|---|
| T1 定义与暴露 | 工具对象含 name/description/prompt/inputSchema/outputSchema/isEnabled/isReadOnly/isConcurrencySafe/checkPermissions/validateInput/call/render；`iE` 按整工具 deny 规则 + isEnabled 过滤；MCP 工具 `mcp__server__tool` + annotations |
| T2 执行与调度 | `call` 异步生成器进度/结果；并发由 `isConcurrencySafe` 等标记；Bash 支持后台 + BashOutput/KillShell；hooks Pre/PostToolUse 可改参数/阻断；validateInput 校验 |
| T3 结果与错误 | Bash 输出默认 30000/上限 150000；MCP 大响应警告；异常转 tool_result 错误；hooks 可追加上下文；展示与模型结果映射分离 |
| T4 权限与沙箱 | 4 种权限模式；allow/ask/deny 规则 + 路径规范化 + 敏感文件/设置保护 + acceptEdits 工作目录判断 + 建议；MCP passthrough/只读 allow；Bash 沙箱网络/文件系统配置；hooks permissionDecision |
| T5 技能与扩展 | 无 SKILL.md；自定义 slash 命令（Markdown prompt 文件）+ 插件（命令/Agent/MCP）+ MCP tools/resources/instructions + hooks 事件 + 输出风格/子 Agent |

---

## 4. pi

### 4.1 一句话概括

pi 的工具系统强调**“工具定义驱动一切”**：工具用 TypeBox schema 声明参数，并携带 `promptSnippet` / `promptGuidelines` 自动贡献到系统提示；`agent-loop` 按工具的 `executionMode` 决定顺序还是并行执行；输出统一做行数/字节截断并把完整输出落盘；技能是 SKILL.md + `<available_skills>`；扩展系统 `pi.registerTool()` 和事件钩子承担大部分可定制能力，MCP 支持 4 种暴露策略，Codemode 是独立的 QuickJS 沙盒脚本。

### 4.2 T1 工具定义与暴露

**工具对象结构**（`pi/packages/coding-agent/src/core/tools/tool-definition-wrapper.ts:17-78`）：

```ts
export function wrapToolDefinition(definition, ctxFactory) {
  return {
    name: definition.name,
    label: definition.label,
    description: definition.description,
    parameters: definition.parameters,       // TypeBox schema
    outputSchema: definition.outputSchema,
    constrainedSampling: definition.constrainedSampling,
    prepareArguments: definition.prepareArguments,
    executionMode: definition.executionMode, // 例如 "sequential"
    execute: (toolCallId, params, signal, onUpdate, ctx) => ...
  };
}
```

同时工具定义还可带：

- `promptSnippet: string`：一句话工具介绍，进入系统提示的 `<tools>` 列表；
- `promptGuidelines?: string[]`：工具使用规则，进入 `<rules>`；
- 例如 `bash.ts:46-49`：

```ts
export const bashToolSystemPromptContribution = {
  snippet: "Execute bash commands (ls, grep, find, etc.)",
  guidelines: ["You can inspect PI_* environment variables for current model and session details."],
};
```

**内置工具**（`packages/coding-agent/src/core/tools/index.ts`）：`bash`、`powershell`、`read`、`write`、`edit`、`grep`、`find`、`ls`，共 8 类（`edit` 支持多处 edit，`bash/powershell` 提供命令执行）。没有内置 `subagent/agent` 工具（详见 Subagent 文档）。

**扩展工具**：扩展可以调用 `pi.registerTool()`（`extensions/loader.ts:310`）往注册表添加自定义 `ToolDefinition`；`agent-session.ts` 维护工具注册表、`toolSnippets` / `toolPromptGuidelines`，并按当前启用的工具重建系统提示（`agent-session.ts:1874-1900`）。

**MCP 工具的 4 种暴露方式**（`mcp-servers.ts:55-61`、`mcp-config-schema.ts`）：

```ts
export const MCP_EXPOSURES = ["codemode", "deferred", "direct", "hidden"] as const;
```

- `codemode`（默认）：只在 codemode 脚本里通过命名空间调用，不直接声明给模型；
- `deferred`：默认不声明，模型通过 `tool_search` 搜索后加载，再直接调用；
- `direct`：像内置工具一样直接声明；
- `hidden`：注册但不可达；
- 还支持 `toolExposure` 按工具名/通配符覆盖单个工具的暴露方式。

MCP server 的 `description` 会出现在系统提示、参与 `tool_search` 排名，并在 codemode `describeNamespace()` 中返回。

### 4.3 T2 执行与调度

**顺序/并行执行**：`pi/packages/agent/src/agent-loop.ts:518-532`

```ts
async function executeToolCalls(currentContext, assistantMessage, config, signal, emit) {
  const toolCalls = assistantMessage.content.filter((c) => c.type === "toolCall");
  const hasSequentialToolCall = toolCalls.some(
    (tc) => currentContext.tools?.find((t) => t.name === tc.name)?.executionMode === "sequential",
  );
  if (config.toolExecution === "sequential" || hasSequentialToolCall) {
    return executeToolCallsSequential(...);
  }
  return executeToolCallsParallel(...);
}
```

- 只要批次里有一个工具标记 `executionMode: "sequential"`，或配置为全局顺序模式，整批顺序执行；否则并行执行；
- 每个工具调用会触发 `tool_call` 事件（可被扩展拦截/改参数）和 `tool_result` 事件（可改写/脱敏结果），agent 层还提供 `beforeToolCall` / `afterToolCall` 钩子。

**同名文件写操作串行化**：`packages/coding-agent/src/core/tools/file-mutation-queue.ts`

```ts
/** Serialize file mutation operations targeting the same file.
 * Operations for different files still run in parallel. */
export async function withFileMutationQueue<T>(filePath: string, fn: () => Promise<T>): Promise<T>
```

- `edit` / `write` 等修改工具在执行前会走这个队列：同一个真实路径（包括解析符号链接、Windows 大小写归一化）上的写操作按请求顺序串行；不同文件仍可并行；
- 这样模型并行发出多个编辑调用时，不会对同一文件产生竞态。

**Bash 执行**：`packages/coding-agent/src/core/tools/bash.ts:28-210`

- 用 `child_process.spawn` 启动 shell，支持 `timeout`（秒，最大上限由 `MAX_TIMEOUT_SECONDS` 限）、`AbortSignal` 取消（会杀整个进程组）；
- 输出用 `OutputAccumulator` 增量累积：只保留受限的尾部窗口作为展示快照；当输出超出限制时，打开临时文件把**完整输出**流式写入，快照中给出 `full_output_path`；
- 命令执行结果返回 `{output, truncated, full_output_path, exit_code, wall_time_seconds}`。

**Codemode 沙盒**：`packages/coding-agent/src/extensions/codemode/execute.ts:57-85`

```ts
const CODEMODE_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024;
const DEFAULT_MAX_CODEMODE_WORKERS = 2;
const CODEMODE_WORKER_WAIT_MS = 60_000;
const MAX_CONCURRENT_MODEL_CALLS = 4;
```

- 脚本运行在 QuickJS WASM 沙盒里（独立 worker），限制堆内存 256MB，默认同时最多 2 个 worker，拿不到 worker 最多等待 60s；
- 脚本里的工具调用通过注入的命名空间进行，可调用 `models.classify()` / `models.generateImages()` 等模型能力（并发上限 4）；
- 脚本结束/失败/取消时释放 worker，避免一个失控脚本拖垮主进程。

### 4.4 T3 结果与错误处理

**统一截断规则**：`packages/coding-agent/src/core/tools/truncate.ts:10-12`

```ts
export const DEFAULT_MAX_LINES = 2000;
export const DEFAULT_MAX_BYTES = 50 * 1024; // 50KB
export const GREP_MAX_LINE_LENGTH = 500; // Max chars per grep match line
```

- 行数和字节数两个独立上限，先到哪个生效；
- **read**：从头部保留，超过 `DEFAULT_MAX_LINES/MAX_BYTES` 提示用 offset/limit 继续读；
- **bash/powershell**：从尾部保留（`OutputAccumulator` + `truncateTail`），被截断时把完整输出保存到临时文件，返回文本附带 `[Showing lines x-y of z. full output saved to ...]` 和 `full_output_path` 字段；
- **grep**：限制匹配条数（默认 100）、总字节数 50KB，单行超 500 字符截断；**find/ls** 有各自的默认条数限制；
- 工具结果以 `AgentToolResult` 返回：`content`（文本/图片块数组）、`details`、`isError`；错误通过文本内容或抛出异常，由 agent-loop 转成 `toolResult` 消息，`isError` 标记给模型。

### 4.5 T4 权限、审批与沙箱

pi 核心没有 Claude/qwen 那种“每次工具调用弹确认框 + allow/ask/deny 规则”的系统，也没有内置 shell 沙箱。其安全边界主要是：

1. **项目信任（Project Trust）**：`packages/coding-agent/src/core/trust-manager.ts`、`project-trust.ts`、`settings-manager.ts`
   - 打开一个项目时会询问是否信任（Trust / this session only / Do not trust 等选项，`trust-manager.ts:77-101`）；
   - 未信任时：不加载项目级 settings/extensions/skills 等项目资源（`resource-loader.ts:548-569` 用 `resolveProjectTrust` 预检，`settings-manager.ts:368-369` 对未信任项目返回空设置，`:572` 拒绝写入项目设置）；
2. **扩展拦截**：扩展可以在 `tool_call` 事件中返回 `block` 或修改 `event.input`（“Fired before a tool executes. Can block. event.input is mutable.”`extensions/types.ts:1305-1312`），在 `tool_result` 事件中改写/脱敏结果（`:1326+`）；
3. **Agent 级钩子**：`beforeToolCall` / `afterToolCall`（`agent.ts` AgentOptions）可拦截/改结果；
4. **资源隔离**：`withFileMutationQueue` 防同文件并发写；codemode 的 256MB 内存/worker 数限制；bash 支持超时/取消杀进程组；
5. **风险标记**：工具定义有 `executionMode`、`label`、`description` 等元数据，UI 可展示，但核心不据此做权限裁决。

### 4.6 T5 技能与扩展

**技能（Skills）**：`pi/packages/coding-agent/src/core/skills.ts`

- **目录结构**：技能目录里放 `SKILL.md`（YAML frontmatter + Markdown 正文），或直接放 `.md` 文件（根目录规则）；
- **发现位置**（`loadSkills`，`skills.ts:420-500`）：
  - 用户级：`~/.pi/agent/skills`；
  - 项目级：`<cwd>/.pi/skills`；
  - 显式 `skillPaths` 传入的文件/目录；
  - 支持 `.gitignore/.ignore/.fdignore` 忽略规则；遇到 `SKILL.md` 后不再向下递归；同名冲突保留先加载的，并记录 collision diagnostics；
- **frontmatter 字段**：`name`（默认取目录名，需符合小写字母数字连字符规范，≤64 字符）、`description`（必填，≤1024 字符）、`disable-model-invocation`（true 时模型不可见，只能用户通过 `/skill:name` 调用）；
- **提示注入**：`formatSkillsForPrompt`（`skills.ts:364-394`）生成 `<available_skills>` 清单（name/description/location），并说明“用 read 工具读取技能文件”：
  ```text
  The following skills provide specialized instructions for specific tasks.
  Use the read tool to load a skill's file when the task matches its description.
  <available_skills>
    <skill><name>...</name><description>...</description><location>/path/SKILL.md</location></skill>
  </available_skills>
  ```
  技能是**按需读取**的：模型根据清单自己用 `read`（或 `bash`）打开 `SKILL.md`，而不是专门的 skill 工具；
- **用户触发**：`/skill:<name>` 斜杠命令会把技能内容展开进用户输入（`agent-session.ts:2415-2426`），`disable-model-invocation` 的技能只能走这条路。

**扩展系统**：`packages/coding-agent/src/core/extensions/`

- 扩展可以从项目 `.pi/extensions/`、全局 `~/.pi/agent/extensions/`、npm/包 manifest 等加载（`loader.ts:804-914`）；
- 扩展 API 包括：`registerTool()`、`registerCommand()`、`registerToolRenderer()`、`registerProvider()`、`registerMcpServer()` 等；
- 事件钩子覆盖很广（`extensions/types.ts:1680-1740`）：`project_trust`、`session_start`、`session_compact`、`before_agent_start`、`tool_call`、`tool_result`、`context`、`before_provider_headers`、`after_provider_response`、`turn_start/turn_end`、`message_start/message_end`、`ui_prompt_start/end` 等；
- `before_agent_start` 可以改系统提示选项甚至直接 `forceSystemPrompt`（系统提示词文档已介绍）。

**MCP**：`mcp-config-schema.ts` / `mcp-servers.ts`

- 配置文件 `mcp.json`（发布 schema `https://pi.dev/schemas/mcp.schema.json`），支持 stdio 和 Streamable HTTP server；
- 配置项含 `description`、`timeout`（默认 60s，进度通知会重置超时）、`exposure / toolExposure`、OAuth（`auth`、`clientSecret`、动态客户端注册、loopback 回调等）；
- 核心只负责验证/存储注册信息，真正连接由 MCP extension（或任何处理 `mcp_servers_change` 事件的扩展）完成；
- MCP 资源工具 `list_mcp_resources / list_mcp_resource_templates / read_mcp_resource` 为固定工具名，MCP server 工具按 `mcp__<server>__<tool>` 命名（`isMcpToolName` 判断）。

**Codemode 与提示模板**：Codemode（`extensions/codemode/`）是独立扩展，把可调用工具以命名空间暴露给 QuickJS 沙盒脚本；`prompt-templates.ts` 提供 `/模板名 args` 提示模板展开；斜杠命令在 `slash-commands.ts` 注册（`/reload` 等）。

### 4.7 pi 小结

| 维度 | 实现 |
|---|---|
| T1 定义与暴露 | `ToolDefinition`/AgentTool：TypeBox 参数 + outputSchema + executionMode + promptSnippet/promptGuidelines 自动进系统提示；内置 8 类工具；扩展 `registerTool`；MCP 4 种 exposure（codemode/deferred/direct/hidden）+ tool_search |
| T2 执行与调度 | agent-loop 根据 `executionMode` / 全局配置决定顺序或并行；同文件写操作走 `withFileMutationQueue` 串行；bash spawn + timeout/abort + 进程组 kill；codemode QuickJS 沙盒（256MB、2 worker、并发模型调用 4） |
| T3 结果与错误 | 2000 行/50KB 截断；bash 尾部保留 + 完整输出落盘 temp 文件；read 头截断可 offset/limit 续读；grep 单行 500 字符；结果 content/details/isError |
| T4 权限与沙箱 | 项目信任门控项目设置/扩展/技能；无内置 per-call 审批模式和 shell 沙箱；扩展 `tool_call` 阻断/改参、`tool_result` 改写；文件队列和 codemode 资源限制 |
| T5 技能与扩展 | SKILL.md（用户/项目/自定义路径，name/description/disable-model-invocation），`<available_skills>` + read 按需加载，`/skill:name` 用户触发；扩展 API + 大量事件钩子；MCP 配置/暴露/资源工具 + 扩展客户端；Codemode QuickJS；提示模板/斜杠命令 |

---

## 5. qwencli（Qwen Code）

### 5.1 一句话概括

qwencli 的工具系统非常完整：`BaseDeclarativeTool` 统一声明工具与调用对象，`ToolRegistry` 负责注册/延迟暴露/权限过滤，`CoreToolScheduler` 做“安全工具并行 + 非安全工具串行”的调度与审批状态机；权限有 deny > ask > allow 规则系统、5 种审批模式（含 AUTO 的 LLM 分类器）和多种沙箱后端；Skills 支持 SKILL.md 的丰富 frontmatter（allowedTools/hooks/model/paths 等）和系统提示增量注入；扩展、MCP、Hooks 均有一等支持。

### 5.2 T1 工具定义与暴露

**工具与调用分离**：`packages/core/src/tools/tools.ts`

- `BaseDeclarativeTool` / `BaseTool` 负责工具声明：`name`、`displayName`、`description`、`parameterSchema`、`kind`（如 `Kind.Read`、`Kind.Edit`、`Kind.Execute`）、`shouldDefer`、`maxOutputChars` 等；
- 每次调用会创建一个 `ToolInvocation` 对象（`:28-155`），包含 `params`、`getDescription()`、`toolLocations()`、`getDefaultPermission()`、`getConfirmationDetails()`、`execute(signal, updateOutput, shellExecutionConfig)` 等；这样同一个工具可以针对不同参数决定不同描述、权限和确认 UI。

**ToolRegistry**：`packages/core/src/tools/tool-registry.ts`

- `registerTool(tool)`：如果工具被 `isToolDisabled`（整工具 deny 规则或旧版 coreTools allowlist）则跳过；MCP 工具重名会自动加 `mcp__server__` 限定名并再次检查 disabled；MCP 工具若不是 model-visible 则不注册；
- 支持**延迟工具**（deferred）：`shouldDefer=true` 或 `settings.tools.eager` allowlist 之外的工具有 schema 但不直接进入首轮模型请求；模型用 `tool_search` 查询后，通过 `tool_call` 桥接调用（`deferredDeclarationFingerprint` 防伪造/漂移）；`tools.eager` 是显式 eager-schema 白名单，`tools.visible` 等配置控制哪些工具可见；
- 内置工具非常丰富（`packages/core/src/tools` 下 126 个文件）：`read-file`、`write`/`edit`、`glob`、`grep`、`shell`、`ls`、`readManyFiles`、`todoWrite`、`web-fetch`、`web-search`、`skill`、`agent`、`askUserQuestion`、`enterPlanMode`/`exitPlanMode`、`memory`、`lsp`、`notebook-edit`、`cron-*`、`task-*`/`team-*`、`send-message`/`list-agents`、`monitor`、`mcp-tool`、`code-mode` 等；
- MCP 工具注册为 `DiscoveredMCPTool`（`mcp-tool.ts`），名称为 `mcp__<serverName>__<serverToolName>`（必要时用 `generateValidName` 规范化，冲突时 `asFullyQualifiedTool()`）；它带 `permissionAliases` 方便权限规则匹配。

### 5.3 T2 执行与调度

**调度器 `CoreToolScheduler`**（`packages/core/src/core/coreToolScheduler.ts`）：状态阶段包括 `queued / scheduled / validating / awaiting_approval / executing` 等；处理参数校验、权限评估、确认交互、执行、结果 finalize、hook、嵌套子调度等。

**并发安全分区**：`packages/core/src/core/tool-concurrency-partition.ts:14-47`

```ts
/**
 * Partition items into consecutive batches by concurrency safety: consecutive
 * safe items are merged into a single parallel batch, and each unsafe item
 * forms its own sequential batch. Order is preserved.
 * Example: [Read, Read, Edit, Read] → [[Read,Read](parallel), [Edit](seq), [Read](seq)]
 */
export function partitionByConcurrencySafety<T>(...) { ... }

export function getToolConcurrencyLimit(): number {
  return parsePositiveIntegerEnv(process.env['QWEN_CODE_MAX_TOOL_CONCURRENCY'], 10);
}
```

判断单个工具调用是否并发安全：`isToolCallConcurrencySafe`（`coreToolScheduler.ts:1673-1715`）

```ts
const canonicalName = canonicalToolName(name);
// Skills register hooks and change session permissions.
if (canonicalName === ToolNames.SKILL) return false;
// Agent tools spawn independent sub-agents with no shared state.
if (canonicalName === ToolNames.AGENT) return true;
// Code Mode lets the model batch independent shell calls explicitly.
if (source === 'code_mode' && canonicalName === ToolNames.SHELL && kind === Kind.Execute) return true;
// Shell commands: check if the command is read-only (e.g., git log, cat).
if (kind === Kind.Execute) {
  const command = ...;
  return isShellCommandReadOnly(command);
}
if (kind === undefined) return false;
return CONCURRENCY_SAFE_KINDS.has(kind);
```

即：

- `skill` 永远串行（会注册 hooks 和修改会话权限）；
- `agent` 并发安全（子 Agent 独立）；
- Code Mode 的 shell 调用允许并发（模型明确批量编排）；
- 普通 shell 用只读命令检查器判断；
- 只读类 Kind 默认安全，其余串行；
- 并行批次的并发度默认 10，可用 `QWEN_CODE_MAX_TOOL_CONCURRENCY` 调整。

**执行流程**：

1. 解析工具名/参数（支持 deferred 工具的 `tool_call` 桥接、CodeMode `exec` 调用）；
2. 创建 `ToolInvocation`，运行 `getDefaultPermission` 得到工具内在权限（allow/ask/deny）；
3. 经 `PermissionManager.evaluate` 合并规则、AUTO 模式分类器、hooks 等决策；
4. 需要 ask 时进入 `awaiting_approval`，通过 `ConfirmationBus`/UI 展示 `getConfirmationDetails()`，等待用户选择（允许一次 / 始终允许项目/用户 / 拒绝 / 修改参数/计划等）；
5. 执行 `invocation.execute(signal, updateOutput, shellExecutionConfig)`，支持流式更新输出、取消；
6. `tool-result-finalizer` 做截断/落盘/统一结果格式化，触发 `PostToolUse`/`PostToolUseFailure` hooks；
7. 嵌套调用（如 Code Mode 或 Agent 内）使用 `NestedToolScheduler` 共享父 batch 上下文。

**Hooks**：`packages/core/src/hooks/types.ts:33-68` 定义事件：`PreToolUse`、`PostToolUse`、`PostToolUseFailure`、`Notification`、`UserPromptSubmit`、`SessionStart`、`PreCompact`、`SessionEnd`、`PermissionDenied` 等；PreToolUse hooks 可以返回 allow/deny/ask 和原因，影响确认流程（`withPreToolUseAskReason` 把原因显示在确认框里）。

### 5.4 T3 结果与错误处理

**ToolResult 结构**（`tools/tools.ts:622-692`）：`llmContent`（发给模型的内容）、`returnDisplay`（UI 展示内容）、`error?`（错误标记）、`rawOutputSize`、`truncatedByProducer`、`persistedOutputFiles`、`outputBudgetApplied`、`interruptedBeforeCompletion` 等。

**截断与落盘**：`packages/core/src/tools/truncation.ts`

- 通用常量：`PREVIEW_SIZE_CHARS = 2000`；单文件最大 50MB，单会话落盘总量 500MB（`MAX_SESSION_BYTES`）；
- `truncateAndSaveToFile(content, fileName, projectTempDir, threshold, truncateLines, keep)`：内容超过阈值时保存完整内容到临时文件，返回“头/尾预览 + 说明 + 文件路径”；支持 `keep: "head" | "tail" | "both"`；
- 截断输出带稳定前缀 `Tool output was too large and has been truncated...` 或 `<persisted-output>`；落盘引用格式有专门检测 `isPersistedOutputStub`，避免重复截断或丢失文件引用；
- 每个工具有自己的输出预算（如 agent 32k、web-search 102k、MCP 500k，`tool-result-retention.ts:19-25` 注释），没有声明预算的工具用全局阈值（默认 30_000 字符，`OVERSIZED_TOOL_RESULT_THRESHOLD_CHARS`）；
- `tool-output-size.ts` 对每次输出测量字符数/估算 token，并记录 provenance（调用 ID、工具名、预算来源、是否截断等）用于 `/context` 和诊断；
- `tool-result-retention.ts` 可分析历史中是否残留超预算结果（防绕过）、统计 largestResultChars 等。

**错误处理**：

- 参数校验失败：`tools/tools.ts:509` 统一生成 `llmContent: "Error: Invalid parameters provided. Reason: ..."`，带 `error.type` 信息；
- 执行失败：`llmContent: "Error: Tool call execution failed. Reason: ..."`；
- 不可重试、被拒绝、被中断各有错误类型；工具结果里的 `error` 会显示给 UI，模型从 `llmContent` 读到原因；
- MCP 工具结果同样经过 `mcp-resource-content`、错误转换和截断流程。

### 5.5 T4 权限、审批与沙箱

**权限规则与决策**：`packages/core/src/permissions/permission-manager.ts`

- 规则来源：`permissions.allow` / `permissions.ask` / `permissions.deny` + 旧版 `coreTools` / `excludeTools` / `allowedTools` 兼容；另有 `tools.eager` 控制 schema 是否 eager；
- 优先级（`:245-250`）：**deny > ask > allow**，每类规则按会话级优先于持久化设置；
- 规则解析支持工具名、路径模式、`Bash(...)` 命令前缀/通配等（`rule-parser.ts`）；对 shell 命令会做**shell 语义分析**：拆分复合命令（`&&`、`;`、管道等）、解析 heredoc、识别破坏性命令（如 `git commit --amend`、`rm -rf` 等）后按最严格结果合并（`evaluate` 中的 Bash-rule pass，`shell-semantics.ts`、`heredoc-partition.ts`、`destructive-commands.ts`）；
- 工具调用自身先通过 `getDefaultPermission()` 给出“内在权限”（如只读命令 `allow`、有副作用的 `ask`、明显危险的 `deny`），再由 PermissionManager 的规则覆盖/升级；
- **安全熔断/信任**：未受信任目录或 session-agent 会话不允许 privileged 审批模式（`getTrustedDerivedApprovalMode` 降级为 `default/plan`，`approval-mode.ts:113-128`）；连续拒绝有 `denialTracking.ts` 统计和一次性重试机制；`PermissionDenied` hook 可以允许一次重试（但会重新走检查）。

**五种审批模式**（`config/approval-mode.ts:13-76`）：

| 模式 | 行为 |
|---|---|
| `plan` | 只分析，不修改文件、不执行命令 |
| `default` | 文件编辑和 shell 命令需要审批 |
| `auto-edit` | 自动批准文件编辑 |
| `auto` | 由 LLM 分类器自动判断安全动作并批准，危险动作转人工（`permissions/autoMode.ts` + `classifier-prompts`，两阶段分类、timeout、hints/softDeny/hardDeny 配置） |
| `yolo` | 自动批准所有工具 |

**确认交互**：`ToolInvocation.getConfirmationDetails()` 返回 `edit / exec / mcp / info / plan / ask_user_question` 等类型的确认详情（`tools/tools.ts:1197-1358`），UI 可展示差异、修改参数、批准一次或“始终允许项目/用户”（保存为对应作用域权限规则）；对于有 `requiresUserInteraction()` 的工具，即使规则允许也必须由人确认。

**沙箱**：`packages/core/src/sandbox/`、`config.ts` 中的 `tools.executionSandbox`：

- 支持多种后端：`bwrap`、`landlock`（Linux）、`sandbox-exec`（macOS Seatbelt）、`docker`/`podman` 容器；
- 文件读写、网络策略由运行时 shell policy 控制；无法沙箱时按配置告警/拒绝；
- 系统提示会按沙箱后端注入对应提示（见系统提示词文档）。

**MCP 审批**：项目级 `.mcp.json` 中的 MCP server 要经过用户批准（`mcp-client-manager.ts:1262, 3076` 等：`Skipping MCP server pending approval`）；配置哈希变化后重新进入待审批状态（`mcp/configHash.ts`）；MCP 工具调用同样走 `permissionAliases` 和工具权限流程。

### 5.6 T5 技能与扩展

**Skills**：`packages/core/src/skills/`

- **来源与路径**（`skill-paths.ts`、`types.ts:10-15`）：项目 `.qwen/skills/`、用户 `~/.qwen/skills/`、扩展提供、bundled 内置；`SKILL.md` + YAML frontmatter + Markdown 正文；有严格的路径/符号链接安全检查（`assertRealProjectSkillPath` 防 dangling symlink 逃逸）；
- **frontmatter 能力**（`types.ts:27-165`）：
  - `name`、`description`、`when_to_use`、`argument-hint`；
  - `allowedTools`：技能激活期间追加为**会话级 allow 权限规则**（如 `Bash(git *)`、`Edit`、`mcp__server__tool`），只增不减，不改变可见工具集合；
  - `hooks`：技能激活时注册会话级 hooks（持续整个会话）；
  - `model`：技能执行时的模型覆盖（`fast` / 模型 ID / `authType:modelId`）；
  - `disable-model-invocation`：对模型隐藏，只能用户通过 `/<skill-name>` 调用；
  - `user-invocable`：是否允许用户斜杠调用；
  - `paths`：条件激活——只有当工具调用触及匹配该 glob 的项目相对路径时，技能才出现在 SkillTool 列表里（`skill-manager.ts:616-680`、`skill-activation.ts`）；
  - 扩展技能以 `<extensionName>:<authoredName>` 作为唯一标识（例如 `ms-office-suite:pdf`）；
- **提示注入**：技能列表通过 `<available_skills>` 放在 `SessionStart` 的 `<system-reminder>` 或 per-turn delta 里（`environmentContext.ts`），Skill 工具描述保持**静态**（`tools/skill.ts:73-111` 注释明确说明这是为了不改变 tools 段、保护 prompt-cache 前缀）；
- **加载**：`SkillTool`（`tools/skill.ts`）接受 `skill`（名称）或 `query`（按名称/关键词查询描述），调用时校验可用性、权限，输出 `<skill_content>` 文本（`buildSkillLlmContent`），并触发 `allowedTools`/hooks 副作用；也支持 `refreshSkills`、`turn-skill-snapshot` 按 turn 固定列表；
- **管理命令**：`/skills`、`/skill:<name>` 用户触发；`skill-curator` 支持自动生成/整理 SKILL.md 到 `.qwen/pending-skills/` 等待确认。

**扩展（Extensions/Plugins）**：`packages/core/src/extension/`

- `extensionManager` 支持从本地、GitHub、npm、归档安装扩展，处理兼容转换（Claude/Gemini/Qoder 扩展格式）、启停、版本检查、变量替换、归档安全检查等；
- 扩展可以贡献：自定义工具、MCP server、斜杠命令、Agent/子 Agent 定义、Skills、Hooks、上下文文件（`context-files.ts`）、设置项等；
- 扩展通过 Manifest 声明，加载进 `Config` 并参与初始化；与 Claude 兼容的 `.claude` 扩展可通过 `claude-converter.ts` 转换。

**MCP**：

- `mcp-client-manager.ts` 管理连接池、懒启动、重连、超时/重试、OAuth（`mcp/oauth-*`、token storage、`google-auth-provider`）、项目配置审批与哈希绑定；
- MCP 工具注册为 `DiscoveredMCPTool`，继承通用权限/调度/截断；MCP resources 有 `read-mcp-resource.ts` 等工具；MCP server 的 prompts 也作为 prompt 来源；
- 支持 MCP tool annotations 与权限别名、MCP App resource 权限等。

**Hooks**：`packages/core/src/hooks/` 提供命令型/函数型 hook、异步 hook 注册表（默认并发上限，`asyncHookRegistry.ts:18-30`）、超时、失败策略、matcher 条件、环境变量插值、JSON/stdout 协议解析、并发限额 (`hook-command-cgroup.ts`) 等；与工具执行（Pre/PostToolUse）、权限（PermissionDenied）、会话生命周期、压缩（PreCompact）等全链路对接。

### 5.7 qwencli 小结

| 维度 | 实现 |
|---|---|
| T1 定义与暴露 | `BaseDeclarativeTool` + `ToolInvocation`（getDefaultPermission/getConfirmationDetails/execute）；`ToolRegistry` 注册/禁用/重名限定；deferred 工具 + `tool_search`/`tool_call`；126 个内置工具文件；MCP 工具 `mcp__server__tool` |
| T2 执行与调度 | `CoreToolScheduler` 状态机；`partitionByConcurrencySafety`（安全工具并行，默认并发 10；skill 串行、agent 并发、shell 按只读判断）；确认交互与嵌套调度；Pre/PostToolUse hooks；参数 validate 和流式输出 |
| T3 结果与错误 | `ToolResult {llmContent, returnDisplay, error}`；按工具预算/全局阈值截断、预览 2000 字符、完整输出落盘、`<persisted-output>` 检测、会话 500MB 上限；provenance/retention 诊断；统一错误文本 |
| T4 权限与沙箱 | deny > ask > allow 规则 + shell 语义/heredoc/破坏性命令分析；default/plan/auto-edit/auto（LLM 分类器）/yolo；未信任目录降级；确认 UI（编辑 diff/命令/MCP/计划）；ProceedAlways 保存规则；bwrap/landlock/sandbox-exec/docker/podman 沙箱；MCP 项目审批 + 哈希 |
| T5 技能与扩展 | SKILL.md（project/user/extension/bundled），allowedTools/hooks/model/disable-model-invocation/paths 条件激活；`<available_skills>` 增量 system-reminder + 静态 SkillTool 描述；扩展管理/格式转换；MCP pool/OAuth/审批；Hooks 全生命周期 |

---

## 6. deepseek-harness

### 6.1 一句话概括

deepseek-harness 的工具层是**面向契约和编排**的：`ToolDefinition` 强制要求输出 schema 与 render 投影，`ToolsService` 按作用域（Cordis scope）组合工具与系统提示 guidance，`ToolExecutionPipeline` 把一次调用拆成准备、审批、守卫、执行、后处理多个严格阶段；批量执行在保证“策略和结果按模型顺序提交”的同时让安全工具并行；工具注册表既能走原生直接调用，也能挂成 PTC（Programmatic Tool Calling）根，让模型通过 `run_code` 程序调用所有工具；沙箱策略、技能注册表和 MCP 管理都是独立可插拔服务。

### 6.2 T1 工具定义与暴露

**工具契约**：`deepseek-harness/packages/core/tools/src/contracts.ts`

`ToolDefinition` 继承 `ToolSchema`（name/description/parameters），并强制要求：

```ts
export interface ToolDefinition extends ToolSchema {
  /** Mandatory canonical output declaration. */
  readonly output: ToolOutputDefinition
  execute(args: unknown, exec: ToolRunContext): Promise<unknown>
  ...
}
```

- `output` 包含 JSON Schema + `render(args, value)`（把规范 JSON 值渲染成模型可见 ContentBlock），还可用 `presentationMeta` 给 UI 呈现；
- 可选 `tool.guidance`：`{section, order, text, retirement}`，在注册工具时同步注册/撤销系统提示 section，且只在当前作用域仍能看到该工具时渲染（见系统提示词文档）；
- 可选 `timeoutMs`、`host`（`bound/explicit/independent` 决定与执行机器的关系）、`resolveHost`、`isConcurrencySafe(args)`（唯一返回 `true` 才并行，其他一律串行—fail-closed）、`projectContent` / `finalizeContent`（执行前后的内容投影/最终变换）、`presentCall/presentResult`（UI 展示，必须纯函数可重放）。

**注册与作用域**：`packages/core/tools/src/index.ts`

- `ctx.tools.register(tool)` 在调用方 scope 注册工具；近层 scope 覆盖远层同名定义；`include(registry)` 可组合其他注册表；工具名冲突/保留名 `run_code` 会在加载时失败；
- 每个工具注册同时通过 `systemPrompt.tools(...)` 向系统提示提供 schema（`projectToolSchema` 只保留 name/description/parameters，丢弃 `timeoutMs` 等内部字段），并在需要时注册 guidance section；
- 支持 `tools.restrict({allow, deny})` 在子 Agent / preset scope 限制可见工具；
- 工具以包模块化提供：`tool-fs`（read/read_image/write/edit/apply_patch）、`tool-bash`、`tool-pwsh`、`tool-web`（search/fetch）、`tool-lsp`、MCP、`tool-skill`、`tool-subagent`、`tool-subagent-control`、PTC `run_code` 等。

**PTC（程序化工具调用）注册表**：`packages/core/tool-registry-ptc/src/index.ts`

- 与原生根（每个工具一个 schema）不同，PTC 根只暴露一个模型可见工具 `run_code`（`PTC_ONLY_INSTRUCTION`：
  `` `run_code` is the only tool you can call directly — a tool call naming any other tool fails. Reach every tool the SDK declares below from inside the program.``）；
- 内部把注册表中的工具生成 TypeScript SDK 声明（`renderToolsSdk`），模型在程序里调用它们；`run_code` 仍是普通 ToolDefinition，受同一套 pipeline/权限/sandbox 控制；
- 程序内并发调用有 `maxSubCallsPerMinute`、`maxParallelSubCalls`、`timeoutMs` 限制（`ptc.ts:288-292, 789-793`）。

### 6.3 T2 执行与调度

**执行管线**：`packages/core/tools/src/pipeline.ts:88-360`

`ToolExecutionPipeline` 把一次调用拆成严格阶段：

1. **解析可见定义**：`lookup` 当前 scope 的工具；被拒绝/隐藏/不可用的调用在进入任何策略前就失败；
2. **快照参数**：要求参数是 lossless JSON，深冻结传给后面的阶段（防止 getter 重放/变更）；
3. **执行机器解析**：`resolveCallHost` 确定本地或远端 execution host；`host` 不支持则报 `HOST_UNSUPPORTED`；
4. **`prepare`**（`:290-360`）：
   - `tools/pre-execute` waterfall 决定 `allow / ask / cancel`；
   - 若为 ask，调用 `serviceAsk`（走用户审批）；
   - `tools.checkGuards(exec)` 运行注册的 guard 策略；
   - 被拒绝时立即生成最终错误结果，不执行 body；
   - 支持取消检查（调用方的原始 signal 贯穿）；
5. **执行**：调用 `definition.execute(exec.arguments, exec)`，返回规范 JSON 值；
6. **后处理**：
   - `projectContent` 可替换模型可见内容；
   - `tools/post-execute` waterfall 可改写/拒绝结果（不能把失败结果值替换掉）；
   - 输出 schema 验证、`render` 生成 ContentBlock；
   - `finalizeContent` 是最后一道同步变换（每个结果只调用一次，包括绕过 post-execute 的失败）；
7. **结果物化**：生成标准工具结果消息，带错误/元信息、presentation 等。

**批量调度**：`packages/core/tools/src/batch.ts:18-120`

```ts
export const DEFAULT_MAX_PARALLEL_TOOL_CALLS = 10

export async function executeToolBatch(input, pipeline) {
  ...
  let next = 0
  while (next < planned.length) {
    const first = planned[next]
    const mode = pipeline.executionMode(first.exec).kind
    const group = mode === 'parallel' ? planned.slice(next) : [first]
    const outcome = await runGroup(pipeline, settlement, maxParallelToolCalls ?? DEFAULT_MAX_PARALLEL_TOOL_CALLS, group, mode, signal)
    next += outcome.consumed
    ...
  }
  return settlement.result(concluded)
}
```

- `executionMode` 只有工具 `isConcurrencySafe(args) === true` 才是 `parallel`，未知/报错/校验失败的都按 `exclusive` 串行（fail-closed）；
- 连续 parallel 调用可成组并发（上限默认 10）；遇到 exclusive 调用作为屏障，等当前并发组结束再单独执行；
- **策略与结果严格按模型顺序**提交：后面调用的 pre-execute、审批不会越过前面调用；结果消息也按原 tool_call 顺序输出；
- 取消/中断时停止启动新调用，排空已启动调用，并为未启动调用合成跳过/中止结果；
- 嵌套工具/子 Agent 调用通过 `tools/execute` wrapper、`parent` 关系等保持上下文与顺序。

**超时**：工具可声明合作式 `timeoutMs`，由 timeout policy wrapper 在 `tools/execute` 阶段执行；bash 工具另有前台 timeout + 超时转后台（`promoteOnTimeout`）机制，后台通过 jobs 服务管理。

### 6.4 T3 结果与错误处理

- **输出契约**：每个工具必须声明 `output.schema` 与 `render`，执行返回的规范值先校验 schema，再通过 `render` 生成模型内容、通过 `presentationMeta` 生成 UI 呈现；展示与模型可见内容分离且可重放；
- **结果结构**：`ToolExecutionResult` 包含规范化内容、错误、`isError`、`concludesTurn`、`meta` 等；遇到 Hook/策略拒绝或参数错误都归一化为标准错误结果，保留错误码与信息；
- **长输出处理**：
  - `tool-fs` 的 `read` 限制单次读取行数（默认 `READ_LIMIT = 2000`）、单行长度、总字节（`read.ts:16-28`、`readMaxBytes` 等在 `tool-fs/index.ts` 配置），支持 `offset/limit` 分页；
  - `tool-bash` 的 stdout/stderr 超过 `maxBytes` 时截断为尾部，并通过 `spillPath` 返回完整输出文件路径（`tool-bash/src/index.ts:187-199`）；
  - 压缩链路上的 `tool-result-pruner` 会进一步对超过 8192 字符的旧工具结果做头尾裁剪（见模型调用与上下文管理文档）；
- **错误类型**：工具参数错误（`ToolArgsError`）会反馈给模型让其重试；沙箱拒绝会变成 `[sandbox: file access denied under <mode> mode]` 等明确标记（`tool-bash/src/index.ts:131`），并附上提升权限的指导，模型不会把它误当成普通失败重试；
- **PTC 输出**：`run_code` 返回 `logs`、`outputTruncated`、`sandbox` 状态等；日志/脚本输出也有大小限制，失败时返回结构化错误。

### 6.5 T4 权限、审批与沙箱

deepseek-harness 的权限模型偏向**能力与沙箱策略**，而不是简单的工具 allow/deny 列表：

**1. 沙箱策略（`packages/sandbox/sandbox-policy/src/index.ts`）**

- 三种模式：`read-only`（默认/fail-safe）、`workspace-write`、`danger-full-access`；
- 解析优先级（`:170-215` 注释）：单次操作已批准升级模式 > 会话最后一条 `sandbox/mode` 事件 > 部署默认；`workspace-write` 的边界是当前会话工作目录，可配置 `additionalWritableRoots`；
- 会话级切换是持久化事件 `sandbox/mode`（`session-mode.ts:25-40`），由投影折叠；系统提示通过 `sandbox:policy` runtime context 告诉模型当前模式（见系统提示词文档）；
- 模式切换的工具参数（`sandbox_permissions` + `justification`）会经过 `approveEscalation`（审批服务）批准后仅对当前调用生效。

**2. 文件系统沙箱（`packages/fs/fs-sandbox/`）**

- `SandboxedFileSystem` 包裹本地文件系统：`writeText/writeBytes/editText/patchText/deleteFile/moveFile` 等变更前都先 `checkedTarget` 校验目标是否在可写根下；读取在所有模式放行；
- 路径包含判断 `containment.ts`：先做规范化路径的字面比较，再对不存在的后缀逐级向上找最近存在的祖先，用 `stat(dev, ino)` 比较文件系统身份，防止 Windows 8.3/大小写/符号链接别名绕过；
- `tool-fs` 的写/编辑/打补丁工具只暴露 `sandbox_permissions` 字段（当配置了沙箱执行器时），通过 `FsSandboxController.resolvePolicy` 解析每次调用策略，拒绝时转换为统一 `[sandbox: …]` 标记。

**3. Bash / 命令执行沙箱**

- `tool-bash` 根据 `ctx.shell.sandboxMode` 与 `ctx.sandboxPolicy` 为每次命令解析沙箱策略；`sandbox_permissions` / `justification` 通过 `approveEscalation` 审批；本地前台有 timeout，超时默认保留为后台 job（`promoteOnTimeout`）；
- 支持 execution host：远端主机上的命令按目标 host 的策略执行；若模型不能切换 host，子 Agent 的目录也被限制等；
- `packages/sandbox/sandbox-local` / `sandbox-windows-acl` 提供具体后端/平台实现（如 Windows ACL/token 限制）。

**4. 工具级策略与审批管线**

- `tools/pre-execute` waterfall：插件/部署策略可对调用做 allow/ask/deny/cancel；ask 交给 `serviceAsk` 审批服务（对应 `ctx.approval` 等）；
- `tools/checkGuards`：注册的 guard 策略作为额外拒绝层（失败闭包）；
- `isConcurrencySafe` 默认 false，只有明确声明且参数安全的工具才并行；
- `tools/post-execute` 可做输出敏感信息脱敏/替换/拒绝；
- PTC 根中每个嵌套工具调用仍走各自工具策略与审批；程序级 `sandbox_permissions` 需要 justification + 审批，只对单次程序运行生效。

**5. 外部进程/环境隔离**

- 外部子 Agent（claude-code、codex、acp、dsh-sdk）通过 `dsh-subprocess` 启动，清理父环境凭据，仅传显式配置的 `env`；
- MCP server 运行在独立进程/连接中，工具调用经过超时/重连/错误脱敏。

### 6.6 T5 技能与扩展

**技能（Skills）**：`packages/skill/`

- **注册表**：`skill/src/index.ts` 定义 `ctx.skills` 服务：合并多个 `SkillProvider` 的目录，支持作用域层（`ScopedLayers`），按 provider rank 决定同名技能优先级；技能名必须是 kebab-case；权限/调用策略 `invocation: { modelInvocable, userInvocable }`；
- **文件系统 provider**：`skill-filesystem/src/discover.ts` 扫描项目 `.dsh/skills`、`.agents/skills`、自定义根、用户 `~/.dsh/skills`、`~/.agents/skills`、bundled 根；通过向上查找 `.git` 确定项目根；支持 chokidar 监听变更（防抖/稳定性阈值）；rank 顺序（`skill-filesystem/src/index.ts:57-66`）：
  ```ts
  const SOURCE_RANKS = {
    'project-dsh': 100,
    'project-agents': 200,
    'custom': 300,
    'user-dsh': 400,
    'user-agents': 500,
    'bundled': 600,
  }
  ```
  即项目 `.dsh` 优先于项目 `.agents`，再自定义、用户 `.dsh`、用户 `.agents`，最后 bundled；
- **目录格式**：`skill-filesystem` 解析每个技能目录下的指令文件（如 SKILL.md 风格 frontmatter：name/description/whenToUse/invocation 等），并支持相对资源基目录/URL/opaque 资源定位（非本地 execution host 也支持）；
- **会话技能目录**：`skill/tool-skill/src/index.ts` 的 `skill` 工具 + `agent/pre-step` 监听器：
  - 向会话发布 `<system-reminder>\n<available_skills>...</available_skills>...` 的目录消息（`catalog` 形式，带 `SkillCatalogSource` 元数据，记录 entries 以便 UI 展示），目录变化时发替换版本，历史摘要基于 digest 避免重复发送；目录中每个技能描述默认最多 500 字符（`DEFAULT_CATALOG_DESCRIPTION_MAX_LENGTH = 500`，可配置）；
  - `skill` 工具参数只有 `name`，加载后返回 `{ name, provider, resourceBase, content }`，`render` 输出 `<skill_content name="...">...<skill_instructions>正文</skill_instructions>` 形状；
  - 仅 `modelInvocable` 技能进入目录和工具可加载；用户可以用 `/<skill-name>` 显式调用 `userInvocable` 技能（`agent/pre-step` 扫描用户消息首行，注入 `<skill_content>` 作为 `instructions` 上下文），`disable-model-invocation` 只能用户调用；
  - 技能内容/资源可按作用域和 host 解析（跨 execution host 也能读取）。

**MCP**：`packages/mcp/`

- `mcp-manager` 管理配置的 server 与插件注册的 server，负责 reconciling、探活、OAuth 授权会话、状态查询、重启/卸载；
- `mcp-client/tools.ts` 把 MCP server 的工具列表桥接进 Harness ToolRuntime：
  - 公共名规则：`mcp__<serverName>__<rawName>`；如果名字含非法字符/超 64 字符会做规范化并在结尾加 SHA-256 12 位 hash，保证唯一且满足 DeepSeek function-name 契约（`tools.ts:127-137`）；
  - **两阶段 swap**：先拉取新 generation 的工具并构建全部 `ToolDefinition`，网络/重名失败不会动旧工具；成功后 dispose 旧 generation 再注册新 generation，注册冲突则回滚并关闭连接；
  - 支持 on-demand 工具加载（`McpToolLoader`，通过 loader 工具按需加载，不必全量声明）；
  - MCP 工具调用带超时、错误脱敏（redact secrets）、session 被服务端拒绝时通过 replacement connection 重试一次（`McpSessionRefused`）；
  - 结果保留 content blocks 和 structuredContent，图片块可转存 attachment；MCP resources 通过 `list_mcp_resources` / `list_mcp_resource_templates` / `read_mcp_resource` 统一工具提供，标注 `isConcurrencySafe: () => true`；MCP server instructions 通过 systemPrompt context 注入（见系统提示词文档）；
- `mcp-account` 等处理账号/OAuth 流程。

**PTC（Programmatic Tool Calling）**：`core/tool-registry-ptc`

- 把注册表里的工具生成 TypeScript SDK 声明（`ts-types.ts`），模型只直接调用 `run_code` 编写程序；程序内工具调用受同一套 `ToolExecutionPipeline`、guard、sandbox、审批、超时/并发限制管控；
- 支持 `run_code` 的 `sandbox_permissions` 单次升级审批；`ptcRuntime` 可限制/隔离运行时；程序内调用保持可控并发与配额（`maxParallelSubCalls`、`maxSubCallsPerMinute`）；
- 另有 `tool-registry-native`（每个工具直接 schema）作为另一种根注册表选择。

**其它扩展机制**：Cordis 插件系统本身即扩展框架，工具/上下文/skill provider/沙箱策略等都通过插件挂载；`packages/fs/tool-str-replace-editor` 等额外工具包；`packages/web` 支持 web search/fetch 及信任/策略（`tool-web/src/trust.ts`、`web-fetch-http/src/policy.ts`）；`packages/lsp` 提供 LSP 工具；`packages/plan`、`goal`、`todo` 提供工作流类工具。

### 6.7 deepseek-harness 小结

| 维度 | 实现 |
|---|---|
| T1 定义与暴露 | `ToolDefinition`：schema + 强制 output {schema, render} + execute + 可选 guidance/timeout/host/isConcurrencySafe/投影钩子；`ToolsService` 作用域注册/覆盖/restriction/include；Native 根 vs PTC `run_code` 根；包化工具集 |
| T2 执行与调度 | `ToolExecutionPipeline`：快照参数→host 解析→pre-execute waterfall/ask→guards→execute→post-execute/finalize；`executeToolBatch` 并行组（上限 10）+ exclusive 屏障，策略/结果按模型顺序提交；PTC 程序调用配额/并发/超时 |
| T3 结果与错误 | 输出 schema 验证 + `render` 模型内容 + `presentationMeta`；错误统一化；fs read 2000 行限制；bash 输出截断+spill 文件路径；sandbox 拒绝专用标记和升级指导；PTC 结构化日志/截断 |
| T4 权限与沙箱 | 沙箱策略三模式（默认 read-only，workspace-write 绑定会话目录，可追加可写根，单次升级审批）；fs-sandbox 变更路径 containment（dev/ino）；bash/工具沙箱；pre-execute/guards/审批/后处理策略层；PTC 审批；外部进程凭据清理 |
| T5 技能与扩展 | Skill provider 注册表 + 作用域/rank（project-dsh 100…bundled 600）+ 文件系统发现/监听 + 会话 `<available_skills>` 目录 + `skill` 工具/用户斜杠注入；MCP manager/client 两阶段工具 swap、命名规范化/哈希、按需加载、resources 工具；PTC 程序化工具；Cordis 插件扩展一切能力 |

---

## 7. 横向对比总表

| 维度 | opencode (sst) | Claude Code | pi | qwencli | deepseek-harness |
|---|---|---|---|---|---|
| **T1 定义与暴露** | 插件式 `Tool.Service`，`editor.add({name,description,input,output,execute,options.codemode})`；snapshot 按 hidden/权限/Code Mode 分流；命名空间；29 个内置插件文件 | 工具对象含 schema/描述/checkPermissions/validateInput/只读/并发安全/执行生成器/渲染；`iE` 按整工具 deny + isEnabled 过滤；MCP `mcp__server__tool` + annotations | `ToolDefinition`/AgentTool：TypeBox 参数 + promptSnippet/promptGuidelines 进系统提示；8 类内置工具；扩展 `registerTool`；MCP exposure（codemode/deferred/direct/hidden） | `BaseDeclarativeTool` + `ToolInvocation`；ToolRegistry 支持禁用/重名限定/deferred + tool_search/tool_call；126 个内置工具文件；MCP `mcp__server__tool` | `ToolDefinition` 强制 output {schema,render} + execute + guidance/guard/concurrency/host；ToolsService 作用域组合；Native 与 PTC `run_code` 两种根 |
| **T2 执行与调度** | before/after hook + decode/execute/settle + 图片规范化；模型并行 tool calls；shell 超时转后台；Code Mode 脚本/durable/嵌套权限 | `call` 异步生成器 progress/result；`isConcurrencySafe` 等元数据；Bash 后台 + BashOutput/KillShell；Pre/Post hooks；validateInput | agent-loop 根据 `executionMode`/全局配置决定顺序或并行；同文件写队列串行；bash spawn/timeout/abort；codemode QuickJS 沙盒（256MB、2 worker） | `CoreToolScheduler` 状态机 + 并发安全分区（默认并发 10；skill 串行、agent 并发、shell 只读判断）；确认交互；嵌套调度；hooks | `ToolExecutionPipeline` 多阶段严格管线 + guards/审批/post-execute；batch 并行组上限 10 + exclusive 屏障，结果按模型顺序；PTC 程序调用并发/配额/超时 |
| **T3 结果与错误** | 2000 行/50KiB 截断并落盘保留 7 天；schema 校验；`Tool.Error` 统一；图片校验；MCP 错误转换 | Bash 输出 30000/上限 150000；MCP 大响应警告；异常转 tool_result 错误；hooks 追加上下文；展示/模型结果分离 | 2000 行/50KB 截断；bash 尾部保留 + 完整输出 temp 文件；read 头截断可续读；grep 单行 500 字符；content/details/isError | `ToolResult {llmContent, returnDisplay, error}`；per-tool/全局预算截断、预览 2000、完整输出落盘、`<persisted-output>`、会话 500MB；provenance 诊断 | output schema + render + presentationMeta；read 2000 行；bash 截断 + spillPath；sandbox 拒绝专用标记 + 升级指导；post-execute 可改写结果 |
| **T4 权限与沙箱** | 规则 `{action,resource,effect}` + wildcard/路径大小写；agent/session/managed/saved/hook/unattended 多层；工具内 `permission.assert`；ask/allow always/纠正反馈；无集中 OS 沙箱（文件由权限和目录约束） | 4 种权限模式；allow/ask/deny 规则 + 路径规范化 + 敏感文件/设置 + acceptEdits 工作目录 + 建议；MCP passthrough/资源 allow；Bash 沙箱 network/filesystem 配置；PreToolUse 可决定权限 | 项目信任门控项目设置/扩展/技能；无内置逐调用审批/沙箱；扩展 `tool_call` 可阻断/改参、`tool_result` 改写；before/afterToolCall 钩子；文件写队列与 codemode 资源限制 | deny>ask>allow + shell 语义/heredoc/破坏性命令分析；default/plan/auto-edit/auto(LLM 分类)/yolo；未信任目录降级；ProceedAlways 保存；bwrap/landlock/sandbox-exec/docker/podman 沙箱；MCP 项目审批+哈希 | 沙箱策略模式 read-only/workspace-write/danger-full-access（默认 read-only，会话目录边界，单次升级审批）；fs-sandbox 路径 containment；bash/fs 沙箱；pre-execute/guards/审批/后处理；外部进程凭据清理 |
| **T5 技能与扩展** | SKILL.md（目录/URL/内置）+ `<available_skills>` 增量 + `skill` 工具 + `skill://` 文件；MCP 工具/资源/instructions 自动注册；CodeMode `execute`/durable/agent()/llm()；插件命令 | 1.0.128 无 SKILL.md；自定义斜杠命令（Markdown prompt）+ 插件（命令/Agent/MCP）+ MCP tools/resources/instructions + hooks 事件 + 输出风格/子 Agent | SKILL.md（用户/项目/自定义路径，disable-model-invocation）+ `<available_skills>` + read 按需加载 + `/skill:name`；扩展 API 与大量事件；MCP 配置/暴露/资源工具 + 扩展客户端；Codemode QuickJS；提示模板 | SKILL.md（project/user/extension/bundled，allowedTools/hooks/model/disable-model-invocation/paths 条件激活）；`<available_skills>` system-reminder 增量 + 静态 SkillTool 描述；扩展管理/格式转换；MCP pool/OAuth/审批；Hooks 全生命周期 | Skill provider 注册表 + 作用域/rank（project-dsh 100…bundled 600）+ 文件发现/监听 + 会话目录 + `skill` 工具/用户斜杠；MCP 管理/两阶段工具 swap/命名哈希/按需加载/资源工具；PTC 程序化工具；Cordis 插件扩展一切 |

---

## 8. 共同点与主要差异

### 8.1 共同做法

1. **工具声明都包含“给模型看的 schema/描述”和“给运行时用的元数据”**
   - 描述、参数 schema 是共同的最低要求；
   - opencode 有 codemode/idempotent、Claude 有 readOnly/concurrencySafe/destructive、qwen 有 Kind/预算/延迟、deepseek 有 host/timeout/guidance；
   - 说明各家都在把“风险/并发/展示/调度”作为工具自身属性声明出来，供系统统一处理。

2. **长输出统一“截断 + 摘要/预览 + 完整输出落盘”**
   - opencode：2000 行 / 50 KiB → 写入 tool-output 文件（7 天）；
   - pi：2000 行 / 50KB → bash 写入临时文件并返回路径；
   - qwen：预览 2000 字符、按工具预算、落盘 + `<persisted-output>` 防重复；
   - deepseek：bash `spillPath` + fs read 2000 行；
   - Claude：Bash 输出长度配置 + MCP 大响应警告。
   这是控制上下文的通用手段（详见模型/上下文文档）。

3. **权限从“简单确认”走向“分层策略 + 用户审批 + 受控沙箱”**
   - opencode：agent/session/managed/saved/hook 多层规则 + ask；
   - Claude：模式 + allow/ask/deny 规则 + 路径敏感检查 + hooks；
   - qwen：规则优先级 + 审批模式 + LLM 自动分类 + 沙箱；
   - deepseek：沙箱策略模式 + pre-execute/guards/approval + 单次升级审批；
   - pi 较简单，但也用“项目信任”隔离未信任项目资源，并把 `tool_call` 留给扩展做拦截。

4. **MCP 都是“把外部 tools/resources 接入统一工具注册表”**
   - 命名都采用 `mcp__<server>__<tool>` 风格；
   - 都做工具注解（readOnly/idempotent）映射、错误转换、超时/重连、资源工具有序提供；
   - 都面临名称规范化与冲突处理（qwen 用 `generateValidName`/重名限定、deepseek 用字符替换 + 12 位哈希、opencode 用 namespace、pi 用 exposure/overrides）。

5. **技能都回到“按需加载 + 列表先进提示”**
   - SKILL.md 类（opencode、pi、qwen、deepseek）：先注入技能目录（名称+描述+位置），任务匹配时再加载正文，避免把所有技能正文塞进系统提示；
   - 各自都用权限/调用策略控制“模型能不能看到/用户怎么触发”；
   - Claude 1.0.128 没有 SKILL.md，用 slash 命令 + 插件 + MCP 作为同类能力。

### 8.2 主要差异

| 关注点 | 差异 |
|---|---|
| **权限系统复杂度** | qwencli 最复杂（deny>ask>allow + shell 语义分析 + 5 种模式含 LLM 分类器 + 沙箱 + MCP 审批）；opencode 规则化程度高但更简洁；Claude 模式+规则+敏感路径+hooks 平衡；deepseek 偏“沙箱策略 + 管线审批”；pi 核心没有逐调用审批 |
| **沙箱** | qwencli 支持 bwrap/landlock/sandbox-exec/docker/podman；deepseek 有 read-only/workspace-write/danger-full-access 沙箱策略和 fs containment；Claude 有 Bash 沙箱配置；opencode/pi 核心没有通用 OS 沙箱（靠权限/信任/isolated worker） |
| **工具调度** | qwen 和 deepseek 都有并发安全分区 + 并发上限 + 结果按序提交；pi 用工具 executionMode 决定顺序/并行并有同文件写队列；opencode 主要靠模型并行/CodeMode 脚本内并发；Claude 用工具属性与后台 shell |
| **结果处理** | deepseek 强制 canonical output schema + render 投影，最类型化；qwen 结果字段和预算/ provenance 最细；opencode/pi 都有专门截断落盘模块；Claude 输出限制相对少，靠 hooks/MCP 提示 |
| **Codemode/PTC** | opencode 的 Code Mode 集成最深（工具自动转为脚本目录、durable 执行、快照、REPL、agent()/llm()）；deepseek 用 PTC 根注册表 + TS 类型 SDK；pi 用 QuickJS 沙盒作为独立扩展；qwen 有 code-mode 支持；Claude 1.0.128 未见类似脚本工具 |
| **技能实现** | opencode/qwen/deepseek 都有完整 SKILL.md 体系，但细节不同：qwen 的 allowedTools/hooks/conditional paths 最丰富；deepseek 的多 provider/rank/作用域/跨 host 最工程化；opencode 支持 URL/embedded 技能来源与 `skill://` 文件读取；pi 最轻量（目录 SKILL.md + read 按需加载 + `/skill:`）；Claude 1.0.128 无 SKILL 体系（slash commands/plugins 替代） |
| **扩展机制** | pi 的扩展 API 事件面最广、最容易写自定义工具/钩子；opencode 插件通过 Effect 服务 transform 所有能力；qwen 扩展管理器支持 Git/npm/归档/多格式转换；deepseek 完全基于 Cordis 插件组合（工具/技能/MCP/沙箱都是包）；Claude 插件生态偏向命令/Agent/MCP/hooks |

---

## 9. 对实现我们自己 Agent 的启发

如果要给 `agent/agent.py` 逐步增加工具与技能能力，可以从上面的对比里挑出投入产出比最高的点：

1. **先建立“工具元数据 + 统一结果格式”**：每个工具除了 schema/execute，再加一个简单的结果封装（内容 + 是否错误 + 可选元数据），并统一做超长输出截断（例如 2000 行 / 50KB，完整输出写文件并告知路径）；
2. **工具描述和工具指导分离但配套**：工具 schema 的 description 负责“是什么/参数”，独立的 `TOOL_GUIDANCE` 负责“什么时候用/怎么用”，只为当前可用工具注入（我们的 `prompt_builder` 已经具备这个机制）；
3. **权限先做轻量版**：至少支持一个 allow/deny/ask 规则表 + 当前工作目录限制，高风险工具（shell/写文件）在执行前检查并提示用户；后续再增加沙箱或审批模式；
4. **MCP/技能按需扩展**：技能用“SKILL.md + 系统提示只放名称/描述 + 按需读取正文”的模式最容易实现且节省上下文；MCP 接入时统一 `mcp__server__tool` 命名、把外部错误转成普通工具错误；
5. **并行调度谨慎起步**：默认顺序执行，给只读工具声明 `is_concurrency_safe`，再实现“安全工具并行、非安全工具作为屏障”的分区逻辑，避免文件/状态竞态。
