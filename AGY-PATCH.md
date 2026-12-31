# agy 写盘问题与补丁

状态（2026-12-31）：agy 1.6.7，已应用 WAL 补丁。脚本 `~/agy-patch/agy-patch.py`，备份 `~/agy-patch/backups/`，验证脚本 `~/agy-patch/verification/`。

## 1. 两个写放大问题

### 1.1 task 日志每秒全量重写（#1641，1.5.31 已修）

1.5.30 及以前，`task.(*taskImpl).LogProgress` 每秒读旧日志、内存拼接、`fs.Path.WriteFile` 全量写回，写放大约等于日志大小 × 1/s。4.04 MB 日志加 2 B/s 涓流输出时，磁盘写入 3.9–4.1 MB/s。

1.5.31 起改为 `fs.Path.Stat` + `fs.Path.AppendFile` 增量追加，结束时 `fs.Path.WriteFile` 写一次。1.5.31 changelog：“append only new UTF-8 output incrementally”。1.6.4–1.6.6 静态确认仍为追加实现。

1.5.30 曾用入口 no-op 压制此函数；1.5.31+ 不应再这样做，否则实时 task 日志尾行丢失。

相关：1.5.32 将原每秒重写的 `jetbox_summaries_proto.pb` 改为 SQLite 存储加周期 checkpoint。

### 1.2 Conversation SQLite WAL 逐块提交放大（#1486，未修）

数据库参数：`journal_mode=wal`、`page_size=32768`、`wal_autocheckpoint=1000`、`synchronous=FULL`。

`commandOutputStreamer.update` 每收到一块命令输出就调用 `publishRunningLocked`，把 step 置 RUNNING 并提交进行中结果。每次提交重写多个 32 KiB 页。1.5.31 只跳过无变化的 step 保存和未变化的索引更新；1.5.32 只处理摘要文件；逐块提交仍然存在。

测量（1.5.30，禁用 1.1 的日志重写后）：2 B/s 涓流输出仍每约 2 s 写入 458,752 B（约 224 KB/s）。1.6.4 未打补丁的会话中观测到 10 s 写 435 MB（约 43 MB/s）突发。

本地修法：将 `(*commandOutputStreamer).update` 内指向 `publishRunningLocked` 的唯一 `call` 的 5 字节替换为 `90 90 90 90 90`。`stop()` 也调用 `publishRunningLocked` 执行最终发布，因此不能 NOP 函数入口。

效果（1.5.30 实测）：涓流期 `write_bytes` 在 8 s 窗口内 Δ=0；最终 `steps/N/output.txt` 与未打补丁运行 sha256 相同；数据库 `integrity_check=ok`。

覆盖范围：`stop()` 的最终发布保留；交互 TUI 的 store 路径（`backgroundTaskLoop` 0.5s → `UpdateShellCommandOutput`）未验证也未修改；streamer `onTimerTick` 防抖定时器未修改。

否决方案：int3-cave 替换 ticker（跳板返回地址在 pclntab 函数范围外，GC 栈扫描可能 `throw("unknown pc")`）；NOP `publishRunningLocked` 入口（破坏最终发布）。

## 2. 补丁脚本

`~/agy-patch/agy-patch.py` 按函数名定位、校验后修改，失败时不写文件：

1. 解析 ELF `.text`（`e_shoff` 在偏移 0x28）。
2. 扫描并校验 Go pclntab magic。
3. 用函数名后缀定位 `(*commandOutputStreamer).update` 与 `publishRunningLocked`。
4. 在 `update` 范围内找唯一的 `E8 rel32` call，目标为 `publishRunningLocked` 的 body。
5. 校验 5 字节的 `E8` 与相对目标后替换为 `NOP5`。
6. 幂等条件：`update` 内无该 call，且只有一处 5 字节 NOP。
7. 通过临时文件 + `os.replace` 原子替换，避免运行中进程触发 `ETXTBSY`。

版本位点与备份（备份在 `~/agy-patch/backups/`，未纳入 git）：

| agy 版本 | 调用点 VA | 备份文件 | 状态 |
|---|---|---|---|
| 1.5.30 | `LogProgress` ×2 入口（旧方案） | `agy.orig-54665b3dac7445b0` | 已弃用 |
| 1.5.31 | `0xc1a7760` | `agy.orig-e7d3e36a732ab4fe` | patched |
| 1.6.4 | `0xcf536b0` | `agy.orig-043f28fec0cb2dcf` | patched |
| 1.6.5 | `0xce6cb10` | `agy.orig-effda63696d55f79` | patched |
| 1.6.6 | `0xcf0b8f0` | `agy.orig-3684c5b1a287ba1e` | patched；sha `fd6064da1089b5a2a117`，原始 sha `3684c5b1a287ba1e8599` |
| 1.6.7 | `0xcf6be70` | `agy.orig-aecc6f5f38c7b817` | patched；sha `985583a0776b267e`，原始 sha `aecc6f5f38c7b8176a3b` |

`agy update` 后执行：

```bash
AGY=$(command -v agy)
SHA=$(sha256sum "$AGY" | cut -c1-16)
cp --reflink=auto "$AGY" ~/agy-patch/backups/"agy.orig-$SHA"
python3 ~/agy-patch/agy-patch.py "$AGY"    # PATCH ... old=e80bfbffff
python3 ~/agy-patch/agy-patch.py "$AGY"    # ALREADY ... done (0 edits)
"$AGY" --version
```

运行中的旧进程继续使用旧 inode，重启 agy 后生效。

干跑：`cp --reflink=auto "$AGY" /tmp/agy-check-copy && python3 ~/agy-patch/agy-patch.py /tmp/agy-check-copy && rm /tmp/agy-check-copy`。

回滚：`cp --reflink=auto ~/agy-patch/backups/agy.orig-<sha> "$AGY.tmp" && mv "$AGY.tmp" "$AGY"`（运行中不要直接覆盖）。

## 3. 行为验证

每次模型调用验证两个问题，运行一次（`gemini-4-hydrogen`，`--effort low`）：

```bash
AGY_TEST_MODEL=gemini-4-hydrogen python3 ~/agy-patch/verification/agy-probe.py
```

- `trickle.py`：输出 `("A"*100 + "\n") * 40000`（约 4.04 MB），flush，然后 20 秒每秒输出 `B\n`。
- 探针以 `agy --print <prompt> --dangerously-skip-permissions --disable-slash-commands --effort low --model gemini-4-hydrogen --print-timeout 180s` 启动（cwd `/tmp`），prompt 要求模型执行 trickle 脚本后回复 DONE。
- 每 0.5 s 采样新会话的 `task-*.log` 大小和子孙进程 `/proc/<pid>/io` 的 `write_bytes` 总和。
- 判读：问题 1.1 修复则 task log 不再以 4 MB/s 增长（或补丁后 0 B）；问题 1.2 修复则涓流期 `write_bytes` 斜率约 0；最终 `steps/N/output.txt` 大小 4,080,119 B、sha256 `59b2d750...` 与未打补丁运行一致。

`AGY_TEST_BIN` 可覆盖默认的 `~/.local/bin/agy`。

## 4. agy 文件与持久化

`~/.gemini/antigravity-cli/`：

| 路径 | 作用 | 写入方式 |
|---|---|---|
| `conversations/<uuid>.db`（`-wal`/`-shm`） | 权威会话数据库（SQLite，32768 页，WAL） | 见 1.2 |
| `brain/<uuid>/.system_generated/tasks/task-N.log` | 运行中任务日志 | 1.5.31+ 增量 append |
| `brain/<uuid>/.system_generated/steps/N/output.txt` | 命令最终输出 | 结束时从内存全量写一次 |
| `brain/<uuid>/.system_generated/logs/transcript*.jsonl`、`chunks/` | 转录日志，非权威 | 追加 |
| `conversation_summaries.db`、`conversation_summaries/`、`jetbox_summaries_proto.pb` | 会话摘要（SQLite 页 4096，auto_vacuum=2；旧 pb 文件 1.5.32 后不再每秒重写） | 周期 checkpoint |
| `implicit/*.pb`、`media_cas/`、`presence/<uuid>.lock`、`settings.json`、`log/cli-*.log`、`crashes/` | 杂项状态/缓存 | — |

本机快照（2026-12-31）：142 brain = 142 db = 142 summary；conversation 593 MB，brain 389 MB，log 3.4 MB；无残留 `-wal`/`-shm`。

## 5. 上游同类 issue（2026-12-31 查询）

评论：#1641 `issuecomment-7671754332`；#1486 确认评论（账号 zhaob1n）。

| Issue | 状态 | 内容与本机情况 |
|---|---|---|
| #1641 | closed COMPLETED 12-21 | task log 每秒全量重写；1.5.31 修复；本机确认已修 |
| #2579 | closed NOT_PLANNED 12-15 | 1.5.31 macOS 复现，归入 #1641 |
| #1447 | closed COMPLETED 11-29 | executor_metadata SQLite 膨胀（3.57 MB/turn → 714 MB/会话），20+ GB/hr 读盘；1.5.20 起可 `conversations compact` |
| #1032 | closed COMPLETED 09-23 | remote-control 无 TTY 重启循环写盘 |
| #1486 | open（12-29） | 核心 WAL 放大；本机已应用补丁。1.5.31/32 仅部分缓解；1.6.5 报告 7 天 cgroup 写 145.8 GiB |
| #2936 | open（1.6.5，12-29） | `gen_metadata` 每轮复制累计 `inbound_edges`，O(edges×turns) 膨胀。本机 `inbound_edges` 仅 4–11 B/行（≤0.2%；最大 1.4–2.2 MB 行是 prompt/tool 快照），无频繁 subagent；不做补丁（需改 proto 构造/`PruneGeneratorMetadata`） |
| #2615 | open（12-16） | Desktop App 2.41.1/language_server：大 PDF 子 agent `read_file` 触发空 CHECKPOINT 循环，约 25 GB/69min；不适用于 Linux CLI |
| #2825 | open（12-25） | macOS Gemini app hub 每约 3 s 重写 `agyhub_summaries_proto.pb`（35 MB/min）；不适用 |
| #2401 / #1984 | open（12-09 / 12-27） | `conversations clean` 残留 jetbox/brain/元数据缓存；本机无残留 |
| #2760 | open（1.6.1，12-21） | 后台 `run_command` 日志无大小上限且复制进 `steps/N/output.txt`；本机最大 output.txt 20.87 MB、task log 4.08 MB（测试）/0.98 MB（真实）；无 cap 代码 |
| #2093 | open（1.5.20，12-01） | 后台完成通知把未截断的数百 MB stdout 嵌入 messages/db；本机最大 message json 103 KB |
| #2530 | open（12-14） | 子 agent 后台 stdout 导致高 CPU/RSS 增长；未观测 |
| #2430 | open（1.5.27，12-10） | 多 steps/subagent 会话 4–27 GB heap、1300+ SQLite FD；本机 142 会话 |
| #2605 | open feature（12-16） | 非活跃会话 DB 冷压缩；本机约 982 MB |
| #683 | open（1.1.7） | print 退出残留每会话约 2 MB WAL/SHM；本机 0 个残留 |
| #511 | open（10-19） | macOS Desktop 本地数据 151 GB；不适用 |
| #1737 / #1389 | open（11-23 / 12-10） | ACP 多 worker / RemoteControl 日志风暴（#1389 日志 54 GB）；本机 log 3.4 MB |

1.6.6 二进制（pclntab 272,649 个函数）相关符号：

- 轨迹/DB：`dbtrajectory.(*sqliteStore).SaveStep/saveStepToDB/SetGenMetadata/SetGenMetadatas/setGenMetadatasTx/WALCheckpoint/Close/ForkDB`、`dbtrajectory.CompactCopy/vacuumInto/dedupExecutorMetadataRows`、`dbtrajectory.(*dbTrajectory).ensureAllGenMetadatasLocked`、`trajectory/internal.PruneGeneratorMetadata`。
- 任务输出：`core.(*taskLogWriter).flush`、`handlers.truncateTaskLogOutput`（`go_utils.Truncate` + `TruncationOutput.ToTruncatedLinesString`，仅展示截断）、`handlers.saveStepOutputFile`、`(*RunCommandHandler).saveFullOutputToFile/savedOutputMaxBytes/notifyOutputStabilized/getOutputDelta`、`agentexecutor.truncateLogSnippet/newLogOutput/buildCompletionConfig`、`core.(*TaskRunner).NotifyConversationMessage`。
- 清理：`summarystore.(*Store).Delete/DeleteBatch/DeleteFiles`、`subagents.(*ProtoStoreSubagentHub).DeleteConversation` 等。

补丁范围：仅 #1486 需要本地补丁。其余问题未观测、量级未到或平台不适用；#2936/#2760/#2093 如果成为问题再评估，均需要多字节逻辑修改，不是 5 字节 NOP。

## 6. 磁盘 / SMART

设备：YMTC NVMe `/dev/nvme0`。

读取 SMART 需要 `sudo` 和 NVMe admin ioctl：`_IOWR('N', 0x41, struct nvme_admin_cmd)`，opcode 0x02，nsid 0xffffffff，data_len 512，cdw10 `0x02 | (127 << 16)`。

该固件的 SMART log 字段从偏移 32 起按 16 字节步长排列（非标准紧凑布局）：slot0@32=units_read，slot1@48=units_written，slot4=controller_busy_min，slot6=power_on_hours，slot8=media_errors。

记录：

| 日期 | percentage_used | spare | units_written | power_on_hours |
|---|---|---|---|---|
| 2026-12-13 | 2% | 100% | 18.83 TB | 8083 |
| 2026-12-29 | 4% | 100% | 48.06 TB | 8466 |

2026-12-29 补充：16 天增加 29.2 TB（约 21 MB/s 平均）；`diskstats` 自开机 45 天写 37.14 TB。当时累计写入最大的进程为 tern daemon（2.7 TB/45 天）和 agy（24 GB/26 h）。

## 7. omp 存储对比

- omp 会话正文为 append-only JSONL（`session-manager.ts`/`session-storage.ts`）；条目完成时同步 append 到页缓存，无 fsync（断电可能丢尾部）；流式文本到 `message_end` 才写一次；结构性操作走 staging + rename + expectedSize CAS + lease 围栏原子重写。
- omp SQLite 只存索引、缓存、凭证（WAL + `synchronous=NORMAL`，4 KiB 页）：`agent.db`（settings/model_usage/model_perf 等）、auth 凭证库（加密凭证、刷新租约、按小时/5min 桶用量）、`cache.db`（模型缓存）、commit 推理缓存、`history.db`（prompt + FTS5，100ms 合并事务）、daemon store（仅状态迁移写）、mnemopi 记忆库；远程 SQL session 为可选后端。
- 该架构不存在“逐块发布进度到 DB”或“每秒重写日志”，没有 agy 这两类写放大；代价是断电可丢尾部。
