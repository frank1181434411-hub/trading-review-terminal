# 第二阶段：数据库与基础架构

基线为 Git `6ab9e2b`。本阶段保留既有财务口径、公共控件与 MOD 入口。

## 并发和关闭

- SQLite WAL、外键与 10 秒 busy_timeout 保留。每个规范化账本路径共享一个进程内 FIFO 写入队列，SQLite 写连接只在专用写入线程中创建、使用与释放。
- 原有 `with db.write() as conn` 继续支持 execute、executemany、fetchone、fetchall、rowcount 和 lastrowid。嵌套写使用 SQLite 保存点，异常回滚相应范围。批量导入使用 `db.transaction(callback)`，整批在写入线程内执行。
- `db.read()` 使用真正的只读连接和 WAL 快照，可在写事务进行期间读取已提交状态。应用支持的数据库入口使用操作系统文件锁拒绝另一进程打开同一账本。旧版程序及直接绕过应用层的独立 SQLite 客户端仍由 SQLite 锁保护。
- 恢复通过写入队列发布，SQLite Backup API 管理事务。同一工作区正常退出先取消可取消任务，等待提交边界与 SQLite 写入结束，再释放连接和所有权锁。

## 升级与恢复

1. 正常启动在后台检测 Alembic 版本。首次创建执行初始迁移，旧库升级前在数据库目录的 `before-upgrade` 创建经校验的 SQLite 快照。
2. `0006_utc_milliseconds.py` 在同一事务内补充整数列、检查记录和索引。失败回滚，由保留的快照提供恢复点。第二次启动已达同版本时直接打开。
3. 旧 SQLite 文件及包含数据库和截图的 ZIP 可恢复。恢复先在隔离副本中升级、校验，在切换前保留当前库快照，并保留本机 MOD 路径和授权。原始源备份保留。
4. 默认自动备份保存在 `backups/automatic`，保留最近 7 份。迁移数据库路径先进行一致性复制和校验，然后原子更新工作区 JSON；原数据库保留。
5. 工作区路径由 `paths.py` 统一管理。开发源码、仓库下打包目录和独立便携目录各有确定的根路径。持久化路径解析拒绝写入 PyInstaller 资源或临时目录。配置支持 `--workspace` 指向其他持久位置。

## 时间边界

- SQLite 的绝对时间使用有符号整数 UNIX UTC 毫秒，规范列统一为 `*_utc_ms`。原文本仍在原列中，供历史审计及兼容既有 ISO 接口。同一毫秒内成交按记录编号排序；原文中已知的更细精度仍保留。
- 自然日、归档日及汇率生效日保持日期语义。原有 Parquet 文件和复盘 JSON 保留原格式。SQLite 行情索引和分片边界使用 UTC 毫秒。
- 旧值必须有明确偏移才会回填整数列。无法确认的数据保留原值和空整数，并记录在 `legacy_time_issues`，在系统设置可查看。依赖未确认时间的统计暂停。当一笔主交易只剩一条时间未确认的成交时，可在明确偏移后更正。批量更正及历史资金流水的时区修复界面仍待补充。
- `broker_time_to_utc(value, server_zone, fold=None)` 使用经纪商的 IANA 历史规则；夏令时重复时刻必须指定偏移或折叠值，跳过时刻拒绝转换。
- NTP 默认在启动后和每小时后台尝试，缓存有效偏移 12 小时，失败时使用本机时钟。可在工作区 `config/workspace.json` 设置 `"ntp_enabled": false` 关闭查询。普通 NTP 未启用认证，程序只调整自身读钟，不修改系统时钟。协议参考 [RFC 5905](https://www.rfc-editor.org/rfc/rfc5905.html)。

## 异步与文件

- `tasks.py` 管理状态、协作式取消和不可逆提交边界。Qt `ui/task_manager.py` 管理私有线程池和主线程回调。大规模统计、账本迁移、验收检查和 NTP 在后台执行。
- `tasks.process_task(argv, task)` 为独立进程预留非共享连接的输入输出接口。Windows 入口配置了 `multiprocessing.freeze_support()`。应用策略进程与回放能力沿用现有实现。
- 新增 `database_queue.py`、`timebase.py`、`ntp_clock.py`、`paths.py`、`ui/task_manager.py`、迁移 0006 及三组测试。修改 `database.py`、`backup.py`、`bundle_backup.py`、`store.py`、`tasks.py` 和相关读取、设置、启动适配。
- 正常保存中的短事务保留现有同步接口；耗时的 MOD 自定义回调需通过后台任务执行。旧 v1.1.0 EXE 对应 0005，升级后的账本使用本阶段更新过的入口。
