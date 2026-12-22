# DeepSeek Agent

基于 LangChain (`create_agent`) + LangGraph 的演示用 Agent，调用 DeepSeek API。

## 目录结构

```text
agent/
├── src/                # 源代码
│   ├── agent.py            # 入口：模型、工具、中间件、父子 Agent 组装与命令行
│   ├── model_runtime.py    # ChatOpenAI 配置与 token 用量统计中间件
│   ├── prompt_builder.py   # 四段式系统提示词组装器
│   ├── workspace_tools.py  # 工作区文件工具与 run_shell
│   └── skills.py           # SKILL.md 技能加载与 skill 工具
├── docs/               # 设计文档与对比分析
│   ├── personal-agent-design-demo.md   # 本项目设计说明
│   ├── system-prompt-comparison.md     # 五款 CLI Agent 系统提示词对比
│   ├── agent-subagent-comparison.md    # 五款 CLI Agent Agent/Subagent 对比
│   ├── model-context-comparison.md     # 五款 CLI Agent 模型调用与上下文管理对比
│   └── tools-skills-comparison.md      # 五款 CLI Agent 工具与技能对比
├── .env                # DeepSeek API Key 与模型配置
├── requirements.txt
└── README.md
```

## 运行

```bash
cd /home/xxf/agent

# 单次提问
.venv/bin/python src/agent.py "计算 (123 + 456) * 789，并告诉我现在几点"

# 交互模式（多轮上下文会保留在当前会话中）
.venv/bin/python src/agent.py
```

## 功能

- **系统提示词**：四段式动态组装（基础人设 / 工具指导 / 环境与项目说明 / 追加要求），外加技能目录；支持 `SYSTEM.md`、`APPEND_SYSTEM.md`、`AGENTS.md`/`CLAUDE.md`
- **子 Agent**：`subagent` 工具调用独立的 LangGraph 子图（`general` 类型），只回传最终回答
- **模型调用与上下文管理**：
  - `InMemorySaver` + `thread_id` 多轮会话记忆
  - `SummarizationMiddleware` 上下文压缩（token 阈值触发）
  - token 用量统计与 `ModelCallLimitMiddleware` 调用次数上限
  - LangGraph 自定义 State：`DemoState.turn_count` + `@after_model`，`run()` 结束打印 `messages` 条数和 `turn_count`
- **工具**：`calculator`、`get_current_time`、`subagent`、`list_directory`、`read_file`、`write_file`、`edit_file`、`run_shell`、`skill`
- **权限审批**：`write_file` / `edit_file` / `run_shell` 执行前通过 `HumanInTheLoopMiddleware` 要求用户确认
- **技能（Skills）**：读取 `.agent/skills/<name>/SKILL.md`，把技能目录注入提示词，模型通过 `skill` 工具按需加载正文

## 技能示例

在运行目录下创建 `.agent/skills/<技能名>/SKILL.md`：

```markdown
---
name: code-review
description: 审查代码中的问题和可改进点
---

这里写技能的完整说明和步骤。
```

启动后模型会看到 `<available_skills>` 列表，任务匹配时调用 `skill` 工具加载完整正文。

## 配置

`.env` 中保存 API Key 和模型配置：

- `DEEPSEEK_API_KEY`：DeepSeek API Key（请妥善保管，勿提交到版本库）
- `DEEPSEEK_BASE_URL`：默认 `https://api.deepseek.com`
- `DEEPSEEK_MODEL`：默认 `deepseek-chat`（也可改为 `deepseek-reasoner`）
- 可选：`MODEL_TEMPERATURE`（默认 `0`）、`MODEL_TIMEOUT`（默认 `60` 秒）、`MODEL_MAX_RETRIES`（默认 `2`）、`MODEL_MAX_TOKENS`
- 可选：`CONTEXT_TRIGGER_TOKENS`（默认 `48000`，触发摘要的 token 阈值）、`CONTEXT_KEEP_MESSAGES`（默认 `8`，摘要后保留最近消息数）

从零重建环境：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

更详细的设计说明见 [docs/personal-agent-design-demo.md](docs/personal-agent-design-demo.md)。
