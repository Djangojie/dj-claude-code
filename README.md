# DJ Claude Code

DJ Claude Code 是本地编码助手。它可以读取项目、写文件和执行终端命令。
写文件和运行命令默认需要用户批准。
进程在审批时退出后，可以从同一轮任务接着跑。
已经保存结果的工具调用会被跳过。

项目基于 [KamaClaude](https://github.com/youngyangyang04/KamaClaude)。
原作者和许可证见 [LICENSE](LICENSE)。

## 启动

| 项目 | 要求 |
|---|---|
| Python | 3.12 |
| 依赖管理 | [uv](https://docs.astral.sh/uv/) |
| 模型 | Anthropic 服务密钥 |
| 默认模型 | `claude-sonnet-4-6` |

```bash
git clone https://github.com/Djangojie/dj-claude-code.git
cd dj-claude-code
uv sync
```

把 `.env.example` 复制为 `.env`。
填入 `ANTHROPIC_API_KEY`。
按需设置 `KAMA_LLM_DEFAULT_MODEL`。
启动时无需单独运行后台服务。

```bash
uv run dj-claude run "读取项目配置，说明依赖，并把结论写到 analysis.md"
```

终端会显示运行编号。
待审批时，输入 `y` 放行本次调用。
按回车表示拒绝。
若终端进程退出，在**原工作目录**执行：

```bash
uv run dj-claude resume <RUN_ID>
```

已结束的运行会显示保存的结果。
如果提示 `Needs confirmation`（结果待确认），
请先检查文件或命令是否已产生预期的变化。
这一版会停在该调用，不会自动重试。

## 架构

```mermaid
flowchart LR
    CLI[终端入口] --> Runner[组装运行环境]
    Runner --> Loop[模型与工具执行循环]
    Loop <--> Model[模型服务]
    Loop --> Tools[权限检查与工具执行]
    Tools -->|申请审批| CLI
    CLI -->|审批结果| Tools
    Loop <--> Checkpoint[(运行快照)]
    Runner --> Events[事件日志]
```

| 模块 | 职责 |
|---|---|
| [终端入口](src/kama_claude/cli/dj.py) | 启动、审批、按运行编号恢复 |
| [执行循环](src/kama_claude/core/loop.py) | 请求模型、按顺序调用工具、写回结果 |
| [工具入口](src/kama_claude/core/tools/invocation.py) | 校验参数、等待审批、限时执行 |
| [运行快照](src/kama_claude/core/checkpoint.py) | 保存上下文、待执行调用与执行状态 |
| [事件记录](src/kama_claude/core/events/writer.py) | 记录调用、审批和运行事件 |

### 为什么恢复时不会重跑已完成的步骤

运行快照保存在 SQLite（本地数据库）中。
每个工具完成后，结果与下一条待办一起提交。
重启时，执行循环从剩余的调用继续。
模型可以看到先前已保存的结果。

有外部影响的工具会先登记“执行中”，再真正动手。
若进程在登记后退出，系统会要求核实实际结果。
同一运行编号也只能被一个进程接管。
这两条规则一起防止恢复时盲目重跑。

运行数据位于 `~/.dj-claude/runs/<RUN_ID>/`。
快照和日志可能包含提示词、参数和工具输出。
请勿把这些运行数据提交进代码仓库。

### 第一版的使用边界

断点恢复适用于 `dj-claude run` 和 `resume`。
恢复入口提供读文件、列目录、写文件和终端命令。
继承的会话界面、子智能体和外部工具未接入这套恢复机制。
终端命令使用当前用户权限，没有独立的系统沙箱。
结果待确认时，本版没有手动接管后的续跑入口。

## 验证

```bash
uv run pytest -q tests/integration/test_durable_run.py
```

这组测试使用固定模型回复，无需服务密钥。
它会启动独立进程，并在预定时点强制停止进程。

| 测试场景 | 通过条件 |
|---|---|
| 工具 A 完成，工具 B 等审批 | 重启后只恢复 B。A 和 B 各执行一次。 |
| 同一审批回复提交两次 | 工具 B 只执行一次。 |
| 工具已产生变化，结果还未提交 | 报告结果待确认。文件里只有一条记录。 |
| 同一运行被同时打开 | 第二个进程不能接管。 |

评测定义参考了两门课的任务设计方法。
[CMU 11-768](https://github.com/cmu-agents/assignment-1)
· [Stanford CS329Z](https://cs329z.stanford.edu/)
