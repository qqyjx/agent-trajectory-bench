# 统一轨迹格式

- 代码:`harness/ingest/common.py`(格式与辅助函数)、`harness/ingest/sources.py`(各来源转换器)、`harness/ingest/export.py`(写统一 Parquet 并统计)。
- 一个来源的一条原始记录转成一个 run;run 里按时间顺序有若干 step。

## 三层关系

```
run (run_id, source, agent_type, framework, model, task_id, resolved, reward, status, meta_json)
  └─ step (step_idx, role, kind, text, tool_name, tool_args)
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `run_id` | 字符串 | `来源:原生键`,全局唯一。键由原始数据的文件名、行号或目录路径组成,下载内容不变时稳定 |
| `source` | 字符串 | 来源名,见 `docs/infra/sources.md` |
| `agent_type` | 字符串 | `coding`、`tool_dialogue`、`web`、`computer_use`、`sql` |
| `framework` | 字符串 | 智能体框架名 |
| `model` | 字符串或空 | 模型名(来源给出时) |
| `task_id` | 字符串或空 | 任务号 |
| `resolved` | 0、1 或空 | 任务是否解决;来源没有判定时为空 |
| `reward` | 浮点或空 | 来源给出的分数 |
| `status` | 字符串或空 | 来源给出的结束状态 |
| `meta_json` | 字符串 | 来源特有的标量元数据(JSON 文本) |
| `n_steps`、`n_tool_calls` | 整数 | 导出时派生 |

| step 字段 | 取值 |
|---|---|
| `step_idx` | 从 0 起连续编号 |
| `role` | `system`、`user`、`assistant`、`tool` |
| `kind` | `message`(文字)、`tool_call`(一次工具调用)、`observation`(环境或工具返回) |
| `text` | message 与 observation 的文字;OSWorld 的 tool_call 里放执行的命令 |
| `tool_name` | tool_call 的工具名;observation 在来源提供时也带工具名 |
| `tool_args` | tool_call 的参数(JSON 文本或原文) |

规则:

- 一条 assistant 消息若同时有文字和多个工具调用,拆成一个 message 步和多个 tool_call 步,顺序与来源一致。
- 所有文字去掉 NUL 字符并替换孤立代理字符(PostgreSQL 不能存 NUL)。其余内容不改。
- 二进制内容(截图、图片)不进格式;原始数据里的图片部分在统计中单独列出,不计入字节数。
- 源数据没有的字段为空,不填默认值。

## 来源特有的映射

| 来源 | 映射要点 |
|---|---|
| `nebius_sweagent` | `ai` 消息 → assistant message,另从其第一个围栏代码块取命令词作 tool_call(`tool_name` = 命令词,`tool_args` = 其余);第一条 user 为任务,之后的 user 为 observation;system 取 `system_prompt` |
| `swegym_openhands`、`rebench_openhands`、`tau_agentsuite`、`tau_sierra` | OpenAI 消息格式:`tool_calls` → tool_call,role `tool` → observation |
| `sweagent_s3` | `.traj`:`history` 前两条为 system 与任务;每个 `trajectory` 项 → thought(message)、action(tool_call)、observation |
| `webarena_infinity` | `history.json` 每步:`model_output` 的评估、记忆、目标、思考 → message(JSON 文本),`action` 列表 → tool_call,`result.extracted_content` → observation;开头加任务指令作 user message |
| `gelato_osworld` | 每步:`reasoning` → message,`name`/`arguments`/`command` → tool_call,`tool_output` → observation |
| `sql_react` | 本仓 G0、G0′ 的 ReAct 轨迹:`start` 的消息、`llm` 回复、`tool` 调用与返回 |

## 物理布局

| 布局 | 内容 |
|---|---|
| L1 嵌套 | 一个 run 一条记录,`steps` 为嵌套数组(Parquet `list<struct>`、DuckDB `STRUCT[]`、PostgreSQL `jsonb`、SQLite JSON 文本、ClickHouse `Array(Tuple)`、JSONL+zstd 一行一 run) |
| L2 规范化 | 表 `runs` 与 `steps`,`text` 与 step 同行 |
| L3 规范化 + 内容寻址 | 表 `runs`、`steps`(只有 `text_hash`,SHA-256 十六进制)、`blobs(text_hash, text)`(全局去重的文字) |

查询只使用三个关系,每个引擎和布局各自定义它们(嵌套布局用视图把数组展开):

- `runs(run_id, source, agent_type, framework, model, task_id, resolved, reward, status, meta_json, n_steps, n_tool_calls)`
- `steps(run_id, step_idx, role, kind, tool_name, tool_args, text_len[, text])`
- `steps_text(...同 steps, text)`:L3 中是 `steps` 与 `blobs` 的左连接,其余布局等于 `steps`

索引选择(基线,消融在登记中定):SQLite 与 PostgreSQL 的 `runs.run_id` 和 `steps(run_id, step_idx)` 为主键;嵌套布局的 `run_id` 为主键;ClickHouse 按 `run_id`(与 `step_idx`)排序;DuckDB 与 Parquet 不建索引,数据按 `run_id` 排序写入。
