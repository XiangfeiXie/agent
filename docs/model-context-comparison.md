# 五款 CLI Agent 的模型调用与上下文管理对比

> **分析对象**：opencode（sst 当前版）、Claude Code（npm 1.0.128 打包产物）、pi、qwencli（Qwen Code）、deepseek-harness。
>
> **代码位置**：路径均相对于 `/home/xxf/`。Claude Code 来自压缩后的 `claudecode/cli.js`，行号为该文件物理行号。
>
> **范围**：本文只讨论“发出的请求怎么到模型、模型怎么回传、上下文怎么装得下且算得准”。系统提示词的内容设计、工具的具体实现、Subagent 的编排分别在其他文档中展开，这里只在必要处提及。

---

## 0. 关键设计数据速查表

| 关键数据 | opencode (sst) | Claude Code | pi | qwencli | deepseek-harness |
|---|---|---|---|---|---|
| 上下文窗口 / 最大输出 | 按模型目录；输出默认 32k、上限 256k、下限 1,024 | 窗口 200k（`[1m]`→1M）；最大输出 32k（摘要 20k） | 按模型目录 `contextWindow` / `maxTokens` | 默认 200k / 32k；输出上限 64k、下限 4k | 按适配器 `contextWindow` / `maxTokens` |
| 压缩触发阈值 / 余量 | 保留最近 15,000；余量 15% 且至少 16,000；后台提前 60,000；溢出缩小比例 0.85/0.7/0.5/0.35 | 有效空间=窗口−输出；警告/自动阈值余量 20,000 / 13,000 | `reserveTokens=16384`；`keepRecentTokens=20000` | 自动 85%；摘要预留 20,000；自动缓冲 13,000；警告缓冲 20,000；硬缓冲 3,000；连续失败 3 次熔断 | 阈值比例 0.8；保留比例 0.16；余量 `headroomTokens=65536`；`compactionRetries=1`；`maxOverflowRetries=1` |
| 摘要输出 / 摘要格式 | 摘要输出下限 32,000；Markdown（Objective / Requirements / Decisions / Work State / Next Move / Relevant Files / Important Context） | 摘要输出上限 20,000；`<analysis>` 草稿 + 编号详细章节 | Markdown（Goal / Constraints / Progress / Key Decisions / Next Steps / Critical Context） | 摘要输出上限 20,000；`<analysis>` 草稿 + XML `<state_snapshot>` 9 段 | `<compacted-summary>` + 末尾 user 指令；复用原请求前缀缓存 |
| 旧工具结果处理 | 压缩输入按 5 级裁剪（工具输出截断 2,000 字符）；工具输出 >2,000 行或 50KiB 落盘 | 微压缩保留最近 3 个，预算 40,000 token（接近警告降至 20,000）；替换为 `[Old tool result content cleared]` | 摘要时每条工具结果最多 2,000 字符 | 微压缩默认 60 分钟 / 保留 5 条 / 500,000 字符阈值 | 头尾裁剪：阈值 8,192，保留头 4,096 + 尾 1,024 字符；旧图片 offload |
| 压缩后保留 / 恢复 | 保留最近 15,000 原文（`keepID`）；后台摘要可换入 | 恢复最多 5 个最近文件，单文件 ≤5,000 token、总 ≤50,000 token，并恢复 Todo | 保留最近 20,000 token 原文 | 压缩后恢复启动上下文/记忆目录，放不下则跳过 | 保留最近约 16% 原文；压缩摘要作为 checkpoint 消息 |
| 重试 / 模型 fallback | 常规 10 次（2s→10s + Retry-After ≤15 分钟）；不可达 1 小时单独预算；超时最多 3 次；一次性最多 3 次 | 10 次（500ms→32s + 抖动 + Retry-After）；529 连续 3 次切 fallback；400 溢出自动调 `max_tokens` | `retryProviderRequest`：0.5s→8s 抖动，Retry-After 默认上限 60s，默认 `maxRetries=0` 由上层开启 | 初始 1.5s、最大 30s 指数退避；fallback 最多 3 个模型 | 每 provider 可配 `retryPolicy`；重试状态持久化到会话投影 |
| token 估算方式 | 约 4 字符/token；估算误差 +15%；图片/PDF/音视频分项估算 | 按服务商 usage 统计缓存读写等 | 3.5 字符/token；图片按 4,800 字符 | 支持 CJK 1.5 倍加权；估算垫片 20,000 | 4 字符/token + 每块/每消息结构开销；图片按路由定价 |
| 会话持久化 | SQLite/Drizzle + 执行 claim/release | 每会话一个 JSONL（带 parent 链） | 每会话 JSONL（append-only 树形） | `chats/<sessionId>.jsonl` + 多个 sidecar | 事件日志：JSONL(zstd) 或 SQLite 后端 + 投影缓存 |

---

## 1. 统一对比标准

把一次模型调用想成“**准备材料 → 发请求 → 收回答 → 为下一次调用整理现场**”，可以用下面 5 个问题（M1–M5）统一观察每个项目：

| 维度 | 通俗理解 | 具体看什么 |
|---|---|---|
| **M1 模型接入与配置** | 支持哪些模型/提供商？模型参数从哪来？ | Provider/协议适配层、模型目录与能力信息（上下文窗口、最大输出、是否支持图片/推理）、认证与 BaseURL、默认模型与模型切换 |
| **M2 请求构造与调用** | 每次发给模型的内容怎么拼？回答怎么收？ | 消息/系统提示/工具 schema 的序列化、流式（SSE 等）解析、工具调用格式、推理/思考块、多模态与文件处理、结构化输出 |
| **M3 可靠性与成本** | 出错了怎么办？花了多少 token/多少钱？ | 超时、重试与退避、Retry-After、模型 fallback、限流/配额处理、中断取消、token usage 统计与计费 |
| **M4 上下文预算与压缩** | 快超窗口了怎么办？怎么压缩、保留什么？ | token 估算、上下文窗口余量计算、自动/手动/溢出触发的压缩、摘要提示词与格式、保留最近多少内容、工具结果裁剪/旧结果清理、文件/图片恢复或落盘 |
| **M5 会话存储与缓存** | 历史怎么保存、怎么恢复？怎么少花钱？ | 消息历史的存储格式（内存/JSONL/SQLite）、恢复与分支、项目指令/记忆/技能的进入方式、prompt cache 标记与缓存保温 |

---

## 2. opencode（sst 当前版）

### 2.1 一句话概括

opencode 把模型调用与上下文管理做成一套基于 Effect 的服务：Provider 层可以动态加载 AI SDK 原生适配器；每次请求前由 `SessionContext` 装载历史、指令、工具和模型；上下文快满时用“**后台预计算摘要 + 保留最近 15k token 原文**”的方式压缩，并显式处理了缓存前缀和溢出重试。

### 2.2 M1 模型接入与配置

**Provider 动态加载**：`opencode-sst/packages/core/src/provider.ts:40-59`

```ts
export const loadPackage = Effect.fn("Provider.loadPackage")(function* (input: string, npm?: Npm.Interface) {
  const specifier = AISDKNative.packageName(input)
  const builtin = ProviderPackages.load(specifier)
  if (builtin) return yield* importPackage(specifier, specifier, builtin)
  ...
})
```

- 内置了一批原生 `@opencode/ai/providers/*` 入口（`provider-packages.generated.ts`），也可以通过 AI SDK 的 npm 包加载其他 provider；
- `Provider` 负责 baseURL、headers、认证等设置，`Model.Service`（`model.ts`）维护模型列表、默认模型、模型引用解析 `providerID/modelID#variant` 和模型类型（chat / image / video / decision）；
- 模型信息里包含能力（tools / input / output / temperature）、上下文窗口和输出上限、价格表、模型家族、compaction 类型等，后续 token 预算和成本计算都从这里取。

**超时按模型家族区分**：`provider.ts:86-117`

```ts
export const DEFAULT_TIMEOUT_MS = 300_000
export const LONG_HEADER_TIMEOUT_MS = 600_000
const longHeaderFamilies = ["gemini", "deepseek"]
export const DEFAULT_CHUNK_TIMEOUT_MS = 900_000
...
headerTimeout: timeout(settings.headerTimeout)
  ?? (longHeaderFamilies.some((prefix) => family?.startsWith(prefix))
    ? LONG_HEADER_TIMEOUT_MS : DEFAULT_TIMEOUT_MS),
chunkTimeout: timeout(settings.chunkTimeout) ?? DEFAULT_CHUNK_TIMEOUT_MS,
```

注释明确解释：Gemini 在想大工具调用前、DeepSeek 在请求排队时可能几分钟没有响应头；DeepSeek 还要求客户端允许 15 分钟的流空闲，因此默认 chunk 超时是 900 秒。

### 2.3 M2 请求构造与调用

`opencode-sst/packages/core/src/session/model-request.ts` 负责把会话历史变成一次模型调用：

- **消息重放与合并**（`model-request.ts:121-158`）：`replay()` 把存储的会话消息用 `toLLMMessages` 转成模型消息；`baseTranscript()` 把系统提示分成“主提示 + Instructions”两个 `SystemPart`；
- **媒体预算**（`model-request.ts:55-66`）：图片 ≥25 MiB 时从最早的开始移除，目标 15 MiB；音频/视频有独立的字节和条数预算（60 MiB/4 条 → 30 MiB/2 条），被移除的图片会换成文字说明，防止模型对已看不到的图片“凭记忆回答”；
- **输出上限按剩余窗口裁剪**（`model-request.ts:105-116`）：

```ts
export const outputLimit = (limit: Model.Info["limit"], inputTokens?: Input["inputTokens"], headroom = 0) => {
  const requested = Math.min(limit.output > 0 ? limit.output : OUTPUT_TOKEN_FALLBACK, OUTPUT_TOKEN_MAX)
  if (inputTokens === undefined || limit.context <= 0) return requested
  const room =
    Math.floor(limit.context * (1 - headroom)) -
    inputTokens.measured -
    Math.ceil(inputTokens.estimated * (1 + ESTIMATE_ERROR))
  return Math.min(requested, Math.max(OUTPUT_TOKEN_MIN, room))
}
```

其中 `ESTIMATE_ERROR = 0.15`、`WINDOW_HEADROOM = 0.01`、`OUTPUT_TOKEN_FALLBACK = 32_000`、`OUTPUT_TOKEN_MAX = 256_000`、`OUTPUT_TOKEN_MIN = 1_024`。也就是说 `max_tokens` 不是固定的，而是“模型目录上限”和“窗口剩余空间”取小，保证 `输入 + 输出 ≤ 窗口`。

- **流式适配与用量映射**：`aisdk.ts:738` 与 `aisdk.ts:769-780` 把 AI SDK 的 finish chunk 映射成内部 usage，包含 `cacheReadInputTokens` / `cacheWriteInputTokens` 等缓存字段；
- **变量插值/工具输出转换**由 `session/runner/to-llm-message.ts` 与 `@opencode/ai/effect` 这一层完成（不在核心目录内，但接口在 `model-request.ts` 中体现）。

### 2.4 M3 可靠性与成本

**重试策略**在 `opencode-sst/packages/core/src/model-retry.ts`：

- 常规错误：指数退避 2s 起、单次最多 10s，最多重试 10 次并加抖动，整体约 84 秒；服务端给出的 `Retry-After` 最多认 15 分钟（`model-retry.ts:12-36`）：

```ts
const RETRY_AFTER_MAX = Duration.toMillis("15 minutes")
const schedule = Schedule.max([
  Schedule.min([Schedule.exponential("2 seconds"), Schedule.spaced("10 seconds")]),
  Schedule.recurs(10),
]).pipe(Schedule.jittered, ...)
```

- **网络不可达单独预算**：`ENOTFOUND/EAI_AGAIN/ENETUNREACH/...` 这类“本机没有到服务商的路由”错误最多续到 1 小时，单次间隔 ≤30s（`model-retry.ts:40-71`）；证书错误直接不重试；
- **超时重试单独限额**：一次超时本身已经等了几分钟，超时类最多重试 3 次（`MAX_TIMEOUT_RETRIES = 3`）；
- **一次性任务谨慎重试**：`retryOneShot()` 只对“服务商明显还没执行”的错误重试（限流、503/529、未发出的网络错误等），最多 3 次，避免按次计费被重复扣钱（`model-retry.ts:113-142`）；
- **会话级重试钩子**：`session/runner/retry.ts` 在真正 sleep 前发布 `RetryScheduled` 事件并调用插件 hook，允许外部修改重试延迟或取消重试。

**用量与费用**：`opencode-sst/packages/core/src/session/usage.ts:10-62`

```ts
export const tokens = (usage: Usage | undefined): TokenUsage.Info => ({
  input: safe(usage?.nonCachedInputTokens),
  output: safe(usage && Usage.visibleOutputTokens(usage)),
  reasoning: safe(usage?.reasoningTokens),
  cache: { read: safe(usage?.cacheReadInputTokens), write: safe(usage?.cacheWriteInputTokens) },
})
...
cost: usage?.cost?.source === "provider"
  ? Money.USD.make(usage.cost.usd)
  : calculateCost(costs, billed, contextTokens),
```

优先使用服务商上报的实际费用；没有时按模型目录价格表（支持按上下文长度分档的 price tier）计算。

### 2.5 M4 上下文预算与压缩

**配置与触发**：`opencode-sst/packages/core/src/session/compaction.ts`

- 默认 `auto: true, keep: 15_000, background: true`（`:275`）；
- 触发原因三种（`:59-64`）：`auto`（到达阈值）、`overflow`（服务商刚报“上下文过长”）、`manual`（用户手动 `/compact`）；
- 保留余量：默认窗口的 15%，但至少 16k（`RESERVE_SHARE = 0.15`、`RESERVE_MIN = 16_000`，`:126-132`），给最后一次回复和摘要本身留空间；
- 溢出时按比例缩小请求目标：`SHRINK_STEPS = [0.85, 0.7, 0.5, 0.35]`（`:124`），逐级压缩直到能放进窗口。

**后台预计算摘要**（`:156-172, 351-430`）：

- `PRECOMPUTE_LEAD = 60_000`：在离上限还有约 6 万 token 时就开始在后台写摘要，等真正需要时直接换入；
- 预计算请求使用“服务商当前刚处理过的前缀”，因此可以命中 prompt cache；
- 只缓存一份 held summary，换入时会检查尾部是否太长、历史是否变化；同时有失败次数上限（`PRECOMPUTE_MAX_FAILURES = 2`）。

**摘要格式**（`:175-250`）：固定 Markdown 模板，要求只总结“用户和助手说过做过的事”，不要重复 AGENTS.md、环境等下次会重新注入的内容：

```text
## Objective
## Requirements
## Decisions
## Work State
### Completed / ### Active / ### Blocked
## Next Move
## Relevant Files
## Important Context
```

同时要求保留精确路径、符号、命令、错误字符串；不提及压缩过程。

**摘要输入裁剪**（`:136-145`）：如果被摘要的对话本身太长，会按级别缩短每一轮：完整 → 截断工具输出 → 去掉工具输出并截断工具输入 → 只留用户文字 → 省略；保留头和尾各 2000 字符。

**保留最近原文**：压缩结果会带 `metadata.keepID`，`keep = 15_000` 指定最近约 15k token 的对话保留原文，与摘要一起组成新的上下文。

**原生压缩**：如果模型目录声明支持 `compaction.type = "native"`，则使用模型提供商自带的上下文压缩，而不是自己写摘要（`:320-338`）。

### 2.6 M5 会话存储与缓存

- **存储**：会话和消息存在 SQLite 中（`database/database.ts` 使用 Drizzle + SQLite；`session/store.ts` 读写 `SessionTable`、`SessionMessageTable`）。`store.ts:99-109` 用 `claim` / `release` 记录“某轮正在执行”，用于进程崩溃后的恢复判断；`store` 还提供 `messages`、`context`、`lastModel`、`lastAssistantAfter`、`turnFinalAssistantsAfter` 等按需查询接口。
- **指令/动态上下文**：`instructions` 模块（`instructions/builtins.ts` 等）把日期、环境、临时目录、AGENTS.md、skills、MCP instructions 做成有 key 的指令块，支持 `initial/changed/removed` 增量；`session/context.ts` 每次加载时组合 agent、指令、工具和模型。
- **Prompt Cache**：支持 `cache_control` 的服务商通过原生适配器传递缓存断点（`aisdk-native.ts:367` 列出 `cacheControl`）；对只支持 `prompt_cache_key` 的 Chat-Completions 服务商，有专门插件打开兼容开关（`plugin/provider/prompt-cache-key.ts`）；压缩的后台预计算特意复用当前前缀以命中缓存。

### 2.7 opencode 小结

| 维度 | 实现 |
|---|---|
| M1 模型接入 | Provider 动态加载（内置 + npm AI SDK 包）；模型目录含能力/窗口/价格；默认超时 300s，Gemini/DeepSeek header 超时 600s，chunk 空闲 900s |
| M2 请求构造 | `SessionModelRequest` 组装 system/messages/tools；媒体按大小预算裁剪；`outputLimit` 按剩余窗口动态算 `max_tokens`；AI SDK 流式映射 usage |
| M3 可靠性与成本 | 常规重试 10 次（2s→10s 抖动）；不可达单独 1 小时预算；超时最多重试 3 次；一次性任务只重试未执行类错误；provider 报价优先，否则目录价 |
| M4 预算与压缩 | 自动/手动/溢出三种触发；保留 15%（至少 16k）余量；保留最近 15k 原文；后台预计算摘要 + 缓存复用；固定 Markdown 摘要模板；原生 compaction 可选 |
| M5 存储与缓存 | SQLite/Drizzle 持久化 + 执行 claim；Instructions 增量；cache_control / prompt_cache_key 支持 |

---

## 3. Claude Code（npm 1.0.128 打包产物）

### 3.1 一句话概括

Claude Code 深度绑定 Anthropic Messages API：请求构造、**prompt caching（`cache_control: ephemeral`）**、流式解析、工具/思考块处理、重试/fallback、用量统计都围绕该协议展开；上下文管理有“**旧工具结果微压缩 + 超阈值自动摘要压缩 + 压缩后恢复最近文件**”三层机制，会话历史以每个会话一个 JSONL 文件保存。

### 3.2 M1 模型接入与配置

- **上下文窗口**：`claudecode/cli.js:719`

```js
function gN(A){if(A.includes("[1m]"))return 1e6;return 200000}
```

模型名带 `[1m]` 时按 1M 窗口处理，否则默认 200k。

- **最大输出**：`CLAUDE_CODE_MAX_OUTPUT_TOKENS` 默认 32000、上限也是 32000（`:719` 的 `Ez1`）；压缩摘要单独使用 `Nz1 = 20000` 的输出上限（`:719`）。
- **模型选择/切换**：支持 `sonnet / opus / haiku / inherit` 别名（`UeA`，`:1017` 附近）；会话中可切换，压缩/摘要通常沿用当前主模型（`wZ()`）；
- **Fallback 模型**：配置里可以有 `fallbackModel`（`cli.js:1163` 的请求参数），主模型在 529/overloaded 等错误上耗尽重试后会抛出 `Yx1` 切换到 fallback（`:1163` 的 `rG1` 处理逻辑与 `:3243` 的 `fallbackModel` 外层循环）。

### 3.3 M2 请求构造与调用

核心函数 `w2B`（`claudecode/cli.js:1163`）把一次模型调用发出去：

```js
C=(c)=>{
  ...
  return {
    model:Tx(Y.model),
    messages:i$6(V,c.model),
    temperature:F,
    system:J,
    tools:[...I,...Y.extraToolSchemas??[]],
    tool_choice:Y.toolChoice,
    ...X?{betas:W}:{},
    metadata:zj(),
    max_tokens:p,
    thinking:j,
    ...g&&X&&W.includes(xS2)?{context_management:g}:{},
    ...m
  }
}
...
r.beta.messages.stream(p,{signal:G})
```

要点：

- **请求体字段**：`model`、压缩/清洗后的 `messages`、`system`、`tools`、`tool_choice`、`max_tokens`、`thinking`（思考预算）、`betas`、`metadata`（user_id/session 信息）、可选的 `context_management`；
- **Prompt Caching**：`_d(model)` 检查 `DISABLE_PROMPT_CACHING` 等环境变量；开启时通过 `l$6` / `p$6` 给最后一条 user/assistant 内容块加 `cache_control: { type: "ephemeral" }`，`E2B` 给系统提示文本块加同样标记（`:1163`）：

```js
function E2B(A,B,Q=_d(B)){
  return sz0(A).map((Z)=>({type:"text",text:Z,...Q?{cache_control:{type:"ephemeral"}}:{}}))
}
```

- **流式解析**：手动消费 Anthropic 流事件（`message_start / content_block_start / content_block_delta / content_block_stop / message_delta / message_stop`），分别累积 `text`、`tool_use.input`（partial_json）、`thinking`、`thinking.signature`、`citations`；每个 `content_block_stop` 产出一条 `assistant` 消息流给上层；
- **非流式降级**：如果流建立失败，会记录 `Error streaming, falling back to non-streaming mode`，改用 `beta.messages.create` 重新请求（`:1163`）；
- **推理/思考**：`thinking` 块和签名随消息一起保存并在下一轮原样传回（`thinking_delta`、`signature_delta` 累积），确保 Anthropic 的扩展思考可被续接；
- **模型能力差异**：知识截止日期等由系统环境块体现；`betas` 里可带 `context_management` 等实验字段。

### 3.4 M3 可靠性与成本

**统一重试包装 `rG1`**（`claudecode/cli.js:1163`）：

- 默认最多重试 10 次（`_$6 = 10`），可用 `CLAUDE_CODE_MAX_RETRIES` 覆盖；
- 延迟为 `500ms × 2^(attempt-1)` 封顶 32s，再加 0~25% 随机抖动；优先使用服务端 `retry-after` 头；`f$6` 实现：
  ```js
  let Q=Math.min(v$6*Math.pow(2,A-1),32000),Z=Math.random()*0.25*Q;return Q+Z
  ```
- 可重试错误包括 408/409/429/5xx、网络异常、过载 `overloaded_error` 等（`u$6`）；401 会触发认证刷新；但对用户取消、明确不可重试的状态直接放弃；
- **529/overloaded 专属 fallback**：连续 3 次（`x$6=3`）遇到 overloaded 且配置了 `fallbackModel` 时，抛出 `Yx1` 让上层切换 fallback 模型，并重置消息；
- **上下文溢出自动修正 `max_tokens`**：若 Anthropic 返回 400 且消息为 `input length and max_tokens exceed context limit: X + Y > Z`，解析出实际数值，把 `max_tokens` 调到剩余空间（减去 1000 或至少 3000 的下限）后重试（`F2B`）；
- **Usage 统计**：`xd` 合并每次流式事件里的 usage 字段（`input_tokens / cache_creation_input_tokens / cache_read_input_tokens / output_tokens / server_tool_use.web_search_requests / service_tier / cache_creation`），结果用于 `/cost`、上下文占用进度条等；
- **请求超时/取消**：通过传入的 `AbortSignal` 中止流；SDK abort 时如果是用户取消直接抛出，否则报 `Request timed out`。

### 3.5 M4 上下文预算与压缩

Claude Code 有三层处理：

#### （1）阈值判断与自动触发

`claudecode/cli.js:2180`：

```js
function h8B(){let A=wZ(),B=RU0(A);return gN(A)-B}      // 窗口 - 最大输出
var nP6=13000,aP6=20000,sP6=20000;
function BS(A){
  let B=h8B()-nP6,Q=Qc()?B:h8B(),Z=Math.max(0,Math.round((Q-A)/Q*100)),
      G=Q-aP6,Y=Q-sP6,I=A>=G,W=A>=Y,J=Qc()&&A>=B;
  return{percentLeft:Z,isAboveWarningThreshold:I,isAboveErrorThreshold:W,isAboveAutoCompactThreshold:J}
}
```

- 以“上下文窗口 − 最大输出”为有效空间；
- 距有效空间 20k/13k 分别是警告/自动压缩阈值（开启 autoCompact 时），到阈值触发 `pv1` 压缩。

#### （2）旧工具结果“微压缩”（Microcompaction）

`Pb(A,B,Q)`（`claudecode/cli.js:2180`）在发送前清理**旧工具结果**：

- 只针对工具结果，例如读取文件/搜索/执行命令等（`Bj6` 集合）；
- 保留最近 3 个（`eP6=3`）被跟踪的工具调用结果；每条的原始大小按 `Zj6` 估算（文本按字符 token，图片按 2000 token）；
- 默认从第 4 个开始清空，清空预算 `tP6 = 40000` token（接近警告阈值时降到 `oP6 = 20000`）；超过预算的旧结果内容替换为 `"[Old tool result content cleared]"`；
- 这种方式**不改写历史条目本身**，只是在发送给模型前生成一份裁剪后的消息视图，成本低且不破坏原始 transcript。

#### （3）完整压缩（`pv1`，手动 `/compact` 或自动）

`claudecode/cli.js:2177-2180` 的 `pv1` 流程：

1. 运行 `PreCompact` hooks，合并用户自定义的 `/compact` 指令；
2. 用当前对话历史 + `gv1(Z)` 摘要指令作为最终消息，调用同一个 Claude 模型（`maxOutputTokensOverride: 20000`），要求先写 `<analysis>` 思考块，再输出带编号的详细摘要章节（`gv1` 定义在 `cli.js:1976`：Primary Request and Intent、Key Technical Concepts、Files and Code Sections、Errors and Fixes、Problem Solving、All User Messages、Pending Tasks、Current Work、Optional Next Step 等）；
3. 清空 `readFileState`，然后**恢复最近读过的文件**：按时间倒序取最多 5 个（`gP6=5`），每个文件最多 5000 token（`mP6=5000`），恢复的附件总预算不超过 50000 token（`uP6=50000`），同时把 Todo 列表一并恢复（`pP6`）；
4. 运行 `SessionStart` hooks；生成 `compact_boundary` 边界标记 + 一条 `isCompactSummary: true` 的 user 消息替换旧历史；记录压缩前后 token 数与耗时；
5. 压缩失败时通过 `cP6` 给出通知；提示过长或 API 错误时有专门错误分支。

#### （4）摘要格式

`gv1`（`claudecode/cli.js:1976`）的核心文本：

```js
Your task is to create a detailed summary of the conversation so far, paying close attention to the user's explicit requests and your previous actions.
...
Before providing your final summary, wrap your analysis in <analysis> tags to organize your thoughts...
Your summary should include the following sections:
1. Primary Request and Intent...
2. Key Technical Concepts...
...
```

`/compact` 带自定义参数时直接使用用户提供的指令替代默认模板。

### 3.6 M5 会话存储与缓存

- **会话存储**：`claudecode/cli.js:3581` 定义会话文件路径：`~/.claude/projects/<cwd 清洗后的文件名>/<sessionId>.jsonl`。每条消息通过 `insertMessageChain` 写入，带 `parentUuid / logicalParentUuid / isSidechain / cwd / sessionId / version / gitBranch / uuid` 等字段，支持按 parent 链还原和 resume；checkpoint、summary 等也存为 JSONL 条目。
- **上下文注入**：CLAUDE.md 等指令文件、git 状态、目录结构通过 `MG1` 包装为 `<system-reminder>` user 上下文（`cli.js:1155`），不直接塞 system prompt；系统提示中的环境块（`C3B`，`:2419`）包含工作目录、git remote/HEAD、模型名、知识截止日期等。
- **文件状态追踪**：`readFileState` 记录最近读过的文件与时间戳，一方面给模型 M5/M4 压缩后恢复文件用，另一方面用于工具校验“文件是否被外部修改过”；压缩后会清空并重新恢复最近文件。
- **Prompt Cache**：通过 `cache_control: ephemeral` 把系统提示和消息尾块标记为可缓存，服务端在 `message_start/message_delta` 返回 `cache_creation_input_tokens` 与 `cache_read_input_tokens`，`xd` 会完整保存这些统计；`DISABLE_PROMPT_CACHING*` 可按模型禁用。

### 3.7 Claude Code 小结

| 维度 | 实现 |
|---|---|
| M1 模型接入 | Anthropic Messages API 为主；默认 200k 窗口（`[1m]` 为 1M）；最大输出默认/上限 32k；模型别名与 fallback 模型 |
| M2 请求构造 | 手动构造 system/messages/tools/thinking/betas 请求；流式解析文本/工具输入/思考签名；流失败降级为非流式；`cache_control: ephemeral` 标记缓存 |
| M3 可靠性与成本 | 最多 10 次重试（500ms→32s 指数+抖动+Retry-After）；529 连续 3 次切 fallback；400 溢出自动调小 max_tokens；合并缓存读写 token 统计 |
| M4 预算与压缩 | 窗口−输出 为有效空间，20k/13k 警告/自动阈值；旧工具结果微压缩（保留最近 3 个、预算 20k/40k token）；完整摘要压缩 + 恢复 5 个文件（单 5k/总 50k）+ Todo |
| M5 存储与缓存 | 每会话一个 JSONL（带 parent 链字段），支持 resume；CLAUDE.md/git 状态走 system-reminder；readFileState 追踪；prompt cache 读写 token 统计 |

---

## 4. pi

### 4.1 一句话概括

pi 把“模型调用”做成了一个独立的、统一协议层 `packages/ai`：用同一套 `Model`/`Context`/`Usage` 类型覆盖 70+ 家提供商和多种协议（OpenAI、Anthropic、Google、Bedrock、Mistral、Vertex 等）；上下文管理有明确的 token 估算公式（按最近一次 provider usage + 尾部估算）、自动压缩（保留 20k 最近原文）、JSONL 树形会话存储，以及比较独特的 **Prompt Cache 保温（CacheWarmer）**。

### 4.2 M1 模型接入与配置

- **统一模型描述**：`pi/packages/ai/src/types.ts:901-918`

  ```ts
  export interface Model<TApi extends Api> extends BaseModel<TApi> {
    ...
    contextWindow: number;
    maxTokens: number;
    reasoning: boolean;
    ...
  }
  ```
  `Model` 还带 `api`（协议类型）、`provider`、`id`、`name`、`cost`（输入/输出/缓存读/缓存写单价）、`input/output` 模态、思考级别支持等。
- **提供商覆盖广**：`packages/ai/src/providers/` 下有 OpenAI、Anthropic、Google、Bedrock、Azure、Vertex、Groq、Mistral、OpenRouter、Cerebras、Fireworks、Together、xAI、MiniMax、Moonshot、Kimi、Qwen token plan、Z.ai 等几十个 provider；
- **协议实现**：`packages/ai/src/api/` 下按 wire protocol 实现：`anthropic-messages.ts`、`openai-completions.ts`、`openai-responses.ts`、`google-generative-ai.ts`、`bedrock-converse-stream.ts`、`mistral-conversations.ts`、`google-interactions.ts` 等；
- **凭据与模型目录**：`Models` 服务（`models.ts:290`）管理模型目录、刷新、认证；`auth/credential-store.ts` 提供按 provider 序列化的凭据存储（应用可注入持久化实现），`auth/resolve.ts` 负责 OAuth 刷新和 API key 解析。

### 4.3 M2 请求构造与调用

- **统一上下文**：请求使用 `Context`（包含 `messages`、`systemPrompt`、`tools` 等）交给 `streamSimple()` / provider 的 stream 函数（`types.ts:402-406` 的 `SimpleStreamOptions` 包含 `reasoning?: ThinkingLevel`）；`packages/agent/src/agent-loop.ts:390` 的 `streamAssistantResponse` 负责驱动流式响应并收集事件；
- **模型消息模型**：`AssistantMessage` 包含 `content`（text/thinking/toolCall 块）、`usage`、`stopReason`、`errorMessage`、`responseModel` 等；`Usage`（`types.ts:485-515`）包含 `input / output / cacheRead / cacheWrite / cacheWrite1h / reasoning / totalTokens / cost`；
- **Prompt Cache 参数**：`StreamOptions.cacheRetention`（`types.ts:258-261`）由调用方选择缓存保留偏好（如 5m/1h），由 provider 映射到自家字段；OpenAI 的 prompt cache key 有专门 helper（`api/openai-prompt-cache.ts`，截断到 64 字符）；
- **推理/思考**：统一 `thinkingLevel`，并保留 `thinkingSignature` 用于 provider 特定的推理重放（`types.ts:457`）；
- **工具调用**：provider 把工具 schema 转成各自格式，pi 的 `Agent` 层统一处理 `toolCall` 块；`pi-ai` 还暴露 `streamSimple` 的 deferred/abort 等扩展选项。

### 4.4 M3 可靠性与成本

- **SDK 风格重试工具**：`pi/packages/ai/src/utils/provider-retry.ts`
  - `retryProviderRequest()` 复刻 OpenAI/Anthropic SDK 重试语义，但 sleep 可被 `AbortSignal` 打断；
  - 默认 `maxRetries` 由调用方传入（默认 0，即由上层开启）；重试延迟优先尊重 `retry-after-ms` 和 `retry-after` 头，超过 `maxRetryDelayMs`（默认 60s）直接报错；否则 `0.5 × 2^retryIndex` 秒封顶 8s，并乘 0.75~1 的随机系数；
  - 可重试状态：无状态、408、409、429、≥500，且尊重 `x-should-retry` 头。
- **错误分类**：`packages/ai/src/utils/retry.ts` 用大量模式判断哪些错误是暂时可重试（限流、过载、网关、网络/流截断等），哪些是配额/订阅上限不可重试（如 `insufficient_quota`、GoUsageLimitError 等）；
- **成本统计**：`Usage.cost` 由 provider 报价或模型目录价格计算，包含 cacheRead/cacheWrite 分项；`packages/coding-agent/src/core/cache-stats.ts` 会扫描会话，计算每次缓存未命中的 `missedTokens / missedCost / idleMs / modelChanged`，并在超过 TTL（5 分钟）或模型切换时归因；
- **取消/中断**：`Agent` 的 `abort()` 传给 active run 的 `AbortController`；重试 sleep 支持取消，`Models` 层也有 `raceWithAbortSignal`。

### 4.5 M4 上下文预算与压缩

**默认压缩设置**（`pi/packages/coding-agent/src/core/compaction/compaction.ts:126-130`）：

```ts
export const DEFAULT_COMPACTION_SETTINGS: CompactionSettings = {
  reserveTokens: 16384,
  keepRecentTokens: 20000,
};
```

**触发判断**（`compaction.ts:267-269`）：

```ts
export function shouldCompact(contextTokens: number, contextWindow: number, settings: CompactionSettings): boolean {
  return contextTokens > contextWindow - settings.reserveTokens;
}
```

**token 估算**（`pi/packages/ai/src/utils/estimate.ts:11,18,97-120`）：

- `CHARS_PER_TOKEN = 3.5`，图片占位符按 4800 字符折算；
- `calculateContextTokens(usage)` 用最后一次可用 assistant 的 `usage`（`totalTokens` 或 `input+output+cacheRead+cacheWrite`）；
- `estimateContextTokens` 优先用最近一次 assistant 的 usage 作为“前缀准确值”，再对之后的尾部消息逐条估算追加；如果最近的 assistant 之后被插入过新前缀（例如新的 compaction summary），旧 usage 就作废。

**压缩流程**（`compaction.ts:509-581, 643-760`）：

- 摘要提示词 `SUMMARIZATION_PROMPT` 要求“另一个 LLM 用来继续工作的结构化检查点”，固定 Markdown 小节：`## Goal`、`## Constraints & Preferences`、`## Progress`（Done/In Progress/Blocked）、`## Key Decisions`、`## Next Steps`、`## Critical Context`；
- 对已有摘要的更新使用 `UPDATE_SUMMARIZATION_PROMPT`，要求保留旧信息、把已完成项移到 Done、保持路径/函数名/错误消息精确；
- 摘要前把消息序列化成文本（用户/助手/tool 调用/tool 结果，工具结果每条最多 2000 字符），并在末尾附上 `<read-files>` / `<modified-files>` 统计；
- 找到“大约保留 `keepRecentTokens`（默认 20000）最近原文”的切点，把切点之前的对话压缩成 summary，切点之后保留原文，写成一个 `compaction` 类型的 SessionEntry；之后加载上下文时从最新 compaction 条目开始重建；
- 如果没有可用切点或摘要失败（如长度截断/API 错误），有失败检测 `getSummarizationFailure` 避免把半截摘要写进会话。

### 4.6 M5 会话存储与缓存

**JSONL 树形会话文件**：`pi/packages/coding-agent/src/core/session-manager.ts`

- 每个会话一个 `.jsonl` 文件，位于会话目录（默认按 cwd/项目组织）；文件头是 `SessionHeader`，之后每一行是一个 `SessionEntry`；
- 每个条目都有 `id` 和 `parentId`，形成一棵树（`session-manager.ts:57-183`）：`message`、`compaction`、`branch_summary`、`usage`、`model_change`、`thinking_level_change`、`context_edit` 等；
- 使用 `appendFileSync` 追加写入（`:1218`），加载时 `loadEntriesFromFile`（`:630`）跳过空行/坏行；切换 leaf 即可分叉，不需要重写历史；
- 压缩不会删除旧条目，而是追加一个 `compaction` 条目，投影上下文时取最近路径。

**项目上下文与指令**：项目指令文件（`AGENTS.override.md / AGENTS.md / CLAUDE.md`）按目录层级读取并放进系统提示的 `<project_context>`；系统提示和技能清单也是会话状态的一部分，支持 section 级差异更新（详见系统提示词文档）。这里与上下文相关的点是：它们会被打包进每轮请求的前缀中，所以 pi 特别关注前缀稳定。

**Prompt Cache 保温（CacheWarmer）**：`pi/packages/coding-agent/src/core/cache-warmer.ts`

```ts
/**
 * Keeps one prompt cache entry alive by re-sending its request with a
 * one-token output cap before the entry expires.
 */
```

- 在缓存 TTL 到期前，用“原请求 + 1 token 输出上限”重新发送一次请求，维持 prompt cache 不过期；
- `evaluateCacheWarming` 会计算保温成本与 miss 成本、续聊概率，决定是否值得发；
- 每次保温记录一条 `usage` 类型的 `cache_warm` 条目，`cache-stats.ts` 扫描时会恢复“最后一次已知缓存前缀”，避免把保温误算成用户请求；
- 另有 `CACHE_TTL_MS = 5 * 60 * 1000` 的默认 TTL 认知。

### 4.7 pi 小结

| 维度 | 实现 |
|---|---|
| M1 模型接入 | 独立 `packages/ai` 统一模型抽象；70+ provider、几十种 wire protocol；模型含 contextWindow/maxTokens/cost/reasoning；可插拔凭据存储 |
| M2 请求构造 | 统一 `Context` + `streamSimple`；流式响应经 `agent-loop` 消费；usage 含 cacheRead/cacheWrite/reasoning；支持 `cacheRetention` |
| M3 可靠性与成本 | `retryProviderRequest` 复刻 SDK 重试（429/5xx、Retry-After、0.5→8s 抖动）；错误模式分类区分可重试与配额类；用量/成本分项统计；CacheStats 识别缓存浪费 |
| M4 预算与压缩 | 默认 reserve 16384 / keepRecent 20000；`shouldCompact` 判断；usage 锚定 + 尾部估算；结构化 Markdown 摘要（含文件清单）；摘要失败检测 |
| M5 存储与缓存 | JSONL append-only 树形会话（id/parentId 分支、compaction 条目）；项目指令/技能进系统提示前缀；CacheWarmer 用 1-token 请求保温 prompt cache |

---

## 5. qwencli（Qwen Code）

### 5.1 一句话概括

qwencli 的模型调用层抽象了多种协议（Gemini、OpenAI Chat Completions、OpenAI Responses、Anthropic、Qwen OAuth/订阅等），并针对长上下文做了非常细的预算管理：**三层压缩阈值（warn/auto/hard）**、自动压缩后输出上限重算、窗口/token 余量保护、旧工具结果微压缩、模型 fallback 链，以及完整的 JSONL 会话转录与多 sidecar 持久化。

### 5.2 M1 模型接入与配置

- **统一的 `ContentGenerator` 接口**：`qwencli/packages/core/src/core/contentGenerator.ts:51-63`

  ```ts
  export interface ContentGenerator {
    generateContent(request: GenerateContentParameters, userPromptId: string): Promise<GenerateContentResponse>;
    generateContentStream(request: GenerateContentParameters, userPromptId: string): Promise<AsyncGenerator<GenerateContentResponse>>;
    embedContent(request: EmbedContentParameters): Promise<EmbedContentResponse>;
  }
  ```
  同一接口下有 `geminiContentGenerator`、`openaiContentGenerator`、`openaiResponsesContentGenerator`、`anthropicContentGenerator` 等实现；请求/响应在内部统一成 Google GenAI 风格的 `GenerateContentResponse`，所以上层 `LlmChat` 只需要一套流处理逻辑。
- **协议路由**：`models/modelRegistry.ts` 通过 `AuthType`（`USE_OPENAI`、`USE_OPENAI_RESPONSES`、`USE_ANTHROPIC`、`USE_GEMINI`、`USE_VERTEX_AI`、`QWEN_OAUTH`、`QWEN_SUBSCRIPTION` 等）解析 provider 和模型；`providers/types.ts` 定义声明式 `ProviderConfig`（protocol、baseUrl、envKey、models、协议选项等），`resolveModelProtocol` 支持 OpenAI 兼容 provider 的 `wireApi: 'chat-completions' | 'responses'` 切换。
- **模型目录与 token 限制**：`core/tokenLimits.ts` 内置上下文/输出限制表（`32k/64k/128k/200k/256k/1m` 等），`DEFAULT_TOKEN_LIMIT = 200_000`、`DEFAULT_OUTPUT_TOKEN_LIMIT = 32_000`、`OUTPUT_TOKEN_CEILING = 64_000`；`lookupModelCatalog` 按模型名匹配，未知时回退默认值。
- **凭据/认证**：`providers/` 与 `qwen/oauth-config.ts` 等处理各 provider 的 API key / Qwen OAuth / 订阅认证。

### 5.3 M2 请求构造与调用

- **主请求流程**：`core/llm-chat.ts` 的 `sendMessageStream()`（`:3613`）构造请求并循环消费流；最终调用 `contentGenerator.generateContentStream(request, prompt_id)`（`:6732`）；`LlmClient`（`core/client.ts`）负责会话/历史/压缩/工具循环，把每轮消息交给 `LlmChat`。
- **输出 token 裁剪到窗口**：`core/tokenLimits.ts:114-135`

  ```ts
  export function clampOutputTokensToWindow(
    outputCeiling: number,
    contextWindowSize: number,
    promptTokens: number,
  ): TokenCount {
    const room = contextWindowSize - promptTokens - outputClampMargin(contextWindowSize);
    const floor = Math.max(1, Math.min(MIN_CLAMPED_OUTPUT_TOKENS, contextWindowSize - promptTokens));
    return Math.min(outputCeiling, Math.max(floor, room));
  }
  ```
  其中 `outputClampMargin = max(10_000, 5% × window)`，确保 `prompt + max_tokens ≤ window`；`MIN_CLAMPED_OUTPUT_TOKENS = 4_000`。
- **压缩后恢复 startup context 的窗口预算**：`core/llm-chat-window-budget.ts:89-121` 的 `fitRestoredStartupContext` 会在压缩后重新塞回启动上下文（环境/记忆目录）时，按 `ESTIMATE_CLAMP_OVERHEAD_PAD = 20_000` 给估算加保守垫片；放不下时跳过启动上下文或限制输出。
- **Prompt Cache 共享参数**：`contentGenerator.ts:66-82` 定义 `PromptCacheSharingParameters`：`promptCacheSharing` 标记可复用的历史前缀（排除最后一条消息作为缓存断点），`promptCacheSystemOnly` 仅缓存 system prompt，供 OpenAI Responses / OpenAI Chat 等 generator 实现缓存断点；`openaiContentGenerator/prefix-caching.ts`、`openaiResponsesContentGenerator/prompt-caching.ts` 具体处理各协议缓存标记。
- **推理/思考与工具解析**：`core/` 下有 `deepseek-reasoning.ts`、`anthropic-reasoning.ts`、`gemini-reasoning.ts`、`kimi-reasoning.ts` 处理不同模型的思考字段；`openaiContentGenerator/taggedThinkingParser.ts`、`streamingToolCallParser.ts` 处理带标签思考与流式工具参数；`xml-tool-call-fallback.ts` 支持 XML 形式工具调用回退。
- **多模态**：`openaiContentGenerator/image-budget.ts`、`media-rejection.ts`、`core/inlineMediaLimit.ts`、`modalityDefaults.ts` 控制图片预算和模型模态限制。

### 5.4 M3 可靠性与成本

- **重试**：`utils/retry.ts` 默认 `initialDelayMs = 1500`、`maxDelayMs = 30000`、指数退避；`core/llm-chat-retry.ts` 的 `RetryRouteState` 支持在重试期间重新解析路由（模型/baseUrl/authType 变化时切换），`establishStreamWithRetryEvents` 将重试进度作为流事件发出去；
- **流传输重试白名单**：`core/stream-transport-retry.ts` 定义 `ECONNRESET / ETIMEDOUT / UND_ERR_BODY_TIMEOUT / UND_ERR_CONNECT_TIMEOUT / UND_ERR_HEADERS_TIMEOUT / UND_ERR_SOCKET` 等流传输错误可重试，还识别“已经 200 的 SSE 中收到上游错误帧但没有 HTTP 状态”的情况；
- **限流与容量错误处理**：`utils/rateLimit.ts` / `retryErrorClassification.ts` 区分 rate limit、capacity contention、auth 等；`llm-chat-retry.ts` 计算 rate-limit 重试延迟（含服务端建议）；
- **模型 fallback 链**：`core/llm-chat.ts:6190-6335`

  ```ts
  const fallbackModels = exactRoute || options?.disableModelFallbacks ? [] : self.config.getModelFallbacks();
  ...
  if (fallbackModels.length > 0 && !isUnattendedMode() && !streamYieldedAnyChunk) {
    ...
    if (isFallbackEligible(currentErrorClassification)) {
      for (const fallbackModelId of fallbackModels) {
        ...
      }
    }
  }
  ```
  只在主模型重试耗尽且属于 429/503/529 等容量/可用性错误时切换；最多 3 个 fallback（`config.ts:1872 MAX_MODEL_FALLBACKS = 3`）；fallback 有独立的重试预算；已有部分输出（`streamYieldedAnyChunk`）时不切换，避免拼接出半截回答；每个 fallback 还会查询“本次 turn 的健康账本”跳过已经不可用的路由。
- **用量记录**：`services/usageHistoryService.ts` 扫描会话 JSONL 和遥测事件统计各会话/请求 token 与成本；`loggingContentGenerator` 记录请求/响应 usage；`chatRecordingService` 把 usage 元数据写入会话记录。
- **Abort / 超时**：`core/abortable-provider-stream.ts` 处理可取消流；`llm-chat-stalled-recovery.ts`、`invalid-stream-error.ts` 处理流停滞/无效流；`abortable-provider-stream` 支持用户取消与重试重放。

### 5.5 M4 上下文预算与压缩

**三层阈值**（`qwencli/packages/core/src/services/chatCompressionService.ts:96-331`）：

```ts
export const COMPACT_MAX_OUTPUT_TOKENS = 20_000;
export const DEFAULT_PCT = 0.85;
export const SUMMARY_RESERVE = COMPACT_MAX_OUTPUT_TOKENS; // 20_000
export const AUTOCOMPACT_BUFFER = 13_000;
export const WARN_BUFFER = 20_000;
export const HARD_BUFFER = 3_000;
export const MAX_CONSECUTIVE_FAILURES = 3;
```

`computeThresholds(window, pct, tokenLimit)`（`:296-331`）计算：

- `effectiveWindow = window - 20_000`（给摘要输出留 20k）；
- 自动压缩阈值 `auto = min(min(0.85 × window, effectiveWindow - 13_000), tokenLimit)`；
- 警告阈值 `warn = max(0, auto - 20_000)`；
- 硬阈值 `hard` 在 `effectiveWindow - 3_000` 附近，是最后强制压缩线；
- 连续 3 次自动压缩失败后暂停自动压缩（熔断），直到一次成功的手动压缩重置计数。

**压缩摘要**：`core/prompts.ts:889-940` 的 `getCompressionPrompt()` 要求先 `<analysis>` 草稿，再输出 `<state_snapshot>` 的 9 个 XML 小节（前面系统提示词文档已分析）；`chatCompressionService.ts:569-580` 把基础模板和 `/compress <text>` 用户指令、PreCompact hook 的 `additionalContext`（上限 4000 字符）拼接；摘要写入前会剥离 `<analysis>`（`:622-640`），并用 CJK 字符加权（CJK 字符按 1.5 token/字）估算摘要 token（`:229-252`），用于计算压缩后的 `newTokenCount`。

**压缩触发/恢复**：`LlmChat.tryCompress`（`llm-chat.ts:3124`）在发送前按阈值判断；`client.ts:6896` 的 `tryCompressChat` 包装上下文恢复；支持：
- 手动 `/compress`（最多 3 次尝试，`MANUAL_COMPACTION_MAX_ATTEMPTS`）；
- 自动压缩（达到 auto 阈值）；
- 反应式压缩（服务商报 context overflow 后强制压缩重试，`reactiveRetryBudget` 计算新预算）；
- 压缩后恢复启动上下文/记忆目录：`fitCatalogAfterCompaction`（`llm-chat-window-budget.ts:123`）按窗口剩余空间恢复，放不下时跳过。

**旧工具结果微压缩**：`services/microcompaction/microcompact.ts`

- 配置默认：`clearContextOnIdle.toolResultsThresholdMinutes = 60`、`toolResultsNumToKeep = 5`、`toolResultsTotalCharsThreshold = 500_000`（`config.ts:3547-3556`、`clearContextDefaults.ts:7`）；
- 时间触发 `evaluateTimeBasedTrigger`（`microcompact.ts:344-360`）：距离上次 API 完成超过阈值分钟数后，清理旧的工具结果（默认保留最近 5 条）；
- 字符预算触发：非可压缩工具结果过多时也清理；清理替换为 `[Old tool result content cleared]` 或 `[Old inline media cleared: ...]`，并把清理动作作为可重放的 `microcompaction` edit 记录到会话中（`collectMicrocompactionEdits` / `replayMicrocompactionEdits`），重启后能恢复同样的视图；
- `microcompaction-apply.ts` 在清理后让相关执行缓存失效（如文件读取缓存），避免继续引用已清除的旧结果。

### 5.6 M5 会话存储与缓存

- **会话转录 JSONL**：`services/chatRecordingService.ts` 把每个会话写为 `<项目存储目录>/chats/<sessionId>.jsonl`（`:1630, 1771`；`config/storage.ts` 定义 chats 目录），记录消息、工具调用、usage、压缩/微压缩 edit、模型/审批模式切换等；另有多个 sidecar 文件（title、branch、bookmarks、goal、followup、prompt-time、telemetry 等，`services/session-*-sidecar.ts`）配合会话恢复、列表索引和统计；
- **用量历史**：`services/usageHistoryService.ts` 从 JSONL 转录和 telemetry 汇总用量；`services/session-transcript-persist-scheduler.ts` 负责异步持久化调度；
- **项目上下文/记忆**：`config.ts:5198-5237` 的 `refreshHierarchicalMemory` 加载 `QWEN.md`、`AGENTS.md` 层级记忆；`services/memory-bootstrap-cache.ts`、`memory/request-context.ts` 处理记忆目录快照和压缩后的恢复；
- **缓存**：`ContentGenerator` 的 `promptCacheSharing` / `promptCacheSystemOnly` 及 OpenAI/Responses 的 prefix-caching 实现；系统提示分层顺序 (`stable → context → volatile`) 也是为缓存前缀服务（见系统提示词文档）。

### 5.7 qwencli 小结

| 维度 | 实现 |
|---|---|
| M1 模型接入 | `ContentGenerator` 统一接口；OpenAI Chat/Responses、Anthropic、Gemini、Vertex、Qwen OAuth/订阅等协议；`TokenLimits` 内置模型窗口/输出限制表 |
| M2 请求构造 | `LlmChat.sendMessageStream` 驱动；`clampOutputTokensToWindow` 保证 prompt+输出 ≤ 窗口；多协议转换器处理多模态/推理/工具调用；`promptCacheSharing` 标记缓存断点 |
| M3 可靠性与成本 | 指数退避重试 + 路由刷新；流传输错误白名单；429/503/529 触发最多 3 个 fallback 模型；usageHistoryService 统计用量；流停滞恢复 |
| M4 预算与压缩 | 三阈值 warn/auto/hard（85%、-20k、-13k 等）；20k 摘要预留；9 段 XML 摘要；压缩后恢复启动上下文；旧工具结果按 60 分钟/5 条/500k 字符微压缩 |
| M5 存储与缓存 | 每会话 chats/<id>.jsonl + 多种 sidecar；QWEN.md/AGENTS.md 层级加载；promptCacheSharing/prefix caching；微压缩 edit 可重放 |

---

## 6. deepseek-harness

### 6.1 一句话概括

deepseek-harness 把模型调用抽象成 `LlmRuntime` + `LlmAdapter` 插件体系（自带 DeepSeek Messages API 适配器和基于 pi-ai 的多协议适配器），把“上下文压力”建立在可重放的 `TokenMeter` 投影之上，压缩由可插拔的 `compaction-basic` + `tool-result-pruner` + `image-offload` 完成；会话本质是一个事件日志，持久化后端可选 JSONL（zstd 压缩）或 SQLite。

### 6.2 M1 模型接入与配置

- **适配器运行时**：`deepseek-harness/packages/llm/llm/src/index.ts` 定义 `LlmAdapter` 抽象和 `LlmRuntime` 服务：provider 注册、模型信息解析（`contextWindow`、`defaultMaxTokens`、模态等）、`stream(options)` 统一流接口；`resolveModelInfo` 为压缩/预算提供模型容量信息；
- **DeepSeek Messages 适配器**：`packages/llm/llm-deepseek/src/adapter.ts:22` 的 `DeepSeekAdapter` 直接调用 DeepSeek Messages API（`/messages`，SSE 流）：

  ```ts
  export class DeepSeekAdapter<C extends Connection = Connection> extends LlmAdapter {
    override providerRetryPolicy(_provider: string) { return this.dependencies.options().retryPolicy }
    ...
    private async * generate(options: GenerateOptions<string>, connection: C): AsyncGenerator<StreamChunk> {
      ...
      using watchdog = idleWatchdog(signal, connection.streamIdleTimeoutMs, 'MESSAGES_IDLE')
      ...
    }
  }
  ```
  使用 `idleWatchdog` 做流空闲超时；认证由 `resolveAuth` 动态解析，凭据撤销会主动取消请求；支持 Files API（`prepareFileIds` / `DeepSeekFileStore`）与内联图片回退；
- **基于 pi-ai 的多协议适配器**：`packages/llm/llm-pi-ai/src/provider.ts:34-49` 把配置 route 映射到 pi-ai 的协议工厂：

  ```ts
  const PROTOCOLS: Readonly<Record<string, () => ProviderStreams>> = {
    'openai-completions': openAICompletionsApi,
    'openai-responses': openAIResponsesApi,
    'anthropic-messages': anthropicMessagesApi,
    'google-generative-ai': googleGenerativeAIApi,
  }
  ```
  另外 `llm-deepseek-api-key` / `llm-deepseek-account` 提供 DeepSeek API Key 和账号认证两种接入方式；
- **用量类型**：`packages/llm/llm/src/types.ts:175-195` 定义 `TokenUsage`（input/output/total/cacheRead/cacheWrite/reasoning，明确说明 input 是未缓存部分，三部分互斥，计费输入为三者之和）；
- **模型信息**：`LlmModelContext { contextWindow }`、`LlmModelInfo`（`types.ts:369-398`）由适配器提供，供 token-meter 和压缩判断使用。

### 6.3 M2 请求构造与调用

- **请求规范化**：`packages/llm/llm-deepseek/src/serialize.ts:58` 的 `serialize()` 把内部消息转成 DeepSeek Messages API 的 JSON body：
  - 消息角色映射：`system` 合并进顶层 `system`（或在 `systemPromptUpdate: 'in-history'` 模型上按系统更新消息插入），`developer` 消息带 `tool_addition` / `tool_removal` 工具变更引用，`tool` 结果转成 `tool_result` 并校验 tool_call id 一一配对；
  - assistant 的 `reasoning` 转成 `thinking` 并携带 replay 的 `signature`，`tool-call` 转成 `tool_use`；
  - 请求尾部设置 `stream: true`、`max_tokens`、`thinking: { type: enabled/disabled }`、`output_config: { effort: low/high/max }`、`system`、`tools` 等（`serialize.ts:150-170`）；
  - 图片：优先走 Files API 上传/引用，失败或不允许时回退内联 base64（`adapter.ts:116-130`），并生成请求图片定价信息（`imagePricing`）。
- **流式协议**：`adapter.ts:70-155` 用 `fetch` POST SSE，`parseSse` + `translate` 转成统一 `StreamChunk`；同时记录 `AssistantStream` 的紧凑时间化 chunk（`packages/llm/llm/src/assistant-stream.ts`），用于持久化回放和首 token 时间统计；
- **pi-ai 流翻译**：`packages/llm/llm-pi-ai/src/stream.ts:24-35` 的 `mapUsage` 把 pi-ai 的 usage 转成 Harness 的 `TokenUsage`（pi-ai 已把 reasoning 折入 output，Harness 保留 totalTokens 和 cache 字段）；`classifyPiAiError`（同文件 ~60-100 行）把 pi-ai 的文本错误分类成 AUTH / RATE_LIMIT / INVALID_REQUEST / SERVER / TRANSPORT / QUOTA_EXCEEDED / CONTEXT_WINDOW_EXCEEDED 等；
- **多模态/图片预算**：`request-images.ts`、`llm-deepseek/src/images.ts` 与 `compaction-image-offload` 协作，计算每个请求图片的视觉 token 并在预算不足时把最旧的图片标记为 `offloaded`（只保留占位文本）；
- **结构化输出**：`packages/subagent/subagent/src/structured.ts:20-29` 给需要 JSON Schema 结果的子 Agent 挂一个 `structured_output` 工具和提示段（在子 Agent 文档中已提及），模型调用层负责把它作为普通工具调用分发。

### 6.4 M3 可靠性与成本

- **可重试策略**：`packages/llm/llm/src/retry-policy.ts` 定义 `ResolvedRetryPolicy`（`always` 无限重试或 `maxRetries` + 可重试错误码集合、`initialDelayMs`、`maxDelayMs`、`jitterRatio`）；每个 provider 可单独配置 retryPolicy；
- **持久化重试状态**：`packages/llm/llm-retry/src/index.ts` 把每次重试记录为 `llm/retry` 会话事件，并用 `sessionProjections` 维护 `{ retry, retryId }`，使重启后不会忘记已重试次数；等待使用 `cancellableDelay` 支持取消；延迟实现：

  ```ts
  function localDelay(config, retry, random) {
    const exponent = Math.min(retry - 1, 1024)
    const exponential = Math.min(config.initialDelayMs * 2 ** exponent, config.maxDelayMs)
    const jitter = 1 - config.jitterRatio + 2 * config.jitterRatio * random()
    return Math.min(exponential * jitter, config.maxDelayMs)
  }
  ```
  支持“正常有限重试”和“always 无限重试（比如长时间任务）”两种模式；
- **错误分类**：`LlmFailure` 带 `code`（AUTH / RATE_LIMIT / TRANSPORT / TIMEOUT / INVALID_REQUEST / SERVER / QUOTA_EXCEEDED / CONTEXT_WINDOW_EXCEEDED 等），由 DeepSeek 适配器 `providerError` 和 pi-ai `classifyPiAiError` 产生；模型选择/fallback 逻辑在 agent 层，通过 `agent/request-error` 扩展点让插件决定 `{ kind: 'retry' }`、换模型或报错；
- **Token 计量**：`packages/llm/token-meter/src/index.ts:86` 的 `TokenMeter` 是 replay-aware 服务：
  - `measure(session, requestHeader)` 按会话表面节点和 provider usage 报价当前请求压力；
  - 估计器 `estimate.ts` 用 `CHARS_PER_TOKEN = 4`、每块 4 token 结构开销、每消息 4 token 角色开销，图片引用按 JSON 结构估算，实际路由图片按适配器 `imageRequestPricing` 报价；
  - 记录 `tokenUsage` 投影和 `contextPressure`（最近一次 provider prompt 大小 + 路由容量），供压缩和 UI 使用；
- **流空闲超时**：DeepSeek 适配器 `idleWatchdog`（`adapter.ts:70`）+ 连接配置 `streamIdleTimeoutMs`，超时归类为 `MESSAGES_IDLE` / `TIMEOUT`；取消统一通过 `AbortSignal` 传给 fetch 和流读取。

### 6.5 M4 上下文预算与压缩

deepseek-harness 的压缩是**插件组合**：

#### （1）核心策略 `compaction-basic`

`packages/compaction/compaction-basic/src/config.ts:20-23, 75-79`：

```ts
const DEFAULT_THRESHOLD_RATIO = 0.8
const DEFAULT_RETAIN_RATIO = 0.16
const headroomTokens = config.headroomTokens ?? 65_536
const thresholdRatio = config.thresholdRatio ?? DEFAULT_THRESHOLD_RATIO
```

`resolveCompactSpec`（`config.ts:153-210`）把策略换算成具体 token 预算：

```ts
const messageBudgetTokens = contextWindow - reservedCompletionTokens;
const pressureBudgetTokens = messageBudgetTokens - policy.headroomTokens;
const thresholdTokens = Math.floor(Math.min(
  contextWindow * policy.thresholdRatio,
  pressureBudgetTokens,
));
const retainTokens = policy.retainTokens === undefined
  ? Math.floor(messageBudgetTokens * policy.retainRatio)
  : policy.retainTokens;
```

即默认在上下文窗口的 80% 且不超过“窗口 − 输出预留 − `headroomTokens`（默认 65,536）余量”时触发压缩；保留最近约 16% 的消息预算原文；`compactionRetries` 与 `maxOverflowRetries` 默认均为 1。

触发点（`compaction-basic/src/index.ts:180-280`）：

- `agent/pre-step`：每次进入新步骤前测量压力，超阈值则压缩；
- **切换模型前**：如果新模型窗口更小，先用旧路由压缩，压不进新阈值就报错保留旧模型（`MODEL_SWITCH_COMPACTION_FAILED`）；
- `agent/request-error`：错误码为 `CONTEXT_WINDOW_EXCEEDED` 时触发 `context-overflow` 压缩并返回 `{ kind: 'retry' }`，最多重试 `maxOverflowRetries`（默认 1）次；
- 手动 `/compact` 通过 `compactNow` 在空闲 agent 上强制压缩（`index.ts:440-490`）。

压缩前先做**无模型的工具结果裁剪**：`tool-result-pruner`（`packages/compaction/compaction-tool-result-pruner/src/config.ts:7-13`）把超过 `thresholdChars = 8192` 的工具结果文本保留头 `headChars = 4096` + 尾 `tailChars = 1024`，中间替换为 `\n\n[... tool result middle pruned ...]\n\n`；这是确定性的、可重放的 session 事件；如果裁剪后仍超阈值，再进行 LLM 摘要。

#### （2）摘要生成（复用原前缀的缓存友好写法）

`packages/compaction/compaction-basic/src/summarizer.ts:28-64`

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
  'Include:',
  '- Current progress and key decisions made',
  '- Important context, constraints, or user preferences',
  '- What remains to be done (clear next steps)',
  '- Any critical data, examples, or references needed to continue',
  ...
].join('\n')

const CHECKPOINT_PREAMBLE =
  'This is an automatically generated checkpoint condensing an earlier span of the conversation to free up context. Treat the captured context as established background and build on it without restating it. Continue the task directly from the messages that follow, without acknowledging this checkpoint.'
```

摘要结果用 `<compacted-summary>...</compacted-summary>` 包装；`compactSurfaceRegion`（`region.ts`）只压缩“当前会话表面（surface）”中选中的区间，保留最近 tail 预算，并保证不切断 assistant tool_call / tool_result 配对（`toolPairingBalancedBefore`）；摘要必须比被替换内容更小才会提交（`region.ts:426` 的检查）；压缩记录是可重放的 `compaction` 事件对（start/end）并带 durability flush。

#### （3）图片卸载

`packages/compaction/compaction-image-offload/src/image-offload.ts`：当请求超过图片预算或压缩需要时，`offloadOldestImages` 按请求顺序把最旧的输入图片标记为 offloaded，模型看到的是占位文本，原图片仍留在会话里，避免反复发送大图。

### 6.6 M5 会话存储与缓存

- **事件日志会话模型**：Session 由 `Header + 有序事件日志` 组成；`packages/session/session-format/src/types.ts:16-31`：

  ```ts
  export interface SessionFormatHeader extends SessionFormatJsonObject {
    readonly version: number
    readonly id: string
    readonly createdAt: number
    readonly cwd?: string
    readonly parentSession?: string
    readonly isSeeded: boolean
    readonly origin?: 'subagent' | 'side' | 'rewind'
    readonly delegationDepth: number
    readonly agentPreset?: string
  }
  ```
  所有状态（消息、工具结果、usage、压缩事件、系统消息更新、模型选择等）都是带 `seq/time/data` 的事件；上下文不是单独存的“消息列表”，而是从事件日志投影出当前 surface（`packages/session` 的 surface/projection）。
- **持久化后端**：
  - **JSONL**：`packages/session/session-persistence-jsonl/src/index.ts` — 每个会话一个目录，保存 header 和连续事件；采用不可变 generation 文件（`generationLogFilename`），默认 zstd 压缩（`DEFAULT_COMPRESSION = 'zstd'`，文件后缀 `.jsonl.zstd`），带写租约/崩溃恢复/格式迁移校验；
  - **SQLite**：`packages/session/session-persistence-sqlite/src/index.ts` — 每个会话事件一行，支持 SQL 查询、旧版 JSONL 导入、并发读写协调；
  - 会话数据通过 `session-projection`（`packages/session/session-projection/src/index.ts:68-95`）的纯同步 fold 从事件生成当前状态（token 压力、上下文 breakdown、subagent catalog 等），投影结果可缓存（`session-projection-cache`），冷读时可以跳过全量日志。
- **跨会话上下文与缓存**：
  - 上下文插件（`packages/context/*`）分别负责工作目录、文件引用、进度更新提醒、agent-instructions（AGENTS.md）、时间上下文等；AGENTS.md 以 `<system-reminder>` derived history 进入模型，带字节预算；
  - 系统提示和运行时上下文严格分离 Section / Context（见系统提示词文档），进程相关路径不进入稳定 system；
  - 压缩摘要复用原请求前缀（`summarizer.ts` 注释与实现），以保留 provider KV 前缀缓存；
  - 图片 offload 和请求图片定价由 `token-meter` + adapter 的 `imageRequestPricing` 共同决定，避免同一张大图被重复计费或撑爆窗口。

### 6.7 deepseek-harness 小结

| 维度 | 实现 |
|---|---|
| M1 模型接入 | `LlmRuntime` + `LlmAdapter` 插件化；DeepSeek Messages 适配器（含 Files API、idle watchdog）；`llm-pi-ai` 复用 pi-ai 的 4 种协议；认证/模型目录可配置 |
| M2 请求构造 | `serialize` 忠实映射 system/developer/tool/thinking/tool_change；SSE 流 + AssistantStream 紧凑记录；usage 分项（互斥的 input/cacheRead/cacheWrite/output/reasoning） |
| M3 可靠性与成本 | 每 provider 可配重试策略；重试状态持久化到会话投影、可取消；错误码分类 + overflow 重试；TokenMeter 按 provider usage 锚定 + 估算；图片按路由定价 |
| M4 预算与压缩 | 默认 80% 阈值、65,536 余量、16% 原文保留；`compactionRetries=1`、`maxOverflowRetries=1`；工具结果头尾裁剪（8192/4096/1024）；摘要作为最终 user 消息复用 KV 缓存；模型切换前预压缩、溢出后压缩重试；图片 offload |
| M5 存储与缓存 | Header + 事件日志模型；JSONL（zstd、generation、租约）或 SQLite；纯 fold 投影（token/context 等）；context 插件；AGENTS.md system-reminder；压缩复用前缀缓存 |

---

## 7. 横向对比总表

| 维度 | opencode (sst) | Claude Code | pi | qwencli | deepseek-harness |
|---|---|---|---|---|---|
| **M1 模型接入与配置** | Provider 动态加载（内置 + npm AI SDK）；模型目录含能力/窗口/价格；默认/长 header/空闲超时按家族区分 | Anthropic Messages API；窗口 200k（`[1m]`→1M）；最大输出 32k；模型别名 + fallback | 独立 `packages/ai`：70+ provider、多协议（OpenAI/Anthropic/Google/Bedrock 等）；统一 Model/Usage/认证 | `ContentGenerator` 统一 OpenAI Chat/Responses、Anthropic、Gemini、Vertex、Qwen OAuth/订阅；内置 token 限制表 | `LlmRuntime` + 适配器插件；DeepSeek Messages 适配器 + pi-ai 多协议；按 provider 配 retryPolicy |
| **M2 请求构造与调用** | `SessionModelRequest` 组装；媒体按大小裁剪；`outputLimit` 动态算输出；AI SDK usage 映射 | 手动 Beta Messages 请求（thinking/betas/context_management）；流式解析文本/工具/思考签名；失败降级非流式；`cache_control: ephemeral` | 统一 `Context`/`streamSimple`；provider 负责 wire 格式；thinkingSignature 重放；`cacheRetention` | `LlmChat.sendMessageStream`；`clampOutputTokensToWindow`；多协议转换器；`promptCacheSharing` 缓存断点 | `serialize` 映射 Messages/developer/tool_change/thinking；SSE + 紧凑时间化 chunk；Files API/内联图片回退 |
| **M3 可靠性与成本** | 常规 10 次重试（2→10s + Retry-After ≤15m）；不可达 1h 单独预算；超时最多 3 次；一次性只重试未执行；provider 报价优先 | 10 次重试（500ms→32s + Retry-After）；529 连续 3 次切 fallback；400 溢出自动调 max_tokens；缓存读写 token 统计 | 复刻 SDK 重试（429/5xx、Retry-After、0.5→8s 抖动）；错误模式分类；用法/成本分项；CacheStats 统计缓存浪费 | 指数退避 + 路由刷新；流传输错误白名单；429/503/529 最多 3 个 fallback 模型；usageHistory 统计 | 持久化重试状态 + 可取消延迟；provider 级 retryPolicy；LlmFailure 错误码；TokenMeter 估计+usage 锚定 |
| **M4 上下文预算与压缩** | 自动/手动/溢出三种触发；保留 15%（≥16k）；保留最近 15k 原文；后台预计算摘要复用前缀；固定 Markdown 模板；媒体/多模态 token 估算 | 窗口−输出有效空间，20k/13k 阈值；旧工具结果微压缩（保留 3 个，20k/40k 预算）；`gv1` 详细摘要；压缩后恢复 5 文件/50k + Todo | reserve 16384 / keepRecent 20000；usage 锚定 + 3.5 字符/token 结尾估算；结构化 Markdown 摘要 + 文件清单；长度截断检测 | 三阈值 85%/-20k/-13k；20k 摘要预留；9 段 XML 摘要；压缩后恢复启动上下文；旧工具结果按 60 分钟/5 条/500k 字符微压缩 | 80% 阈值 / 65,536 余量 / 16% 保留；`compactionRetries=1`、`maxOverflowRetries=1`；头尾裁剪工具结果（8192/4096/1024）；摘要作为最终 user 消息复用 KV 缓存；模型切换前/溢出后压缩；图片 offload |
| **M5 会话存储与缓存** | SQLite/Drizzle 会话与消息；执行 claim 恢复；Instructions 增量；cache_control/prompt_cache_key | 每会话 JSONL（parent 链）；CLAUDE.md/git 状态走 system-reminder；readFileState 文件追踪；prompt cache 读写统计 | JSONL append-only 树形会话（id/parentId、compaction 条目）；项目指令进系统提示；CacheWarmer 1-token 保温 | chats/<sessionId>.jsonl + 多种 sidecar；QWEN.md/AGENTS.md 层级记忆；微压缩 edit 可重放；prefix caching | Header + 事件日志；JSONL(zstd) / SQLite 后端；纯 fold 投影（token/context）；AGENTS.md system-reminder；压缩复用前缀缓存 |

---

## 8. 共同点与主要差异

### 8.1 五家共同在做的事

1. **输出 token 一定要和上下文窗口联动**：opencode 的 `outputLimit`、qwencli 的 `clampOutputTokensToWindow`、pi 的 `contextWindow/maxTokens`、Claude Code 的溢出自动调 `max_tokens`、deepseek-harness 的 `reservedCompletionTokens`，核心都是保证 `prompt + completion ≤ window`，而不是让 `max_tokens` 写死。

2. **上下文压缩都有“触发—摘要—保留原文”三段式**：
   - 触发：opencode/qwen/deepseek 是比例阈值 + 余量 + 溢出兜底；Claude 是窗口减输出后的固定余量（13k/20k）；pi 是 `reserveTokens` 16384；
   - 摘要：都使用固定结构化输出（Markdown/XML 分节），强调保留文件路径、错误、下一步和未解决的问题；
   - 保留：opencode 15k、pi 20k、qwen/deepseek 按比例保留尾部，Claude 通过恢复最近文件 + Todo 补回关键信息。核心都是“摘要负责全局，尾部负责最近状态”。

3. **旧工具结果先做廉价裁剪，再考虑 LLM 摘要**：
   - Claude Code 微压缩把旧工具结果替换为 `[Old tool result content cleared]`（保留最近 3 个）；
   - qwencli 按 60 分钟/5 条/500k 字符清理旧工具结果；
   - deepseek-harness 用确定性的头尾裁剪（8192/4096/1024）；
   - opencode 在压缩失败时按级别截断工具输出/输入。
   共同原因：工具结果通常是上下文里最“便宜可丢”的部分，清掉比直接让 LLM 总结整段对话划算得多。

4. **Prompt Cache 是一等公民**：
   - Claude Code 用显式 `cache_control: ephemeral`；
   - opencode 后台预计算摘要复用当前前缀，支持 `cache_control`/`prompt_cache_key`；
   - qwencli 有 `promptCacheSharing` 断点和稳定层在前的前缀布局；
   - deepseek-harness 压缩指令放最终 user 消息，保持系统/工具/前缀完全一致以复用 KV 缓存；
   - pi 甚至做了 CacheWarmer 定时用 1-token 请求保活。共同原则：**稳定内容放前面、变更内容往后放、辅助调用尽量复用原前缀类型**。

5. **每家的会话历史都持久化并可恢复**：opencode 是 SQLite，Claude/pi/qwen/deepseek 都使用 JSONL（deepseek 另有 SQLite 后端）；共同的细节是事件/消息带 id/时间/父级信息、允许压缩/摘要作为日志条目追加而不是删除原始记录、恢复时可以从日志重建上下文。

### 8.2 主要差异

| 关注点 | 差异 |
|---|---|
| **模型协议覆盖** | pi 和 deepseek-harness（通过 pi-ai）覆盖最广；qwencli 支持 OpenAI Chat/Responses、Anthropic、Gemini/Vertex 且提供统一接口；opencode 靠 Provider 插件 + AI SDK 灵活扩展；Claude Code 专注 Anthropic Messages（但支持 Bedrock/Vertex 等部署方式） |
| **回退策略** | Claude Code 和 qwencli 内置模型级 fallback 链（Claude 3 次 overloaded 切 fallback；qwen 最多 3 个 fallback 模型）；pi/opencode/deepseek 把重试和换模型更多留给上层/调用方 |
| **压缩强度/复杂度** | qwencli 和 deepseek-harness 的阈值/预算/插件化最复杂（三阈值、模型级 policy、工具裁剪、图片 offload、投影）；opencode 在“后台预计算摘要 + 缓存复用”上非常精细；Claude Code 在“微压缩 + 压缩后文件恢复”上很实用；pi 相对简洁（reserve + keepRecent + Markdown 摘要） |
| **token 估算方式** | 大多采用“最近一次 provider usage 锚定 + 尾部字符/token 估算”；pi 3.5 字符/token，deepseek 4 字符/token + 结构开销，opencode 4 字符/token 并带 15% 误差；qwen 有 CJK 1.5 倍加权和 20k 估算垫片 |
| **会话存储格式** | opencode 用 SQLite（Drizzle）；pi/Claude/qwen 用 JSONL 追加文件（树形/父子链/多 sidecar）；deepseek 事件日志 + 可选 JSONL(zstd)/SQLite 双后端 + 投影缓存 |
| **缓存保温** | pi 独有 CacheWarmer 定时用 1-token 请求保持 prompt cache 不失效；其他项目主要靠固定前缀/断点标记/复用压缩前缀来命中缓存 |

---

## 9. 对实现我们自己 Agent 的启发

如果以后想让 `agent/agent.py` 也具备类似的模型调用/上下文管理能力，按投入产出比可以优先考虑：

1. **Token 预算先做对**：把请求 prompt 估算与模型窗口关联，动态计算输出上限，避免长对话时超过窗口；
2. **旧工具结果清理优先于 LLM 摘要**：简单的确定性裁剪（保留最近 N 条工具结果，或超长截断头尾）就能显著延长可用对话长度；
3. **固定结构化摘要模板**：当确实需要摘要时，明确要求保留“目标 / 已完成 / 进行中 / 下一步 / 相关文件 / 未解决问题”，并在最终回答外单独维护；
4. **稳定前缀优先**：基础提示、工具定义、项目规则放前面；日期、动态上下文放后面，为将来接入支持 prompt cache 的模型做准备；
5. **错误分类重试**：区分可重试（限流/超时/网络）和不可重试（认证/参数错误），并尊重 `Retry-After`，不要简单无限重试。
