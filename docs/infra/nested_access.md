# 嵌套布局(L1)的访问方式

规则:每个引擎用它自己的原生 JSON 或嵌套类型函数展开 `steps`,展开写成视图 `steps`;16 条查询都不针对布局单独改写。查询只引用三个关系 `runs`、`steps`、`steps_text`(见 `trajectory_schema.md`),L1 与 L2 的差别只在这三个关系怎么定义。

## 表结构

L1 的表 `runs_nested` 在所有引擎里一致:run 的标量属性(`run_id`、`source`、`agent_type`、`framework`、`model`、`task_id`、`resolved`、`reward`、`status`、`meta_json`、`n_steps`、`n_tool_calls`)是普通列,只有 `steps` 一列是嵌套的。

| 引擎 | `steps` 列类型 | 索引 |
|---|---|---|
| DuckDB | `STRUCT(step_idx, role, kind, text, tool_name, tool_args)[]` | 无(数据按 `run_id` 排序写入) |
| ClickHouse | `Array(Tuple(step_idx Int32, role String, kind String, text Nullable(String), tool_name Nullable(String), tool_args Nullable(String)))`,`ORDER BY run_id` | 排序键 |
| PostgreSQL | `jsonb` | `run_id` 主键;GIN 索引只作消融:`CREATE INDEX ... USING gin (steps jsonb_path_ops)` |
| SQLite | JSON 文本 | `run_id` 主键 |
| Parquet(DuckDB 直读) | `list<struct>` | 无 |
| JSONL + zstd | 一行一个 run 的 JSON 文档 | 无,用 Python 扫描 |

## 展开视图(代码:`harness/engines/*.py`)

| 引擎 | `steps` 视图的 FROM 部分 |
|---|---|
| DuckDB、Parquet | `FROM (SELECT run_id, unnest(steps) AS s FROM runs_nested)`,字段取 `s.step_idx`、`s.role`… |
| ClickHouse | `FROM runs_nested ARRAY JOIN steps AS s`,字段取元组位置 `s.1`…`s.6` |
| PostgreSQL | `FROM runs_nested d, LATERAL jsonb_array_elements(d.steps) AS e(s)`,字段取 `e.s->>'role'` 等,`step_idx` 转 `integer` |
| SQLite | `FROM runs_nested d, json_each(d.steps) e`,字段取 `json_extract(e.value,'$.role')` 等 |
| JSONL + zstd | 没有 SQL;每条查询的 Python 版本遍历文档的 `steps` 数组 |

`runs` 视图是 `runs_nested` 的普通列投影,不解析 JSON。`text_len` 在视图里算:`length(s.text)`(ClickHouse 用 `lengthUTF8`)。`steps_text` 等于 `steps`。

## 每条查询用哪种形式

| 查询 | 使用的关系 | 展开 `steps` |
|---|---|---|
| Q01、Q02 | `steps_text`、`steps`(按 `run_id` 过滤) | 是;`run_id` 谓词是否在展开前下推 UNVERIFIED(未逐引擎看执行计划) |
| Q03、Q04、Q07、Q16 | 只用 `runs` | 否 |
| Q05、Q06、Q10 | `steps` 与 `runs` 连接 | 是,全部 run |
| Q08、Q09 | `steps`(`kind='tool_call'`),窗口函数 `LEAD`/`LAG` | 是,全部 run |
| Q11、Q12、Q13、Q14、Q15 | `steps_text`(含 `text`) | 是,全部 run |

- 没有逐查询的调优:不加提示、不改写连接顺序、不为单条查询建索引。
- 同一份 SQL 文本在 L1 与 L2 上只有视图定义不同;在引擎之间只有 `harness/engines/base.py` 里的四个宏(子串匹配、字符长度、截取、转双精度)不同。
- 变更记录:冒烟的第一版把 PostgreSQL 与 SQLite 的整个 run 存成一个 `jsonb` 或 JSON 文本文档,`runs` 视图从文档里取标量。这使 `runs` 与 `steps` 的连接对每一行重复解析整个文档(SQLite L1 的 Q05 为 221 秒,PostgreSQL L1 的 Q13 为 40 秒)。现在标量是普通列,只有 `steps` 是 JSON,这也是 DuckDB 与 ClickHouse 的结构。整文档 `jsonb` 不再作为 L1 的一种,留作可能的消融。
