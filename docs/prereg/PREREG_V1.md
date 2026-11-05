# PREREG v1 · ICDE2027-5 智能体轨迹的存储与查询(EAB)

- 写于 2026-10-21(LA),作者。基点:分支 `infra/c-trajectory`(设施报告 `docs/infra/INFRA_REPORT.md`,来源 `docs/infra/sources.md`,统一格式 `docs/infra/trajectory_schema.md`,嵌套访问 `docs/infra/nested_access.md`)。
- 本文件合并之前:不在登记数据(开发子集之外的轨迹)上对任何查询计时。为估算占用而做的全量装载记录了字节数、装载耗时与装载峰值内存(§0 披露),没有计任何查询时间。
- 登记代码以代码标识固定(`harness/` 的 git 树哈希与 `requirements.lock`、`data/splits/dev_runs.json`、来源清单的 blob 哈希合成),由修正案 A0 写进已提交的 `docs/prereg/REGISTERED_CODE_ID`;计时脚本在代码标识不符时拒绝运行。A0 只能写入:代码标识、各引擎的放大倍数 k(由占用估算决定,见 §3)、计时机器的核编号、带参数查询的参数文件(见 §2)、块顺序的计划文件(见 §3)、本文件合并提交的 sha(`prereg_commit`,登记计时的 `PREREG_MERGED` 必须等于它);这些值同时写进 `docs/prereg/A0.json`,登记计时逐项核对，不符即拒绝运行。A0 必须在第一个登记计时块之前合并。

## 0. 登记前已见的数据(披露)

- 全部 9 个来源的条数、步数与字节数(`docs/infra/source_stats.json`)。
- 开发子集(`data/splits/dev_runs.json`,种子 900,2,020 条轨迹、130,262 步)上的计时,全部只在开发子集上:
  - 16 条查询的两版冒烟(单次、负载未控制;`docs/infra/disclosure_dev_timings.md`)。第一版嵌套布局按整份文档存 JSON,耗时量级为 SQLite L1 Q05 约 221 s、PostgreSQL L1 Q13 约 40 s;看到这些数之后改了嵌套访问规则(`docs/infra/nested_access.md`:运行属性为普通列,只有 steps 是 JSON)。第二版(现行代码)对应为 1.54 s 与 2.61 s,规范化布局最长 2.21 s。
  - 19 条查询的全量冒烟(`results/3090/smoke_dev_all19.json`)与两次 5 轮计时演练(`results/3090/timing_dev_rehearsal.jsonl`、`timing_dev_rehearsal_run1_concurrent.jsonl`)。Q17–Q19 的定义与参数规则(提交 810c8f9)在这些演练之后写定。
  - 按开发子集的中位数套用 §5 判据:P1 的 8 条查询中 0 条达到 5 倍(比值 0.32–3.78);P3 两侧都不成立(PostgreSQL 1/19、SQLite 3/19 达到 10 倍;DuckDB 8/19、ClickHouse 10/19 在 2 倍内)。P2 不成立(最快行存组合与全体最快组合之比:Q01 为 1.42,Q02 为 2.10,要两条都 ≤ 2);P7 成立(Q17–Q19 的列存对行存比值为 0.33、6.3、5.7,3 条中 2 条 ≥ 5)。开发子集只有 100% 规模点的约 1%,§5 的预测针对 100% 规模点。
- 开发子集上 L3 去重布局的占用(Parquet 26.0 MB 对 L2 15.8 MB;DuckDB L3 比 L2 小 12%)。
- 全量装载(100% 规模点,登记数据)的占用、装载耗时与装载峰值内存(`results/3090/sizes_s100.jsonl`、`results/second host/sizes_full*.jsonl`、`docs/infra/INFRA_3090.md` §5)。其中 L3 对 L2 的占用变化已知:DuckDB −29.8%、SQLite −24.3%、PostgreSQL −12.9%、ClickHouse +10.6%、Parquet +36.8%。因此原 P4(去重省空间)不再作为预测,X1 的占用部分也不再作为预测,两者在正文作为登记前已测的描述性结果报告(见 §5)。

## 1. 研究问题

- RQ1 哪类查询由哪种设计决定:行存还是列存、嵌套还是规范化、是否去重、是否有全文索引。
- RQ2 数据规模增长时各引擎与布局的变化。
- RQ3 存储占用与摄入开销,以及与查询性能的权衡。
- RQ4 harness 自改进所需的轨迹诊断查询(按任务取全部轨迹、按失败模式聚合、按步骤记成本)在各引擎与布局上的代价。

## 2. 数据与查询

| 项 | 定义 |
|---|---|
| 来源 | 5 个主来源(nebius_sweagent、rebench_openhands、tau_agentsuite、webarena_infinity、gelato_osworld)与 4 个补充来源(swegym_openhands、sweagent_s3、tau_sierra、sql_react);下载文件的 sha256 见 `docs/infra/source_manifests/` |
| 登记数据 | 开发子集之外的全部轨迹 |
| 规模点 | 合并语料的 1%、10%、100%(按轨迹 id 哈希确定性抽取),以及合并语料的 k× 副本(轨迹 id 改写;k 按引擎在 A0 写死) |
| 引擎 | DuckDB 1.5.6、SQLite 3.53.1(3090 项目环境 Python 3.10.21(uv 独立构建)自带;JSON1、FTS5)、PostgreSQL 16.2、ClickHouse 26.8.32.14、Parquet(由 DuckDB 读)、JSONL+zstd(Python 扫描) |
| 布局 | L1 嵌套(每个引擎用 `nested_access.md` 写定的原生 JSON 访问方式,不按查询调优);L2 规范化(运行表、步骤表);L3 规范化 + 消息内容寻址去重 |
| 索引 | 只有主键;全文索引与 PostgreSQL 的 jsonb GIN 索引只作消融 |
| 查询 | Q01–Q19(`harness/queries/defs.py`),八类:A 点查、B 元数据过滤、C 聚合、D 步骤序列、E 全文、F RL 数据筛选、G 溯源、H harness 诊断。带参数的查询(Q01、Q02、Q03、Q15、Q17)的参数在 A0 中从 1% 规模点(s001;s001 ⊂ s010 ⊂ s100)按 `harness/queries/params.py` 的规则抽取一次,随机抽取一律用种子 0,写成参数文件,三个规模点与 k× 副本共用;Q17 的候选任务为 100% 规模点上至少 5 条运行、且在 s001 中至少有 1 条运行的 task_id |
| H 类定义 | Q17 按任务取全部轨迹:给定一个 `task_id`(从至少有 5 条运行的任务中抽取),返回该任务全部运行的每一步(run_id、step_idx、kind、tool_name、text 前 60 字符),按 run_id、step_idx 排序。Q18 按失败模式聚合:失败模式定义为(最后一个 tool_call 步的 tool_name,最后一步的 kind,status),对 `resolved = 0` 的运行按(source、framework、失败模式)计运行数与平均步数,取运行数前 50。Q19 按步骤记成本:成本定义为紧跟在 tool_call 之后的 observation 步的 text 字符数,按(source、tool_name)计次数、总和、均值与最大值。Q17 按 task_id 字符串识别任务,不分来源;Q18 只计 `resolved = 0` 的运行(`resolved` 为空的不计),没有 tool_call 的运行其 tool_name 记为空,仍计入;Q19 的"紧跟"取字面(连续多个 tool_call 时只有最后一个与其后的 observation 配对),无文字的 observation 记 0 字符。三条只用精确聚合,不用近似分位数。三条的代码在本文件合并前写进 `harness/queries/defs.py`,并与 Python 参考实现在开发子集上核对一致 |
| 正确性 | 每条查询在每个规模点上,各引擎与布局的结果必须与 Python 参考实现相同;不同即记为该组合的缺陷,该格不进性能比较,并在正文报告 |

## 3. 计时协议

- 机器:3090 主机(Xeon Gold 5218R,2 路,NUMA 节点 0 为逻辑核 0–19、40–59)的 NUMA 节点 0 上 16 个逻辑核(A0 写入核编号,`taskset` 绑核;3090 没有 numactl,内存不强制绑定,每块记录 numastat),内存上限 48 GB(节点 0 约 62 GB),磁盘上限 400 GB(`/data/run/ICDE2027-5`);`/data` 空闲 < 200 GB 或主机可用内存 < 16 GB 时暂停。改用 3090 的原因:second host 的 `/data` 在 2026-10-23 只剩 26 GB,低于本稿所需。同机的 GPU 作业(another project PROCTOR 的 vLLM 服务)绑在 NUMA 节点 1 的核上;每个块开始前记录主机上其他进程的 CPU 与内存占用。
- 干扰规则(块级):每个块记录不属于本计时进程树的 CPU 占用(块内平均核数)与 `/dev/sda` 读写字节(设备总量减去本进程树的读写)。块内他人读写平均 > 20 MB/s,或 NUMA 节点 0 逻辑核(0–19、40–59)上的他人 CPU 平均 > 4 核时(节点 1 上的 PROCTOR 不计入 CPU 判据,但其读写计入 `/dev/sda` 判据),该块作废,在全部块之后重跑一次;重跑仍超限则保留重跑结果并标记,正文报告标记块的个数与所在格。作废与重跑都写入产物。
- 暂停规则:主机守护只在两次查询之间暂停(主机可用内存或 `/data` 空闲越限时;负载只在块开始前检查，见下),不在查询进行中暂停;每次暂停的起止与原因写入产物。计时进程树的内存超过 48 GB 时立即终止,该块记为失败,在全部块之后重跑一次。1 分钟负载 > 16 时在块开始前等待;等待超过 2 小时则该块移到计划末尾,不跳过。
- 装载:登记计时开始前删除登记前的全部引擎目录(§0 的全量装载),每个(引擎, 布局, 规模)在登记运行中重新装载;摄入时间只取登记运行的装载。装载完成以行数核对写入完成标记,标记缺失或行数不符的目录不计时。
- 引擎内存:查询期每个引擎的内存预算 32 GB——DuckDB `memory_limit=32GB`(DuckDB 按 1000³ 字节计，约 29.8 GiB);ClickHouse `max_server_memory_usage` = 32 GiB(34,359,738,368 字节)(装载期 40 GB,只影响摄入时间,正文写明);PostgreSQL `shared_buffers=8GB`、`effective_cache_size=24GB`、`work_mem=256MB`;SQLite `cache_size` 8 GiB;Parquet 与 JSONL 由 DuckDB 或 Python 读,用同一 DuckDB 设置。并行线程数取绑核数 16(DuckDB `threads`、ClickHouse `max_threads`),PostgreSQL 的并行设置取默认;其余设置(含 ClickHouse 的 mark cache)取引擎默认,并写入产物。
- 每个(引擎, 布局, 规模)块:重启引擎;每条查询第一次运行记为"冷"(冷指引擎重启后的第一次运行;没有 root 权限,不清操作系统页缓存);再 1 次预热、5 次计时,取中位数(同时记最小、最大)。计时只含查询执行与取回结果行;结果规范化与摘要哈希在计时之外。全部块只跑 1 轮,块的顺序在 A0 的计划文件里写死,同一规模点内按固定顺序交替引擎。中断后续跑:已完成的块跳过,未完成的块整块重跑,不追加重复记录。
- 每个块开始前记录 1 分钟负载与其他租户的 CPU 占用;负载 > 16 时暂停等待。
- 单次查询超时 600 s,记为超时,不重跑。
- 指标:查询墙钟时间、峰值 RSS、磁盘占用(引擎自报与 `du`)、摄入时间。
- k 的规则:在磁盘上限内能装下的最大整数倍(上限 4);装不下 1× 的组合只在能装下的规模点上报告。

## 4. 消融

| 编号 | 内容 |
|---|---|
| X1 | L3 去重对 L2:查询时间(占用在登记前已测，只作描述，见 §0) |
| X2 | 全文索引开/关(SQLite FTS5、PostgreSQL GIN 三元组、ClickHouse 跳数索引) |
| X3 | 压缩:Parquet zstd / snappy / 无;ClickHouse LZ4 / ZSTD |
| X4 | PostgreSQL 嵌套布局加 jsonb GIN 索引 |

- X1–X4 只在 100% 规模点上做(P5 的规模点);X2、X3 只在 L2 上做,每个变体跑全部 19 条查询。基准块(无变体)在 1%、10%、100% 与 k× 副本四个规模点上都要有;计划文件缺任一必需格即拒绝运行。X2:SQLite FTS5 虚表;PostgreSQL 在 `text` 上建 `pg_trgm` 的 GIN 三元组索引;ClickHouse 在 `ifNull(text,'')` 与 `lower(ifNull(text,''))` 上建 `ngrambf_v1(3, 262144, 2, 0)` 跳数索引(ClickHouse 不允许在 Nullable 列上建 n-gram 索引,查询相应改写为 `ifNull`)。PostgreSQL 16.2 的 `pg_trgm` 若在 A0 之前装不上 3090,X2 与 P5 不含 PostgreSQL,A0 写明。
- X3:Parquet 用 zstd(基准块)、snappy、无压缩三种文件(`harness/engines/prep` 按 `--compression` 生成);ClickHouse 用 LZ4(基准块)与 `ZSTD(1)`。

## 5. 登记的预测与判据(100% 规模点,中位数)

| 编号 | 预测 | 判据 |
|---|---|---|
| P1 | 聚合、序列与筛选查询由列存决定 | Q05–Q10、Q13–Q14 共 8 条中,≥ 6 条的最快列存组合(DuckDB 或 ClickHouse,L2)比最快行存组合(PostgreSQL 或 SQLite,L2)快 ≥ 5 倍 |
| P2 | 点查行存不吃亏 | Q01、Q02 两条都满足:最快的 PostgreSQL 或 SQLite L2 组合不慢于全体最快组合的 2 倍 |
| P3 | 嵌套布局的代价取决于引擎 | PostgreSQL 与 SQLite 中,≥ 50% 的(引擎, 查询)对满足 L1 比 L2 慢 ≥ 10 倍;DuckDB 与 ClickHouse 中,≥ 50% 的对满足 L1 不慢于 L2 的 2 倍 |
| P4 | (撤回)去重省空间 | 不作为预测:100% 规模点的 L3/L2 占用已在登记前测得(§0),正文作为描述性结果报告;原判据为"5 个落盘引擎中 ≥ 3 个的 L3 占用比 L2 小 ≥ 20%",已知为 2/5 |
| P5 | 全文查询由索引决定 | Q11、Q12 在有全文索引的引擎上比同引擎无索引快 ≥ 10 倍 |
| P6 | 列存随规模近线性 | DuckDB 与 ClickHouse L2 上,Q05–Q10、Q13–Q14 从 10% 到 100% 的耗时比 ≤ 12 的查询占 ≥ 75% |
| P7 | harness 诊断查询由列存决定 | Q17–Q19 共 3 条中,≥ 2 条的最快列存组合(DuckDB 或 ClickHouse,L2)比最快行存组合(PostgreSQL 或 SQLite,L2)快 ≥ 5 倍 |

处置:全部预测都按读数如实报告;只有成立的预测可写进摘要与贡献列表;不成立的写成"与预期相反的发现",并给出原因分析。任何预测不成立都不改变是否投稿(EAB 的价值在测量本身);若测量本身不完整(超过 1/4 的格因超时或缺陷缺失),向用户报告,给出补实验或缩小范围两条路并写明推荐。

## 6. 交付清单

- 必要性/消融读数:X1–X4,由脚本从计时产物生成。
- 本稿无定理。
- 正文每个数字有产物键:计时 JSONL → 聚合 JSON → 宏(`scripts/gen_macros.py`);聚合器遇重复(引擎, 布局, 规模, 查询, 运行序号)报错退出;读出脚本在全部登记块完成前拒绝运行,运行期间只看完成计数。
- 复现材料:全部转换、装载、查询与计时代码公开;原始轨迹按各来源许可给下载脚本与 sha256,不重新分发许可不明的数据。
