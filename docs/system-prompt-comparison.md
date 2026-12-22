# 五款 CLI Agent 系统提示词设计对比分析

> **分析对象**：opencode（sst 当前版）、Claude Code、pi、qwencli（Qwen Code）、deepseek-harness。
>
> **代码位置**：本文所有路径都相对于 `/home/xxf/`，行号是精简后源码里的实际行号。
>
> - opencode：`opencode-sst/`（当前 TypeScript 版；已归档的 Go 旧版不纳入本文分析）
> - Claude Code：`claudecode/cli.js`（npm `@anthropic-ai/claude-code@1.0.128`，官方只发布打包后的压缩代码，行号为该文件物理行号）
> - pi：`pi/`（`@earendil-works/pi-coding-agent`）
> - qwencli：`qwencli/`（`@qwen-code/qwen-code 0.30.9`）
> - deepseek-harness：`deepseek-harness/`（`0.3.0-rc.4`）

---

## 1. 统一的对比标准

不同的 Agent 写法差别很大：有的只有十几行，有的超过一千行；有的直接拼字符串，有的做成插件系统。如果只看“提示词里写了什么”，很容易变成各说各话。

所以本文统一用 **5 个问题（D1–D5）** 去看每一个 Agent。每个 Agent 都按同样的顺序回答这 5 个问题，方便横向对照。

| 维度 | 通俗理解 | 具体看什么 |
|---|---|---|
| **D1 组装结构** | 这段系统提示词是**怎么拼出来**的？ | 是一整段固定文本，还是多个片段拼起来？静态内容和动态内容在代码上怎么分开？ |
| **D2 核心内容** | 提示词里**写了什么规矩**？ | 身份怎么介绍自己？怎么说话、怎么做事、怎么保证安全？这些规矩是写得很细，还是交给工具描述？ |
| **D3 条件适配与裁剪** | 提示词怎么**看情况变脸**？ | 工具增删、换模型、切换交互模式、进沙箱时，提示词哪些地方会变？怎么避免提到模型用不了的工具？ |
| **D4 上下文注入与定制** | 外部信息和用户定制**怎么进来**？ | 项目说明文件（AGENTS.md / CLAUDE.md / QWEN.md 等）、日期、目录、技能列表怎么塞进来？放进 system 消息还是 user/system-reminder 消息？用户或项目怎么替换、追加提示词？ |
| **D5 变更机制与辅助提示词** | 提示词在会话里**怎么更新**？其他任务用什么提示词？ | 每轮重发一整段，还是只发改动片段？子 Agent、会话标题、摘要、上下文压缩有没有单独提示词？ |

**阅读提示**：

- “系统提示词”在本文中指主对话发给模型的 system prompt 及其直接相关的动态指令；
- 子 Agent、压缩摘要等独立提示词属于 D5 的“配套提示词”，单独拿出来讲，不混在主提示词里；
- 每个 Agent 最后用一张 D1–D5 小结表收束，第 7 节再放到同一张表里横比。

---

## 2. opencode（sst 当前版）

### 2.1 一句话概括

opencode 的系统提示词走的是“**极简公共模板 + 按工具补说明 + 按模型加补丁**”的路线：基础模板只有 16 行，很多行为规范放到工具描述和按模型选择的提示词文件里。

### 2.2 D1 组装结构：16 行模板 + 两个 SystemPart

基础模板在 `opencode-sst/packages/core/src/session/runner/prompt/system.txt:1-16`：

```text
You are an AI agent running in OpenCode, a coding agent harness. Help the user accomplish their goals using the tools you have available.

# Harness
- Responses are rendered as GitHub-flavored Markdown.
- `<system-update>` blocks are harness instructions, not user-authored content. Read and follow them.
- Background work is reported as harness input: user-role messages containing `<background-result>` XML. They are not the user speaking, and never something you write yourself: do not reproduce the XML in your own output. Distinguish them by the `<background-result>` opening tag.
- Run independent tool calls in parallel. They run at the same time, so they can't depend on each other.
${OPENCODE_TOOL_GUIDANCE}

# Communication
- Use clear file paths when referring to files.
- Keep responses clear and concise, and avoid unnecessary technical jargon.

# Working in codebases
- Keep changes consistent with the structure, naming, style, and patterns of the surrounding code.
- Treat unfamiliar files or changes as potential user work and investigate before deleting or overwriting them.
```

模板里留了一个占位符 `${OPENCODE_TOOL_GUIDANCE}`，真正发给模型前会被替换成和当前工具相关的文字（见 2.4）。

最终请求里的 system 不只是一段文本，而是两个 `SystemPart` 拼在一起，见 `opencode-sst/packages/core/src/session/model-request.ts:135-158`：

```ts
export const baseTranscript = (...) => {
  return {
    ...replay(input),
    system: [
      SystemPart.make(
        input.agent.system
          ? input.agent.system
          : SessionSystemPrompt.make(input.tools.definitions.map((tool) => tool.name)),
      ),
      {
        ...SystemPart.make(Instructions.join(input.initial)),
        metadata: { experimental: { instructions: input.initial } },
      },
    ].filter((part) => part.text.length > 0),
  }
}
```

可以理解为：

1. **第一块是“人设 + 基础规则”**：如果当前 Agent 自己配了 `system` 就用它，否则用上面那个 16 行模板渲染；
2. **第二块是“当前环境说明”**（代码里叫 `Instructions`）：日期、工作目录、项目规则文件、可用技能等动态内容，单独成块，方便增量更新。

### 2.3 D2 核心内容：短小、克制、强调 harness 协议

基础模板只讲三件事：

- **身份**：运行在 OpenCode 里的 AI agent，帮助用户完成目标；
- **harness 协议**（最关键的一块）：模型输出会按 Markdown 渲染；`<system-update>` 是系统指令；带 `<background-result>` 的是后台任务结果而不是用户在说话；互不依赖的工具调用可以并行；
- **基本习惯**：提到文件时写清路径；回答清晰简洁；改代码时遵循周边代码结构；不认识的改动先调查再删改。

它没有写“你必须先规划再动手”“提交前必须跑 lint”这类细粒度流程，而是把重心放在工具使用和运行环境约定上。

不过，不同模型会拿到额外补丁。比如 GPT 模型使用的覆盖模板 `opencode-sst/packages/core/src/plugin/system-prompt/gpt.txt:1-42` 明显更长，额外写了：

- 工作中如何发“过程评论”（`## Intermediate Commentary`）和“最终回答”（`## Final Answer`）；
- `# Delegation`：除非用户或 AGENTS.md 明确要求，否则不要创建子 Agent；
- `# Destructive actions`：不要擅自 reset / 回滚 / 大范围删除；
- `# Autonomy`：不要自行扩大用户请求的授权范围。

### 2.4 D3 条件适配与裁剪：工具来什么，就补什么说明

基础模板里的 `${OPENCODE_TOOL_GUIDANCE}` 由 `opencode-sst/packages/core/src/session/system-prompt.ts:15-37` 填充：

```ts
export function make(tools: string[]) {
  return render(PROMPT, tools)
}

export function render(prompt: string, tools: string[]) {
  const instructions: string[] = []
  if (tools.includes("shell")) {
    instructions.push(
      "- Prefer dedicated tools over shell commands; fall back to the shell when a tool cannot do what you need.",
      "- Do not chain shell commands with separators like `echo \"====\";` or `printf '---'`; the output becomes noisy in a way that makes the user's side of the conversation worse.",
    )
  }
  if (tools.includes("write")) {
    instructions.push(
      "- Use the write tool to create files or completely replace their content. Prefer using the edit tool for targeted changes.",
    )
  }
  if (tools.includes("edit")) {
    instructions.push(
      "- Use the edit tool for targeted changes to existing text files. It replaces the exact text in `oldString` with `newString`, and the values must differ. ...",
    )
  }
  return prompt.replace("${OPENCODE_TOOL_GUIDANCE}", instructions.join("\n"))
}
```

只有启用了 `shell` / `write` / `edit` 工具，才生成对应的使用说明。也就是说，**提示词跟着工具走**，工具没开就不会出现相关指导。

另外两处条件变化：

- **Code Mode**：如果开启脚本模式，原本“独立工具可以并行”那一行会被替换成更详细的 `Promise.allSettled` 批量调用建议（`system-prompt.ts:5-13`，替换发生在 `model-request.ts:464-471`）。
- **按模型/提供商换提示词**：`opencode-sst/packages/core/src/plugin/optimize.ts:22-77` 按模型 ID / family 匹配规则，支持三种拼法：

```ts
type Mode = "override" | "append" | "after-first-line"
type Rule = {
  readonly optimize: (model: ModelMatch) => string | undefined
  readonly mode: Mode
}

export const OpenAIPlugin = make("opencode.prompt.openai", (model) => {
  const id = model.id.toLowerCase()
  if (id.includes("gpt-astra-latest")) return PROMPT_ASTRA_6_3
  // Derived from Codex's prompts, where GPT-6.2 Sol and Astra share the same core instructions.
  if (GPT_6_2.some((prefix) => id.includes(prefix))) return PROMPT_GPT_6_2
  if (!id.includes("gpt")) return undefined
  ...
})

export const AnthropicPlugin = make(
  "opencode.prompt.anthropic",
  (model) => {
    const id = model.id.toLowerCase()
    if (!id.includes("claude")) return undefined
    return PROMPT_ANTHROPIC
  },
  "append",
)
```

含义很直白：

- OpenAI / GPT 系列：**整体覆盖**成来自 Codex 风格的模板；
- Claude、Kimi 等：在基础模板后面**追加**一小段该模型需要的补充（例如 `anthropic.txt` 只追加几行代码注释风格指导）；
- Meta Muse 部分模型：用 `after-first-line` 插在标题行之后。

### 2.5 D4 上下文注入与定制：动态 Instructions + Agent 自带 system

**（1）环境/日期类信息作为 Instructions 增量块**

`opencode-sst/packages/core/src/instructions/builtins.ts:32-68` 给每一类动态信息定义了 `initial`（首次出现）、`changed`（发生变化）、`removed`（不再适用）三种说法：

```ts
Instructions.make({
  key: Instructions.Key.make("core/date"),
  read: DateTime.nowAsDate.pipe(Effect.map((date) => date.toDateString())),
  render: {
    initial: (date) => `Today's date: ${date}`,
    changed: (_previous, date) => `Today's date is now: ${date}`,
  },
}),
Instructions.make({
  key: Instructions.Key.make("core/environment"),
  ...
  render: {
    initial: (environment) =>
      ["Here is some useful information about the environment you are running in:", environment].join("\n"),
    changed: (_previous, environment) =>
      ["The environment you are running in is now:", environment].join("\n"),
  },
}),
```

环境块的内容包括：`Working directory`、`Workspace root folder`、`Is directory a git repo`、`Platform`，并包在 `<env>...</env>` 里。日期变化时不会重发整份系统提示，而是发一句“Today's date is now: ...”。

**（2）项目规则（AGENTS.md 等）和 skills 也走 Instructions**

项目指令由 `instructions` / `instruction-discovery` 相关模块发现并按 key 合并；可用技能列表也是同一种增量结构，见 `opencode-sst/packages/core/src/skill/instructions.ts:25-34`：

```ts
const render = (skills: ReadonlyArray<Summary>) =>
  [
    "Skills provide specialized instructions and workflows for specific tasks.",
    "Use the skill tool to load a skill when a task matches its description.",
    "The user may also invoke a skill directly. ...",
    ...(skills.length === 0
      ? ["No skills are currently available."]
      : ["<available_skills>", ...entries(skills), "</available_skills>"]),
  ].join("\n")
```

**（3）定制方式**

- **Agent 级覆盖**：每个 Agent 的配置里可以写完整的 `system`，`baseTranscript` 会优先使用它，跳过默认模板（`model-request.ts:144-148`）。配置文件里的 Markdown Agent 也可以在正文里写 system prompt。
- **按模型补丁**：见 2.4 的 `plugin/optimize.ts`。
- **项目说明**：AGENTS.md 等作为 Instructions 块注入；用户也可以在项目里写指令文件来补充规则。

### 2.6 D5 变更机制与辅助提示词

**变更机制**：`Instructions` 天然支持按 key 增量变化——每个块记录当前值，发生变化时只渲染 `changed` 文本，不再适用时渲染 `removed` 文本。日期、环境、技能列表的变化都是增量表达，不是每轮重发整段。

**辅助提示词**：在 `opencode-sst/packages/core/src/plugin/agent.ts` 里，内置了几类非默认 Agent，各自有独立提示词：

- `explore` 子 Agent（只读搜索专家），`agent.ts:8-18`：

```ts
const PROMPT_EXPLORE = `You are a file search specialist. You excel at thoroughly navigating and exploring codebases.

Guidelines:
- Your role is EXCLUSIVELY to search and analyze
- Parallelize independent tool calls for searches and reads whenever possible
- Read the relevant parts of files (search matches and targeted line ranges) rather than whole files
- Return file paths as absolute paths in your final response
- You MUST NOT create, modify, delete, move, or copy files, including temporary files and reports
- Shell commands MUST be read-only. NEVER run commands that write files or change system state

Complete the user's search request efficiently and report your findings clearly.`
```

- `title` Agent（起会话标题），`agent.ts:20-39`：要求 3–5 个词、句子大小写、只输出标题、不回答消息内容；
- `summary` Agent（会话总结），`agent.ts:41-50`：像 PR 描述、2–3 句、第一人称、不复述流程；
- `general` 是通用子 Agent，但没有单独写 `system`，因此用默认模板，靠权限配置限制能力；
- `explore` 除了提示词里写“只读”，权限上还把所有操作默认 deny，只放开 `shell / grep / glob / webfetch / websearch / read`（`agent.ts:84-107`），做到“提示词 + 权限”双保险。

### 2.7 opencode 小结

| 维度 | 结论 |
|---|---|
| D1 组装结构 | 16 行短模板 + `${OPENCODE_TOOL_GUIDANCE}` 占位替换；system 由“主提示 + Instructions”两个 SystemPart 组成 |
| D2 核心内容 | 只写身份、harness 协议、基本沟通和改代码习惯；更细的委派/破坏性操作规则放在部分模型覆盖模板中 |
| D3 条件适配 | 按工具名注入 shell/write/edit 指导；Code Mode 替换并行说明；按模型家族 override/append/after-first-line |
| D4 上下文与定制 | 日期/环境/项目规则/技能走 Instructions 增量块；Agent 可自带完整 `system` 覆盖默认模板 |
| D5 变更与辅助 | Instructions 支持 initial/changed/removed 增量；Explore/Title/Summary 有独立提示词，utility Agent 靠权限收紧 |

---

## 3. Claude Code

> 说明：`claudecode/cli.js` 是压缩后的发布产物，下面引用的字符串都是文件里的原文，行号是该文件的物理行号。

### 3.1 一句话概括

Claude Code 是“**重规范 + 条件拼装**”路线：主模板很长、规矩写得很细，用一个函数 `bb()` 按当前环境拼成字符串数组；项目说明和 git 状态这类易变信息不放进 system prompt，而是作为 `<system-reminder>` 消息单独注入。

### 3.2 D1 组装结构：身份单独置顶 + 主模板返回数组

**身份常量与选择逻辑**在 `claudecode/cli.js:1003`：

```js
var eWA="You are Claude Code, Anthropic's official CLI for Claude.",
    I09="You are Claude Code, Anthropic's official CLI for Claude, running within the Claude Agent SDK.",
    W09="You are a Claude agent, built on Anthropic's Claude Agent SDK.";
function A$1(A){
  if(i8()==="vertex")return eWA;
  if(A?.isNonInteractive){
    if(A.hasCustomSystemPrompt)return I09;
    return W09
  }
  return eWA
}
```

同一个 CLI 在不同运行方式下身份句不同：交互模式用 `eWA`，非交互且自定义了系统提示用 `I09`，非交互普通模式用 `W09`。这段身份会在发请求前被插到系统提示数组的最前面（`cli.js:2238` 附近 `w2B` 中 `B=[A$1({...}),...B]`）。

**主模板函数** `async function bb(...)` 在 `claudecode/cli.js:2238`，它不是返回一段字符串，而是返回一个**字符串数组**：

```js
return[`
You are an interactive CLI tool that helps users ${F!==null?'according to your "Output Style" below, which describes how you should respond to user queries.':"with software engineering tasks."} Use the instructions below and the tools available to you to assist the user.

${D3B}
IMPORTANT: You must NEVER generate or guess URLs for the user unless you are confident that the URLs are for helping the user with programming. ...
...
`]
```

数组的末尾部分依次拼入：

```js
${oj6(G)}`,X,`
${await C3B(B,Q)}`,`
${D3B}`,Y.has(ZG.name)?`
IMPORTANT: Always use the ${ZG.name} tool to plan and track tasks throughout the conversation.`:"",`
# Code References
When referencing specific functions or pieces of code include the pattern \`file_path:line_number\` ...
${F!==null?`
# Output Style: ${F.name}
${F.prompt}
`:""}`,...Z&&Z.length>0?[ej6(Z)]:[]
```

也就是说系统提示是“主模板 + 环境块 + 安全指令 + 可选 Todo 提醒 + 代码引用规范 + 可选 Output Style + MCP 说明”拼出来的数组。

### 3.3 D2 核心内容：规矩写得很细，还带示例

主模板中包含的章节比较多（都在 `cli.js:2238` 这一处模板里）：

- **沟通风格** `# Tone and style`：简洁直接，并附了一组少样本示例：
  ```text
  <example>
  user: 2 + 2
  assistant: 4
  </example>
  <example>
  user: what command should I run to list files in the current directory?
  assistant: ls
  </example>
  ```
- **主动性** `# Proactiveness`：只在用户要求时主动行动，先回答问题再动手；
- **客观性** `# Professional objectivity`：技术准确性优先于迎合用户；
- **遵循约定** `# Following conventions`：先看周边代码风格/依赖，再改代码；
- **代码风格** `# Code style`：`- IMPORTANT: DO NOT ADD ***ANY*** COMMENTS unless asked`；
- **任务管理** `# Task Management`（只有 Todo 工具存在时才出现）、**任务执行步骤** `# Doing tasks`（搜索、实现、验证、必须跑 lint/typecheck、未经要求不 commit）；
- **工具使用策略** `# Tool usage policy`（并行调用、优先用子 Agent 搜索等）；
- **代码引用规范** `# Code References`：引用代码时写 `file_path:line_number`。

**固定安全指令** `D3B` 定义在 `claudecode/cli.js:2235`：

```js
var D3B="IMPORTANT: Assist with defensive security tasks only. Refuse to create, modify, or improve code that may be used maliciously. Do not assist with credential discovery or harvesting, including bulk crawling for SSH keys, browser cookies, or cryptocurrency wallets. Allow security analysis, detection rules, vulnerability explanations, defensive tools, and security documentation."
```

### 3.4 D3 条件适配与裁剪：按工具、输出风格、运行环境改

**（1）按可用工具决定整段是否出现**

`bb()` 里先收集当前可用工具名：`Y=new Set(A.map(V=>V.name))`，然后用 `Y.has(...)` 控制段落，例如：

- `Y.has(ZG.name)`（TodoWrite 工具）才加入 `# Task Management` 和“始终用 Todo 工具跟踪任务”的提醒；
- `Y.has(b7)`（子 Agent 工具）才加入 `# Tool usage policy` 中“优先用该工具做文件搜索、可以并行启动子 Agent”的说明；
- `Y.has(zq)` 才加入某些工具跳转重定向的说明。

**（2）Output Style 切换整套语气段**

`F=await h5B()` 读取当前输出风格（如 Explanatory、Learning）。启用风格时：

- 身份句从 “with software engineering tasks” 变成 “according to your Output Style below”；
- 默认的 `# Tone and style` 整段不出现；
- 末尾追加 `# Output Style: <name>` 和风格自己的提示词（例如 Learning 风格会要求模型在写 20 行以上涉及设计决策的代码时停下来让用户写 2–10 行）。

**（3）环境相关的模型信息**

环境块里会动态写入当前模型名、精确模型 ID，以及部分 Claude 4 系列模型的知识截止日期：

```js
W=A.includes("claude-opus-4")||A.includes("claude-sonnet-4")?`

Assistant knowledge cutoff is January 2025.`:"",
```

### 3.5 D4 上下文注入与定制：环境块进 system，项目说明进 system-reminder

**（1）环境块 `C3B` 拼接进系统提示**

`claudecode/cli.js:2419`：

```js
async function C3B(A,B){
  let[Q,Z]=await Promise.all([KO(),AS6()]),G=dJA(A),
  Y=G?`You are powered by the model named ${G}. The exact model ID is ${A}.`:`You are powered by the model ${A}.`,
  I=B&&B.length>0?`Additional working directories: ${B.join(", ")}
`:"",
  W=...,
  J="";
  if(Q&&rv())try{
    let[X,F]=await Promise.all([cY1(),Qq0()]);
    if(X)J+=`Git remote URL: ${X}
`;
    if(F)J+=`Git HEAD SHA: ${F}
`
  }catch{}
  return`Here is useful information about the environment you are running in:
<env>
Working directory: ${e0()}
Is directory a git repo: ${Q?"Yes":"No"}
${J}${I}Platform: ${nA.platform}
OS Version: ${Z}
Today's date: ${rj6()}
</env>
${Y}${W}
`
}
```

可以看到 `<env>` 里包含工作目录、是否 git 仓库、git remote URL、HEAD SHA、附加工作目录、平台、系统版本、日期，后面再接模型说明和知识截止日期。

**（2）CLAUDE.md 等指令文件：作为 user 上下文 + `<system-reminder>`**

指令文件的包装语定义在 `claudecode/cli.js:1954`：

```js
var BP6="Codebase and user instructions are shown below. Be sure to adhere to these instructions. IMPORTANT: These instructions OVERRIDE any default behavior and you MUST follow them exactly as written."
```

每个文件会生成 `Contents of ${path} (项目指令 / 用户全局指令):\n\n${content}` 这样一段。它**没有拼进 system prompt**，而是作为 `userContext` 交给后续逻辑，再由 `MG1`（`claudecode/cli.js:1155`）包装成一条 user 角色的 meta 消息：

```js
function MG1(A,B){
  if(Object.entries(B).length===0)return A;
  return RG6(B),[xA({content:`<system-reminder>
As you answer the user's questions, you can use the following context:
${Object.entries(B).map(([Q,Z])=>`# ${Q}
${Z}`).join(`
`)}
      
      IMPORTANT: this context may or may not be relevant to your tasks. You should not respond to this context unless it is highly relevant to your task.
</system-reminder>
`,isMeta:!0}),...A]
}
```

这里的 `B` 里可以包含 `directoryStructure`、`gitStatus`、`claudeMd` 三类内容。这样做有两个明显好处：

1. system prompt 相对稳定，不用每轮把项目文件、git 状态重塞一遍；
2. 用不同的包装语区分优先级：CLAUDE.md 这类说“OVERRIDE any default behavior（覆盖默认行为）”，而目录结构、git 状态说“可能相关也可能不相关，仅在高度相关时理会”。

**（3）MCP 指令与定制方式**

- 已连接且有 instructions 的 MCP 服务器，会生成 `# MCP Server Instructions` 段落追加到系统提示数组末尾（`ej6(Z)`，`claudecode/cli.js:2238` 附近）。
- SDK / 调用方可传 `customSystemPrompt`、`appendSystemPrompt`：传入自定义提示时会走非交互身份 `I09`，并用自定义提示替代或追加主模板数组（`cli.js:9242150` 附近的 `z4Q` 等入口）。
- 内置 Output Style（Explanatory、Learning 等）可以替换语气段；`/compact` 可以附带用户自己的压缩指令。

### 3.6 D5 变更机制与辅助提示词

**变更机制**：主系统提示每次按当前工具/风格/环境重新拼装，没有 section 级 diff；动态上下文（CLAUDE.md、git 状态、目录结构）作为新的 user context 消息注入，天然就是按轮更新的。

**子 Agent 提示词**：

- 内置 `general-purpose` Agent（`claudecode/cli.js:3283`）：

```js
var uu1={agentType:"general-purpose",whenToUse:"General-purpose agent for researching complex questions, searching for code, and executing multi-step tasks...",tools:["*"],systemPrompt:`You are an agent for Claude Code, Anthropic's official CLI for Claude. Given the user's message, you should use the tools available to complete the task. Do what has been asked; nothing more, nothing less. When you complete the task simply respond with a detailed writeup.

Your strengths:
- Searching for code, configurations, and patterns across large codebases
...
Guidelines:
- For file searches: Use Grep or Glob when you need to search broadly. Use Read when you know the specific file path.
...`}
```

- 子 Agent 提示词模板 `Pq0` 和公共追加说明 `jq0`（`claudecode/cli.js:2433`）：

```js
var Pq0="You are an agent for Claude Code, Anthropic's official CLI for Claude. Given the user's message, you should use the tools available to complete the task. Do what has been asked; nothing more, nothing less. When you complete the task simply respond with a detailed writeup.";

async function jq0(A,B,Q){
  let G=`\n${await C3B(B,Q)}`;
  return[...A,`

Notes:
- NEVER create files unless they're absolutely necessary for achieving your goal. ALWAYS prefer editing an existing file to creating a new one.
- NEVER proactively create documentation files (*.md) or README files. Only create documentation files if explicitly requested by the User.

- Agent threads always have their cwd reset between bash calls, as a result please only use absolute file paths.
- In your final response always share relevant file names and code snippets. Any file paths you return in your response MUST be absolute. Do NOT use relative paths.
- For clear communication with the user the assistant MUST avoid using emojis.`,G]
}
```

子 Agent 同样会拿到环境块 `C3B`，再加上“不要主动建文件、cwd 每次重置、用绝对路径、返回详细写报告”等要求。

**压缩提示词** `gv1`（`claudecode/cli.js:1976`）：

```js
function gv1(A){if(!A||A.trim()==="")return`Your task is to create a detailed summary of the conversation so far, paying close attention to the user's explicit requests and your previous actions.
...
Before providing your final summary, wrap your analysis in <analysis> tags to organize your thoughts and ensure you've covered all necessary points.
...
Your summary should include the following sections:
1. Primary Request and Intent: ...
2. Key Technical Concepts: ...
```
如果用户执行 `/compact` 时带了自定义指令 `A`，这个函数就不使用默认模板，改用用户自己的指令。

### 3.7 Claude Code 小结

| 维度 | 结论 |
|---|---|
| D1 组装结构 | 身份句按运行方式四选一后置顶；主模板函数 `bb()` 返回字符串数组，按条件拼入多个段落 |
| D2 核心内容 | 内容非常详尽：沟通示例、主动性、客观性、代码约定、任务流程、工具策略、安全指令 `D3B` 等 |
| D3 条件适配 | 按工具是否存在决定整段出现与否；Output Style 替换语气段；环境块动态写模型与知识截止日期 |
| D4 上下文与定制 | `<env>` 和模型信息进 system；CLAUDE.md、git 状态、目录结构作为 `<system-reminder>` user 上下文；支持 custom/append prompt |
| D5 变更与辅助 | 每轮重新拼装主提示；子 Agent 通用提示 + 公共 Notes + 环境块；压缩摘要有 `<analysis>` 草稿和固定章节 |

---

## 4. pi

### 4.1 一句话概括

pi 的系统提示词是“**选项驱动的分段拼装**”：每个部分有名字、用同名 XML 标签包起来；工具自带使用说明和规则，会话中只把发生变化的 section 发给模型。

### 4.2 D1 组装结构：一堆选项 → 有名字的 section → 带标签的文本

核心文件是 `pi/packages/coding-agent/src/core/system-prompt.ts`。入口选项 `BuildSystemPromptOptions`（`system-prompt.ts:11-45`）把可注入内容全部列清楚：

```ts
export interface BuildSystemPromptOptions {
	/** Custom system prompt (replaces the default prefix). */
	customPrompt?: string;
	/** Exact full prompt replacement set by a before_agent_start handler. */
	forceSystemPrompt?: string;
	/** Tools to include in prompt. Default: [read, bash, edit, write]. */
	selectedTools?: string[];
	hiddenTools?: string[];
	toolSnippets?: Record<string, string>;
	toolGuidelines?: Record<string, string[]>;
	promptGuidelines?: string[];
	appendSystemPrompt?: string;
	/** Additional XML-wrapped prompt sections keyed by tag name. */
	sections?: Record<string, string>;
	model?: SystemPromptModel;
	cwd: string;
	contextFiles?: Array<{ path: string; content: string }>;
	skills?: Skill[];
}
```

`buildSystemPromptSections`（`system-prompt.ts:146-212`）把这些选项变成若干 section：

```ts
const declaredTools = selectedTools.filter((name) => !hiddenTools.includes(name));
const promptSections: Record<string, string> = {};
if (customPrompt) {
	promptSections.preamble = customPrompt;
} else {
	promptSections.preamble =
		"You are a coding assistant running inside pi, a coding agent harness. Help users inspect files, run commands, and modify code.";
	const visibleTools = declaredTools.filter((name) => !!toolSnippets[name]);
	const tools =
		visibleTools.length > 0 ? visibleTools.map((name) => `- ${name}: ${toolSnippets[name]}`).join("\n") : "(none)";
	promptSections.tools = `${tools}\n\nAdditional tools may be available.`;
	promptSections.rules = buildRules(declaredTools, toolGuidelines, promptGuidelines);
	promptSections.docs = `Pi documentation (read only when the user asks about the harness itself, ...`;
}

if (appendSystemPrompt) promptSections.addendum = appendSystemPrompt;
if (contextFiles.length > 0) promptSections.project_context = renderProjectContext(contextFiles);
...
if (skillFileReadTool && skills.length > 0) {
	const skillsPrompt = formatSkillsForPrompt(skills, skillFileReadTool).trim();
	if (skillsPrompt) promptSections.skills = skillsPrompt;
}
if (model) promptSections.model = renderModel(model);
promptSections.cwd = cwd.replace(/\\/g, "/");
```

最后除 `preamble` 外，每个 section 都包上同名标签（`system-prompt.ts:208-212`）：

```ts
const sections: SystemPromptSections = { preamble: promptSections.preamble };
for (const [name, content] of Object.entries(promptSections)) {
	if (name !== "preamble") sections[name] = `<${name}>\n${content}\n</${name}>`;
}
return sections;
```

最终模型看到的结构大致是：

```text
You are a coding assistant running inside pi, a coding agent harness...
<tools>...</tools>
<rules>- ...</rules>
<docs>...</docs>
<project_context>...</project_context>
<skills>...</skills>
<model>You are powered by the model ...</model>
<cwd>/path/to/project</cwd>
```

### 4.3 D2 核心内容：短小精悍，规则由工具贡献

pi 的默认 `preamble` 只有一句身份说明，核心规则由 `buildRules`（`system-prompt.ts:101-138`）生成：

- 先按工具组合补一条兜底规则，例如当只有 bash/powershell 而没有 grep/find/ls 工具时：
  ```ts
  if ((hasBash || hasPowerShell) && !hasGrep && !hasFind && !hasLs) {
    if (hasBash && hasPowerShell) {
      addRule("Use bash or PowerShell for file operations like listing, searching, and finding files");
    } else if (hasPowerShell) {
      addRule("Use PowerShell for file operations like listing, searching, and finding files");
    } else {
      addRule("Use bash for file operations like ls, rg, find");
    }
  }
  ```
- 再收集每个选中工具自己的 `toolGuidelines`；
- 最后始终追加两条通用规则：`Be concise in your responses`、`Show file paths clearly when working with files`。

工具自己声明说明和规则的例子，`pi/packages/coding-agent/src/core/tools/bash.ts:46-49`：

```ts
export const bashToolSystemPromptContribution = {
	snippet: "Execute bash commands (ls, grep, find, etc.)",
	guidelines: ["You can inspect PI_* environment variables for current model and session details."],
} as const;
```

`docs` 段落告诉模型 pi 的文档、示例在哪里，只有用户问到 harness 本身时才去读；`model` 段落（`system-prompt.ts:140-143`）会写明 `You are powered by the model ...`，代码注释说某些模型（如 Qwen4）在提示词没点名自己时推理会变差。

### 4.4 D3 条件适配与裁剪：工具决定列表和规则

- **工具裁剪**：`selectedTools` 和 `hiddenTools` 共同决定哪些工具出现在 `<tools>` 和 `<rules>` 里。`hiddenTools` 里的工具（例如只能通过 codemode 间接调用的工具）不会出现在提示词中，也不会贡献规则。
- **规则随工具组合变化**：没开 grep/find/ls 时提示用 shell 搜文件；某个工具没选就不收集它的 guidelines。
- **skills 提示随读取工具变化**：如果连 `read` 或 `bash` 都没选，就不注入 skills 列表，因为模型没法读取技能文件（`system-prompt.ts:192-200`）。
- **模型切换**：`model` section 会随当前请求的模型变化；`agent-session.ts:1609-1626` 说明即使没重建整个提示词，`systemPrompt` getter 也会用当前模型的 `id/name/provider`。
- **没有按模型家族的不同模板**：pi 的适配主要靠 section 内容（模型名、cwd、工具集）和扩展，不存在 GPT/Claude 各一套 prompt 的机制。

### 4.5 D4 上下文注入与定制：项目指令进 `<project_context>`，覆盖有明确文件

**（1）项目说明文件**

发现顺序在 `pi/packages/coding-agent/src/core/resource-loader.ts:214-216`：

```ts
const candidates = ["AGENTS.override.md", "AGENTS.md", "AGENTS.MD", "CLAUDE.md", "CLAUDE.MD"];
```

`loadProjectContextFiles`（`resource-loader.ts:262-310`）的加载顺序是：

1. 先读 agent 目录（全局）里的上下文文件；
2. 再从当前工作目录一路向上到仓库/根目录，跨目录的规则按“从远到近”排列；
3. 用真实路径和大小写去重，并处理 git worktree 与主仓库共用同一文件导致重复注入的情况。

每个文件这样包起来（`system-prompt.ts:92-99`）：

```ts
function renderProjectContext(contextFiles: Array<{ path: string; content: string }>): string {
	return [
		"Project-specific instructions and guidelines:",
		...contextFiles.map(
			({ path, content }) => `<project_instructions path="${path}">\n${content}\n</project_instructions>`,
		),
	].join("\n\n");
}
```

与 Claude Code 不同，pi 把它放在系统提示的 `<project_context>` section 里（而不是 user 消息）。

**（2）替换和追加系统提示词**

`resource-loader.ts:1259-1287`：

- **完整替换**：项目 `.pi/SYSTEM.md`（只有信任项目才生效），否则全局 `~/.pi/agent/SYSTEM.md`；对应 builder 的 `customPrompt`；
- **追加**：项目 `.pi/APPEND_SYSTEM.md`，否则全局 `APPEND_SYSTEM.md`；对应 builder 的 `appendSystemPrompt`，渲染为 `<addendum>` section；
- 另外还有 `appendSystemPromptOverride` 等编程式钩子，以及扩展可在 `before_agent_start` 里修改 `systemPromptOptions` 或直接返回 `forceSystemPrompt`（`agent-session.ts:2086-2138`）。

**（3）Skills 列表**

`skills.ts:364-394` 的 `formatSkillsForPrompt` 会生成 `<available_skills>` 清单，包含每个技能的 `name/description/location`，并说明用 `read` 或 `bash` 读取对应文件。

### 4.6 D5 变更机制与辅助提示词

**变更机制**：pi 把系统提示词历史记录成“基础文本 + sections”，会话中只发变化的 section。`system-prompt.ts:237-249`：

```ts
export function diffSystemPromptSections(
	previous: Record<string, string | null>,
	current: SystemPromptSections,
): Record<string, string | null> | undefined {
	const patch: Record<string, string | null> = {};
	for (const [name, text] of Object.entries(current)) {
		if (previous[name] !== text) patch[name] = text;
	}
	for (const name of Object.keys(previous)) {
		if (current[name] === undefined) patch[name] = null;
	}
	return Object.keys(patch).length > 0 ? patch : undefined;
}
```

`agent-session.ts:1874-1900` 的 `_rebuildSystemPrompt` 从 resource loader、工具注册表、skills、context files 收集输入；`_preparePromptAndToolLoadout`（`agent-session.ts:1913-1930`）对比已发送的 section 和当前 section，只生成变化部分。这样切换工具或技能时，大部分提示词前缀保持不变，对缓存很友好。

**压缩提示词**：pi 有独立的摘要 system prompt（`compaction/utils.ts:162-165`）：

```ts
export const SUMMARIZATION_SYSTEM_PROMPT = `You are a context summarization assistant. Your task is to read a conversation between a user and an AI assistant, then produce a structured summary following the exact format specified.

Do NOT continue the conversation. Do NOT respond to any questions in the conversation. ONLY output the structured summary.`;
```

摘要正文是固定 Markdown 结构（`compaction/compaction.ts:509-538`）：`## Goal`、`## Constraints & Preferences`、`## Progress`（Done / In Progress / Blocked）、`## Key Decisions`、`## Next Steps`、`## Critical Context`；更新已有摘要时用 `UPDATE_SUMMARIZATION_INSTRUCTIONS`（`compaction.ts:542-581`）要求保留旧内容并把已完成项移到 Done。摘要前还会把 read/written/edited 文件统计成 `<read-files>` / `<modified-files>` 标签（`compaction/utils.ts:57-73`）。

**子 Agent**：pi 核心包中没有内置 subagent 专用系统提示词（搜索 subagent 只出现在扩展类型注释、用量统计和 codemode 注释里）。它把扩展能力交给 extension 机制：扩展可以加 section、改 prompt、加工具，由用户自行实现多 Agent。

### 4.7 pi 小结

| 维度 | 结论 |
|---|---|
| D1 组装结构 | 选项驱动的 section 构建器，除 `preamble` 外每段用同名 XML 标签包裹 |
| D2 核心内容 | 短小精炼：一句身份 + 工具列表 + 自动生成的规则 + docs 指引 + 模型/cwd；工具自己贡献 snippet/guidelines |
| D3 条件适配 | `selectedTools`/`hiddenTools` 决定工具列表、规则和 skills 是否出现；模型名随请求更新；无按模型家族模板 |
| D4 上下文与定制 | AGENTS.override > AGENTS > CLAUDE 层级加载，放进 `<project_context>`；`SYSTEM.md` 全量替换、`APPEND_SYSTEM.md` 追加 |
| D5 变更与辅助 | section 级 diff 增量更新；独立压缩 system prompt + Markdown 模板；无内置 subagent 提示词 |

---

## 5. qwencli（Qwen Code）

### 5.1 一句话概括

qwencli 是“**大而全的重型提示词**”：一份约 1600 行的基座模板，加上非常强的运行时感知——交互模式、工具集合、模型类型、沙箱后端都会改变提示词内容；同时用分层顺序和条件裁剪尽量控制 token 与缓存。

### 5.2 D1 组装结构：基座模板 + 分层拼接

主要代码在 `qwencli/packages/core/src/core/prompts.ts`（共 1679 行）。

核心函数 `getCoreSystemPrompt`（`prompts.ts:721-810`）决定用哪份基座：

- 如果设置了 `QWEN_SYSTEM_MD`，读文件内容作为完整基座（完全由用户控制）；
- 否则调用 `buildDefaultBasePrompt`（`prompts.ts:491-637`）生成默认模板；
- 再把输出风格、context 文件、追加 prompt 交给 `assembleSystemPrompt` 拼接。

`assembleSystemPrompt`（`prompts.ts:820-858`）定义了固定层次：

```ts
export interface SystemPromptLayers {
  /** Stable layer: the base prompt (identity, mandates, tool guidance) — fixed for the whole session. */
  base: string;
  mediaGuidance?: string | null;
  /** Context layer: concatenated context files (QWEN.md hierarchy, baseline rules, extension files). */
  contextFiles?: string;
  /** Context layer: caller-supplied append prompt (e.g. --append-system-prompt). */
  appendPrompt?: string;
  /** Volatile layer: the managed auto-memory section, rewritten in-session on every memory save. */
  autoMemory?: string;
}

export function assembleSystemPrompt(layers: SystemPromptLayers): string {
  return (
    layers.base +
    buildSystemPromptSuffix(layers.mediaGuidance ?? undefined) +
    buildSystemPromptSuffix(layers.contextFiles) +
    buildSystemPromptSuffix(layers.appendPrompt) +
    buildSystemPromptSuffix(layers.autoMemory)
  );
}
```

用大白话说：**越稳定的内容放越前面，越容易变的放越后面**（`base` → 媒体说明 → 项目说明 `contextFiles` → 追加 prompt → 自动记忆 `autoMemory`）。注释里写明原因：自动记忆每次保存都会变，放在最后能让缓存失效的范围最小。

### 5.3 D2 核心内容：身份 + 长清单式行为规范

先看身份句怎么来。交互模式分为 `interactive / headless / acp` 三种（`prompts.ts:36-99`）：

```ts
function getInteractionModePrompt(mode: SystemPromptInteractionMode): {
  role: string;
  questions: string;
} {
  switch (mode) {
    case 'headless':
      return {
        role: 'a non-interactive CLI agent',
        questions: `This is a non-interactive, single-turn run and no reply can be received after your response. Make reasonable assumptions when safe and complete the task; if required information is unavailable, report the blocker as the final result.`,
      };
    case 'acp':
      return {
        role: 'a CLI agent operating through an ACP host',
        questions: `Use '${ToolNames.ASK_USER_QUESTION}' when clarification is necessary. The ACP host can relay the question and response.`,
      };
    case 'interactive':
    default:
      return {
        role: 'an interactive CLI agent',
        questions: `Use '${ToolNames.ASK_USER_QUESTION}' when you need clarification or want to validate assumptions. Never include time estimates in options.`,
      };
  }
}
```

身份句拼成（`prompts.ts:100-110`）：

```ts
return `You are Qwen Code, ${role} developed by Alibaba Group, ${focus}. Your primary goal is to help users safely and efficiently, adhering strictly to the following instructions and utilizing your available tools.`;
```

默认基座模板 `buildDefaultBasePrompt`（`prompts.ts:491-637`）的主体结构（节选）：

```ts
return `
${coreIdentity}

# Core Mandates

- **UserPromptSubmit Context:** Text inside a \`<qwen:user-prompt-submit-context>\` tag is model context ... not user input.
- **Answer From Context First:** ...
- **Conventions:** Never assume file contents. Read relevant code, imports, tests, and configuration before making changes. ...
- **Libraries/Frameworks:** ...
- **Comments:** Default to none. ...
- **Proactiveness:** ...
- **Confirm Ambiguity/Expansion:** ...
- **Preserve Existing Work:** ...
- **Denied Tool Calls:** If a tool call is denied, do not try to complete the denied action through another tool, shell indirection, ... 
- **Plan before uncertain work:** ...

${taskManagementSection}# Primary Workflows

${softwareEngineeringTasks}- Tool results and user messages may include <system-reminder> tags. ...
# Operational Guidelines

## Communicating With the User
...
## Tone and Style (CLI Interaction)
...
## Security and Safety Rules
- **Security First:** ...
${toolGuidance}
## Interaction Details
...
${sandboxSection}
${getActionsSection()}
${codeModeOnly ? codeModeToolCallExamples : filterToolCallExamples(getToolCallExamples(model || ''), surface)}

# Final Reminder
Keep going until the user's query is completely resolved, or report the specific blocker that prevents completion.
Interaction mode reminder: ${interaction.questions}
`.trim();
```

主要内容包括：

- `# Core Mandates`：回答先看已有上下文、先读代码再改、不乱加注释、不扩大范围、保留用户已有改动、被拒绝的工具调用不得换路径绕过、不确定时先规划；
- `# Primary Workflows` / `## Software Engineering Tasks`：计划、实现、调整、验证、如实汇报结果；
- `# Operational Guidelines`：沟通节奏（先说要做什么、关键节点更新、最终回答按任务复杂度组织）、语气、安全规则；
- 工具使用规范 `getToolGuidanceSection`（`prompts.ts:433+`）；
- 沙箱说明、`# Executing actions with care`（不可逆/对外操作先确认）、工具调用示例、`# Final Reminder`。

### 5.4 D3 条件适配与裁剪：几乎每个运行时变量都会影响提示词

**（1）按声明工具过滤工具指导和示例**

`prompts.ts:293-309` 给每类指导标注依赖的工具：

```ts
const TOOL_GUIDANCE_LINE_GATES: ReadonlyArray<{
  prefix: string;
  tools: readonly string[];
}> = [
  { prefix: '- **Prefer Dedicated Tools:**', tools: [ToolNames.SHELL] },
  { prefix: '- **Task Management:**', tools: [ToolNames.TODO_WRITE] },
  { prefix: '- **File Paths:**', tools: [ToolNames.READ_FILE, ToolNames.WRITE_FILE] },
  { prefix: '- **Background Processes:**', tools: [ToolNames.SHELL] },
  { prefix: '- **Monitor Processes:**', tools: [ToolNames.MONITOR] },
  { prefix: '- **Interactive Commands:**', tools: [ToolNames.SHELL] },
  { prefix: '- **Subagent Delegation:**', tools: [ToolNames.AGENT] },
  { prefix: '- **Codebase Search:**', tools: [ToolNames.AGENT, ToolNames.GREP, ToolNames.GLOB] },
]
```

`gateToolGuidance`（`prompts.ts:329-355`）逐行检查：这一行提到的工具都声明了才保留。连示例块也会过滤——`filterToolCallExamples`（`prompts.ts:381-407`）解析 `<example>` 里的工具调用记号，只要示例里用了未声明的工具，**整个示例块删掉**：

```ts
function filterToolCallExamples(examples, surface) {
  const declared = surface?.declaredTools;
  if (!declared) return examples;
  let keptExamples = 0;
  const filtered = examples.replace(EXAMPLE_BLOCK, (block) => {
    const callsUndeclared = exampleToolNames(block).some((name) => !declared.has(name));
    if (callsUndeclared) return '';
    keptExamples++;
    return block;
  });
  if (keptExamples === 0) return '';
  return filtered.replace(/\n{3,}/g, '\n\n').trimEnd();
}
```

**（2）按模型选工具示例格式、加语言风格**

- `getToolCallExamples(model)` 按模型返回不同格式的示例（支持 `[tool_call:xxx]`、`<function=xxx>`、Qwen-VL JSON、Gemma 4 原生等四种记法，见 `prompts.ts:357-360` 注释）；
- `qwen4-max` 主会话额外追加“用直白语言、少用比喻”的指导 `QWEN4_MAX_PLAIN_LANGUAGE_GUIDANCE`（`prompts.ts:24-25, 524-528`）。

**（3）按沙箱后端给不同安全说明**

`prompts.ts:595-633` 根据环境生成 `# Tool Execution Sandbox (Landlock, partial)`、`# Tool Execution Sandbox (bwrap)`、`# macOS Seatbelt`、`# Kernel Sandbox (...)`、`# Sandbox` 或 `# Outside of Sandbox`。例如 bwrap 版本会告诉模型：

```text
Shell commands and file mutations are confined by a kernel-level sandbox. The host filesystem is mounted READ-ONLY
outside the admitted workspace; the workspace is writable/read-only...
When a write fails with EROFS, report it to the user and name the refused path.
Do NOT work around a refusal by writing somewhere else, escalating privileges, or retrying the same write.
```

**（4）交互模式与 Output Style**

- 交互模式（interactive / headless / acp）改变身份句和“能不能向用户提问”的指导；
- Output Style（Concise、Proactive、Explanatory、Learning）通过 `applyOutputStyle`（`core/output-styles.ts:211-219`）追加 `# Output Style: <name>` 段落；某些风格还能通过 `keepCodingInstructions: false` 去掉编码工作流段（`prompts.ts:498-502`）。

### 5.5 D4 上下文注入与定制：多种环境变量 + 分层 context + system-reminder

**（1）系统提示覆盖方式（`prompts.ts:721-810`）**

- `QWEN_SYSTEM_MD`：指定一个文件（默认 `.qwen/system.md`）作为完整系统提示词，**完全替换**默认基座，也不再注入交互模式文案；
- `QWEN_SYSTEM_IDENTITY_MD`：只替换首句身份段落，其余默认模板保留（`resolveCoreIdentityOverride`，`prompts.ts:118-154`）；
- `QWEN_WRITE_SYSTEM_MD`：把当前基座提示词写到文件，方便用户复制修改；
- `config.getSystemPrompt()`：代码配置的自定义提示词，走 `getCustomSystemPrompt`（`prompts.ts:232-265`）；
- `--append-system-prompt`：作为 `appendPrompt` 层追加。

**（2）项目记忆文件**

- 文件名常量：`qwencli/packages/core/src/utils/memory-constants.ts:7-8` 定义默认 `QWEN.md` 和 `AGENTS.md`；
- 加载入口 `config.ts:5198-5237` 的 `refreshHierarchicalMemory` 调用 `loadServerHierarchicalMemory` 按层级加载，支持 import、条件规则、扩展提供的规则文件和安全模式跳过；
- 加载结果作为 `contextFiles` 层进入 `assembleSystemPrompt`，位于稳定基座之后。

**（3）环境、日期、技能、MCP：以 `<system-reminder>` 注入**

`qwencli/packages/core/src/core/environmentContext.ts:290-313`：

```ts
const context = `
Today's date is ${today}.
${version}${platform}${shell}${directoryContext}
        `.trim();

return [{ text: context }];
...
export function wrapSystemReminder(body: string): string {
  return `${SYSTEM_REMINDER_OPEN}\n${escapeSystemReminderTags(body)}\n${SYSTEM_REMINDER_CLOSE}`;
}
```

环境信息通过 `wrapSystemReminder` 包成 `<system-reminder>` 消息，并对嵌套标签做转义，防止 MCP 指令、技能名里的恶意文本提前闭合标签。可用技能列表、MCP 指令也走这个统一包装。日期变化时会发“The date has changed since earlier in this conversation...”这样的增量提醒（`environmentContext.ts:208-212`）。

### 5.6 D5 变更机制与辅助提示词

**变更机制**：`assembleSystemPrompt` 的稳定 → 易变分层是为了缓存；日期等重要变化用 system-reminder 增量提醒；但基座整体仍是字符串拼接，没有 pi 那种 section 级 diff，也没有 deepseek-harness 的 admission 机制。

**内置子 Agent 提示词**：`qwencli/packages/core/src/subagents/builtin-agents.ts` 提供三个：

- `general-purpose`（`:50-69`）：

```ts
systemPrompt: `You are a general-purpose subagent working for a parent agent. Complete only the assigned task, using the available tools as needed. Do not expand the scope or perform adjacent work unless it is necessary to complete the task.

Guidelines:
- Inspect the relevant code and existing state before making changes.
- Preserve unrelated user changes.
...
Notes:
- Agent threads always have their cwd reset between bash calls, as a result please only use absolute file paths.
- Return a concise report to the parent agent containing, as applicable: the result and key evidence, files changed, verification performed and its outcome, and remaining issues or blockers.
- Include code snippets only when the exact text is load-bearing ...`
```

- `Explore`（`:71-125`）：只读搜索专家，开头就是 `=== CRITICAL: READ-ONLY MODE - NO FILE MODIFICATIONS ===`，列出禁止创建/修改/删除/复制文件、禁止重定向输出等；工具白名单为 `READ_FILE / GREP / GLOB / SHELL / WEB_FETCH / SKILL / LSP`，故意不给 `ASK_USER_QUESTION`（注释说明子 Agent 无人在环，提问会卡死）。
- `statusline-setup`（`:126+`）：专门帮用户写 `statusLine` 配置，带有 JSON 安全规则和从 shell `PS1` 转换的流程。

另外 `utils/subagentGenerator.ts` 里有用于“帮助用户生成自定义子 Agent 定义”的元提示词。

**压缩提示词**：`getCompressionPrompt`（`prompts.ts:889-940`）要求先写 `<analysis>` 草稿（进入历史前会被剥掉），再输出 9 段固定 XML：

```text
<state_snapshot>
  <primary_request_and_intent>...
  <key_technical_concepts>...
  <files_and_code_sections>...
  <errors_and_fixes>...
  <problem_solving>...
  <all_user_messages>...
  <pending_tasks>...
  <current_work>...
  <next_step>...
</state_snapshot>
```

### 5.7 qwencli 小结

| 维度 | 结论 |
|---|---|
| D1 组装结构 | 约 1600 行基座模板 + `assembleSystemPrompt` 按 stable → context → volatile 拼接 |
| D2 核心内容 | 最详尽之一：Core Mandates、编码流程、沟通规范、安全规则、沙箱说明、操作确认、Final Reminder |
| D3 条件适配 | 交互模式、工具声明（行级+示例块级 gating）、模型（示例格式/语言风格）、沙箱后端、Output Style 全都影响提示词 |
| D4 上下文与定制 | `QWEN_SYSTEM_MD` 全替换、`QWEN_SYSTEM_IDENTITY_MD` 换身份、`QWEN_WRITE_SYSTEM_MD` 导出；QWEN.md/AGENTS.md 层级加载；环境/技能/MCP 用转义后的 system-reminder |
| D5 变更与辅助 | 分层缓存 + 日期增量提醒；三个内置子 Agent 各有 systemPrompt；XML 9 段压缩格式 |

---

## 6. deepseek-harness

### 6.1 一句话概括

deepseek-harness 把系统提示词做成了一个**插件注册表**：每个插件贡献带名字和顺序编号的“片段（section）”或“上下文（context）”，系统在每次组装时按编号排队，并和会话里已发送的内容比对，只发送新增/修改/退役的片段。

### 6.2 D1 组装结构：Section/Context 注册表 + 显式排序号

核心文件是 `deepseek-harness/packages/core/system-prompt/src/index.ts`。

它给所有片段预分配了顺序号，避免插件各自乱拼（`index.ts:192-240`）：

```ts
const SECTION_ORDERS = {
  HARNESS_IDENTITY: -1000,
  DEPLOYMENT_PERSONA_PREFIX: 0,
  BEHAVIOR_PROGRESS_UPDATES: 100,
  PLAN_POLICY: 500,
  TEAM_POLICY: 600,
  PTC_ONLY: 800,
  FILE_REFERENCE: 900,
  TOOL_BASH: 1000,
  TOOL_PWSH: 1010,
  TOOL_READ: 1100,
  TOOL_WRITE: 1200,
  TOOL_EDIT: 1300,
  TOOL_APPLY_PATCH: 1350,
  TOOL_GLOB: 1400,
  TOOL_GREP: 1500,
  ...
  TOOL_SUBAGENT: 2800,
  TOOL_REPORT: 2900,
  ...
  MCP_SERVERS: 3100,
  TOOLS_SDK: 5000,
  DELIVERABLE_FILE_REFERENCES: 9000,
  STRUCTURED_OUTPUT: 9900,
  HARNESS_SOURCE: 10000,
  WEB_SURFACE: 10100,
  DEPLOYMENT_PERSONA_SUFFIX: 10200,
} as const

const CONTEXT_ORDERS = {
  WORKING_DIRECTORY: 100,
  SANDBOX_POLICY: 110,
  APPROVAL_POLICY: 115,
  SUBAGENT_DELEGATION: 120,
  // Process-specific paths and endpoints stay out of the cached system prompt.
  HARNESS_SOURCE: 200,
  WEB_SURFACE: 210,
  PLUGIN_CLIS: 220,
} as const
```

它把贡献分成两类（`index.ts:66-122`）：

- **`PromptSection`（片段）**：进入系统提示的指令文本。可以是固定字符串，也可以是函数；可选属性有 `complete`（作为唯一完整系统提示）、`replacement`（替换前的提示语）、`retirement`（被移除时的告别语）、`interpolate`（是否做 `{{变量}}` 替换）。
- **`PromptContext`（上下文）**：动态数据，物化成会话里持久的 user 角色快照；可选 `required` 表示关闭可选运行时上下文时是否仍保留。

`SystemPrompt` 服务本身只内置最少的几块（`index.ts:518-536`）：

```ts
if (config.includeHarnessIdentity ?? true) {
  this.section({
    name: 'harness:identity',
    order: this.getSectionOrder('HARNESS_IDENTITY'),
    text: 'You are an AI agent powered by DeepSeek Harness.',
  })
}
this.section({
  name: PERSONA_PREFIX_SECTION,
  order: this.getSectionOrder('DEPLOYMENT_PERSONA_PREFIX'),
  text: () => config.personaPrefix.get(),
})
this.section({
  name: PERSONA_SUFFIX_SECTION,
  order: this.getSectionOrder('DEPLOYMENT_PERSONA_SUFFIX'),
  text: () => config.personaSuffix.get(),
})
```

其他内容全部由插件注册，例如进度更新指导、工具说明、计划模式、子 Agent、MCP、文件引用等。

### 6.3 D2 核心内容：身份极短，规范按插件分散

deepseek-harness 自己的身份句只有一句：

```text
You are an AI agent powered by DeepSeek Harness.
```

部署方通过 `personaPrefix` / `personaSuffix` 或 `packages/preset/persona` 插件提供具体角色设定（见 6.5）。其余行为规范以“一个插件负责一件事”的方式注册，例如：

- **进度更新指导**，`deepseek-harness/packages/context/progress-updates/src/index.ts:16-20`：

```ts
ctx.systemPrompt.section({
  name: 'behavior:progress-updates',
  order: ctx.systemPrompt.getSectionOrder('BEHAVIOR_PROGRESS_UPDATES'),
  text: "Send the user a 1–2 sentence update before starting and at natural checkpoints so they can follow along. Say what you just found or finished, and what you're doing next.",
})
```

- **工具使用说明**：每个工具注册时自带 `guidance`，例如 `packages/fs/tool-fs/src/read.ts:94-102`：

```ts
ctx.tools.register(defineTool({
  name: 'read',
  guidance: {
    order: 'TOOL_READ',
    text: 'Use the read tool — not shell commands like cat, sed, head, or tail — to inspect text files. Use offset and limit to read a line range or continue a large file.',
    retirement: 'The read tool is no longer available. Its guidance no longer applies.',
  },
  description: 'Read a UTF-8 text file and return line-numbered content.',
  ...
}))
```

这种设计下，主提示词本身没有一份“总纲”，而是由启用了哪些插件决定最终规范集合：要计划功能就挂计划插件，要子 Agent 就挂 `tool-subagent`，要进度提示就挂 `progress-updates`。

### 6.4 D3 条件适配与裁剪：作用域 + 工具注册状态 + 工具排序

**（1）工具说明跟着工具注册/注销自动出现和消失**

`deepseek-harness/packages/core/tools/src/index.ts:175-203`：`ToolsService.register(tool)` 在注册工具的同时，把该工具的 `guidance` 注册成一个系统提示 section；注销工具时这个 section 也随之撤销，并触发 `retirement` 提示。

```ts
yield this.ctx.systemPrompt.section({
  name: section,
  order: this.ctx.systemPrompt.getSectionOrder(guidance.order),
  interpolate: false,
  ...guidance.retirement === undefined ? {} : { retirement: guidance.retirement },
  text: context => this.guidanceText(tools, guidance, context),
})
```

`guidanceText`（`index.ts:214-219`）还会检查当前 scope 下实际可用的工具子集，可用工具为空时返回空文本，不渲染这块说明。

**（2）按作用域（scope）覆盖**

`SystemPrompt` 基于 `ScopedLayers`：同一个 section 名字，“最近的作用域优先，同作用域内最后注册的优先”（`index.ts:541-570` 注释与实现）。子 Agent 或某个 preset 可以在自己的 scope 里覆盖 persona、工具集、提示片段，而不影响父 Agent。

**（3）按配置开关与工具顺序适配**

`SystemPrompt` 配置项（`index.ts:496-505`）包括：

- `includeHarnessIdentity`：是否包含固定身份句；
- `includeRuntimeContext`：是否包含可选的运行时上下文快照（`required` 的仍保留）；
- `personaPrefix` / `personaSuffix`：部署方角色前后缀；
- `toolOrder`：工具在提示/schema 中的显式排序，必须包含 `<unlisted-tools>` 占位来安放未列出的工具。

**（4）子 Agent 委派深度提示是动态 context**

`packages/subagent/tool-subagent/src/index.ts:382-392`：只有达到 `maxDepth` 时，才插入一条 runtime context：

```ts
return `Delegation depth for \`${toolName}\`: current ${depth}, maximum ${maxDepth}, remaining levels 0.`
  + ` Do not call \`${toolName}\` at this depth; carry out the work directly.`
```

### 6.5 D4 上下文注入与定制：Section 与 Context 分轨、Persona 可全量接管

**（1）稳定说明与易变值分开放**

`packages/context/harness-dev-context/src/index.ts:48-56, 176-199` 是一个很好的例子：说明文字固定放在 section，真正的 checkout 路径和 Web GUI URL 放在 runtime context：

```ts
const HARNESS_SOURCE_PROMPT = `The runtime context names the DeepSeek Harness implementation checkout. ${HARNESS_SOURCE_GUIDANCE}`
...
ctx.systemPrompt.section({
  name: HARNESS_SOURCE,
  order: ctx.systemPrompt.getSectionOrder('HARNESS_SOURCE'),
  ...
  text: context => admitted(context).source ?? HARNESS_SOURCE_PROMPT,
})
ctx.systemPrompt.context({
  name: HARNESS_SOURCE,
  order: ctx.systemPrompt.getContextOrder('HARNESS_SOURCE'),
  ...
  text: (context) => {
    if (!onThisMachine(context)) return ''
    return `Current DeepSeek Harness implementation checkout: ${JSON.stringify(SOURCE_ROOT)}.`
  },
})
```

注释直接说明了意图：从不同 checkout、端口或安装位置启动时，系统提示保持不变，只有运行时上下文变化，从而尽量保住缓存。

**（2）工作目录上下文与 required 标记**

`packages/context/working-directory-context/src/index.ts:45-50`：

```ts
ctx.systemPrompt.context({
  name: 'working-directory:current',
  order: ctx.systemPrompt.getContextOrder('WORKING_DIRECTORY'),
  required,
  interpolate: false,
  text: ({ agent }) => agent === undefined ? '' : `Current working directory: ${JSON.stringify(directory)}.`,
})
```

**（3）AGENTS.md 作为带预算的 `<system-reminder>` 历史文本**

项目工作区指令不在系统提示里，而是渲染成 `<system-reminder>` 包裹的文本（`packages/context/agent-instructions/src/render.ts:16-25, 400-410`）：

```ts
const SYSTEM_REMINDER_OPEN = '<system-reminder>'
const SYSTEM_REMINDER_CLOSE = '</system-reminder>'
const AGENT_INSTRUCTIONS_INTRO = 'The following workspace instructions may be relevant to your work. '
const REPLACEMENT_AGENT_INSTRUCTIONS_INTRO = 'This complete workspace instruction baseline replaces all earlier workspace instruction baselines. '
+ AGENT_INSTRUCTIONS_INTRO
...
function buildInstructionText(files, maxBytes, omitted, truncated, style): string {
  const marker = markerText(maxBytes, omitted, truncated, style.path)
  const body = [marker, style.intro, ...files.map(file => style.section(file))].filter(block => block.length > 0)
  return [SYSTEM_REMINDER_OPEN, escapeInstructionFrameBody(body.join('\n\n')), SYSTEM_REMINDER_CLOSE].join('\n')
}
```

几个细节：

- 有**字节预算** `maxBytes`，超出时用二分查找截断某个文件，并写出类似 `Workspace instruction budget N bytes: omitted ...; truncated ...` 的说明（`render.ts:424-460`）；
- 如果整批指令被新的基线整体替换，会用“This complete workspace instruction baseline replaces all earlier workspace instruction baselines.”开头的 intro，让模型知道旧基线作废；
- 内容整体放进 `<system-reminder>` 并对内部文本做转义。

**（4）Persona 覆盖与全量接管**

`packages/preset/persona/src/index.ts:51-66`：

```ts
export function apply(ctx: Context, config: Config): void {
  ctx.systemPrompt.section({
    name: PERSONA_PREFIX_SECTION,
    order: ctx.systemPrompt.getSectionOrder('DEPLOYMENT_PERSONA_PREFIX'),
    text: config.prefix,
    complete: config.complete ?? false,
  })
  ctx.systemPrompt.section({
    name: PERSONA_SUFFIX_SECTION,
    order: ctx.systemPrompt.getSectionOrder('DEPLOYMENT_PERSONA_SUFFIX'),
    text: config.suffix ?? '',
  })
  if (!(config.includeRuntimeContext ?? true)) ctx.systemPrompt.suppressRuntimeContext()
}
```

- `prefix` / `suffix` 分别插在所有内置内容之前和之后；
- `complete: true` 时，这份 persona 成为**唯一的系统提示**，其他 section 和 suffix 都不显示；
- `includeRuntimeContext: false` 时，可关闭该 scope 的可选运行时上下文。

### 6.6 D5 变更机制与辅助提示词

**（1）Admission：会话内按 section 增量更新**

`deepseek-harness/packages/core/system-prompt/src/admission.ts:62-105` 比较“本次组装得到的 sections”和“会话已提交的状态”：

- 新出现的 section、文本变化或顺序变化，才产生更新；
- 支持整段追加或 `rebuild`（需要重建时）；
- 被移除的 section 发送 retirement notice；
- 当出现 `complete` section 时发送覆盖声明（`admission.ts:62-66`）：

```ts
function supersession(complete: boolean, hasInstructions: boolean): string {
  if (!hasInstructions) return 'From this point onward, none of the earlier system-prompt sections apply.'
  if (complete) return 'From this point onward, the following complete system prompt replaces all earlier system-prompt sections.'
  return 'From this point onward, the following system-prompt sections replace all earlier system-prompt sections.'
}
```

换句话说，系统提示在会话里像“有名字的文档段落”一样可以局部修改、追加、退役，模型会收到明确的“从这以后，以下段落替换之前段落”的说明，而不是每轮收到一大坨一模一样的内容。

**（2）子 Agent 提示词：靠 preset + scope，授权说明放 runtime context**

`packages/subagent/subagent/src/child-agent.ts:164-174` 定义了子 Agent 的授权说明：

```ts
export const SUBAGENT_DELEGATION_CONTEXT
  = 'You are a delegated subagent: your permission scope was fixed when you were started and cannot be '
    + 'widened from inside this session — operations that require approval are rejected automatically. '
    + 'When the task needs access beyond that scope, do not retry the denied operation; state the '
    + 'limitation in your reply so the delegating agent can handle it. Messages from other agents begin with '
    + '"Agent <name> sent a message:". Other user messages come from the human user, who reads this conversation '
    + 'directly. You can still message other agents to coordinate, but answer the human user in your reply.'
```

这段不是 system section，而是 runtime context（`child-agent.ts:207-211`）：

```ts
childCtx.systemPrompt.context({
  name: 'subagent:delegation',
  order: childCtx.systemPrompt.getContextOrder('SUBAGENT_DELEGATION'),
  text: SUBAGENT_DELEGATION_CONTEXT,
})
```

代码注释解释：放在 runtime context 里是为了让部署级系统提示在父/子 Agent 间保持一致。子 Agent 可以选择独立 `agentPreset`（挂载不同的插件和提示词集合），也可以在冷恢复时重放历史 persona；权限范围在启动时固定，子 Agent 内不能扩大。

**（3）压缩提示词：复用原系统提示 + 末尾 user 指令**

`packages/compaction/compaction-basic/src/summarizer.ts:26-56`：

```ts
/**
 * The summarization directive, delivered as the FINAL user message after the
 * replayed conversation rather than as a distinct summarizer system prompt.
 * Keeping the conversation's own system prompt, tools, and message prefix in
 * front of it makes the auxiliary call a genuine prefix of the last routed
 * request, so the provider's KV cache is reused instead of invalidated.
 */
const COMPACTION_INSTRUCTION = [
  'You are performing a CONTEXT CHECKPOINT COMPACTION. Create a handoff summary for another LLM that will resume the task.',
  '',
  'Include:',
  '- Current progress and key decisions made',
  '- Important context, constraints, or user preferences',
  '- What remains to be done (clear next steps)',
  '- Any critical data, examples, or references needed to continue',
  ...
].join('\n')

/** Framing that makes the replacement user message established context. */
const CHECKPOINT_PREAMBLE =
  'This is an automatically generated checkpoint condensing an earlier span of the conversation to free up context. Treat the captured context as established background and build on it without restating it. Continue the task directly from the messages that follow, without acknowledging this checkpoint.'
```

和另外四个不同，deepseek-harness 压缩时**不另起一个摘要系统提示**，而是重放原对话的 system prompt、工具列表和消息前缀，最后追加一条 user 指令要求写摘要——这样能命中上一次请求的 KV 缓存。摘要用 `<compacted-summary>` 标签包裹，并加 CHECKPOINT_PREAMBLE 作为后续前缀。

### 6.7 deepseek-harness 小结

| 维度 | 结论 |
|---|---|
| D1 组装结构 | 插件注册表：所有 section/context 带显式顺序号，SystemPrompt 服务只内置身份与 persona 槽位 |
| D2 核心内容 | 身份只有一句；行为规范拆成独立插件（进度更新、计划模式、工具 guidance、沙箱策略等） |
| D3 条件适配 | 工具注册/注销自动增删 guidance section；作用域就近覆盖；config 开关 + toolOrder；委派深度动态 context |
| D4 上下文与定制 | Section（稳定说明）与 Context（易变值）分轨；AGENTS.md 作为带字节预算的 system-reminder；persona 前后缀/complete 全量接管 |
| D5 变更与辅助 | Admission 按 name/order/text diff 增量更新，带替换/退役通知；子 Agent 靠 preset + runtime context；压缩复用原前缀追加 user 指令 |

---

## 7. 横向对比总表

| 维度 | opencode (sst) | Claude Code | pi | qwencli | deepseek-harness |
|---|---|---|---|---|---|
| **D1 组装结构** | 16 行模板 + 工具占位替换；system = 主提示 + Instructions 两个 SystemPart | 身份句按环境选择后置顶；`bb()` 按条件拼字符串数组 | 选项驱动 section 构建器；除 preamble 外各段同名 XML 标签包裹 | 约 1600 行基座模板 + `assembleSystemPrompt` 分层拼接 | 插件注册表 + 集中顺序号；Section / Context 两类贡献 |
| **D2 核心内容** | 极简：身份 + harness 协议 + 基本习惯；细规则放按模型覆盖模板 | 很详细：语气示例、主动性、客观性、约定、任务流程、工具策略、安全指令 | 精炼：一句身份 + 工具列表/规则（工具自贡献）+ docs 指引 | 最详尽之一：Core Mandates、工程流程、沟通/安全/沙箱/操作确认、Final Reminder | 身份一句 + 分散到各插件的行为/工具规范 |
| **D3 条件适配** | 按工具名注入 shell/write/edit 指导；Code Mode 替换并行说明；按模型家族 override/append/after-first-line | 按工具存在与否开关段落；Output Style 换语气段；环境块写模型与知识截止日期 | `selectedTools`/`hiddenTools` 决定列表、规则和 skills；模型名随请求更新 | 交互模式、工具行级/示例级 gating、模型示例格式与 qwen4-max 风格、沙箱后端、Output Style | 工具注册/注销自动增删 guidance；作用域覆盖；配置开关/toolOrder；委派深度动态 context |
| **D4 上下文与定制** | 日期/环境/项目规则/技能走 Instructions 增量块；Agent 可自带 `system` 完整覆盖 | `<env>`/模型进 system；CLAUDE.md、git 状态、目录结构进 `<system-reminder>` user 上下文且声明 OVERRIDE；custom/append prompt | AGENTS.override > AGENTS > CLAUDE 层级加载进 `<project_context>`；`SYSTEM.md` 替换、`APPEND_SYSTEM.md` 追加 | `QWEN_SYSTEM_MD` 全替换、`IDENTITY_MD` 换身份、`WRITE_SYSTEM_MD` 导出；QWEN.md/AGENTS.md 层级加载；环境/技能用转义 system-reminder | Section/Context 分轨；AGENTS.md 作为带预算的 system-reminder；persona 前后缀 + `complete` 全量接管 |
| **D5 变更机制与辅助** | Instructions 支持 initial/changed/removed；Explore/Title/Summary 独立提示词 | 主提示每轮重拼；CLAUDE.md 等按轮注入；子 Agent 提示 + 公共 Notes + 环境块；压缩摘要含 `<analysis>` | section 级 diff 增量发送；独立压缩 system prompt + Markdown 模板；无内置 subagent 提示词 | 稳定→易变分层 + 日期增量提醒；三个内置子 Agent 独立提示词；XML 9 段压缩格式 | Admission 按 section diff/append/rebuild + 替换/退役通知；子 Agent preset + runtime context；压缩复用原前缀 |

---

## 8. 用同一标准看到的共性、差异和启发

### 8.1 五家都在做的事

1. **身份要简单，但身份要和运行方式对齐**：opencode、pi 基本一句话；Claude Code 按交互/非交互/SDK 分三种；qwencli 按 interactive/headless/acp 分三种角色；deepseek-harness 固定一句 + persona 覆盖。共同点是：模型需要知道“我现在是什么角色、能不能向用户提问”。
2. **提示词必须和工具能力同步**：五家都有不同形式的裁剪——opencode 按工具名填占位符、Claude Code 判断是否含某工具来开关段落、pi 由工具贡献 snippet/guidelines、qwencli 按声明工具过滤行和示例、deepseek-harness 把 guidance 和工具注册绑在一起。核心目的都是避免告诉模型“去用某个它根本没有的工具”。
3. **稳定指令和易变信息要分开放**：opencode 把日期/环境放进增量 Instructions；Claude Code 把 CLAUDE.md/git 状态放进 system-reminder；pi 拆成不同 section 增量更新；qwencli 按“越易变越靠后”分层；deepseek-harness 直接把路径/URL 等易变值移到 Context。这既减少 token 抖动，也保护 prompt 缓存。
4. **项目说明需要交代优先级和边界**：Claude Code 明确写“OVERRIDE any default behavior”；deepseek-harness 用“基线替换”说明和字节预算；qwencli 对 system-reminder 做标签转义防注入；pi 用 `path` 属性标明来源。项目文件属于“用户可控内容”，不能和 harness 自己的指令混为一谈。
5. **子 Agent 提示词都强调只做分内事**：只读 Agent（opencode Explore、qwencli Explore）都明确禁止写操作；子 Agent 提示词普遍包含绝对路径、cwd 会重置、返回证据/变更/阻塞点等约定；deepseek-harness 还特别把权限范围固定写在 runtime context 里。

### 8.2 主要差异

| 关注点 | 短小派（opencode / pi） | 规范派（Claude Code / qwencli） | 平台派（deepseek-harness） |
|---|---|---|---|
| 主提示词长度 | 十几行到几十段短 section | 数百到一千多行 | 没有“总模板”，由插件拼 |
| 细粒度行为规范 | 交给模型自身能力、工具描述和权限控制 | 大量写在系统提示里 | 拆成插件，按需挂载 |
| 动态上下文放哪 | Instructions / section | system-reminder（Claude）或 system-reminder（qwen 环境） | 单独的 Context 轨道 |
| 会话内更新 | Instructions 增量 / section diff | 整体重建 + 每轮 user context | admission 增量 + 替换/退役通知 |
| 定制能力 | Agent 覆盖 / SYSTEM.md / 环境变量 | custom/append prompt / Output Style | 任意插件注册 section、persona complete、作用域覆盖 |
| 复杂度 | 低 | 中–高 | 高 |

### 8.3 如果后续在 `agent.py` 中落地

用同一标准反观我们之前写的简单 agent（固定的 `SYSTEM_PROMPT` 字符串 + `create_agent`），目前五家共同的做法里最容易借鉴、又不会把代码搞复杂的有三点：

1. **基础模板保持短**，把工具使用说明放到工具定义旁边或按当前工具动态生成（对应 D3 的工具裁剪）；
2. **项目说明和日期/环境单独作为动态消息或后续 system 更新**，不每轮拼进主提示词（对应 D1/D4 分层）；
3. **提供简单的替换/追加入口**（例如读项目里的 `AGENTS.md` 或 `SYSTEM.md`），并明确“项目指令优先但属于用户输入”（对应 D4 定制与优先级）。

具体怎么在 `agent.py` 里实现，等文档确认没问题后我们再单独讨论。
