# Euler-LSM V10.1

一个可从任意历史版本分叉的文件型键值库。默认实现使用局部 Euler 区间、跨期共享的不可变页树和 SQLite WAL。项目另含两个可执行的 Lean 4 索引，以及 SQLite、写时复制树、LMDB 三类对照。

**验收状态**　V10.1 补齐了第 10 项的超内存 SSD 实测。三个后端分别写入 4,000 万个历史版本，在用页均超过物理内存。分期版在本次交错负载上写入慢于两个对照。第 11 项沿用已编译的 Lean 可执行索引语义定理。

- [V10.1 超内存实验与结果](Euler-LSM-V10.1.md)
- [V10.0 引擎、故障测试与 Lean 证明](Euler-LSM-V10.0.md)
- [正式测量数据目录](reports/measured40)

复核三组正式日志不需要重新写入数据库。

```sh
python audit_trials.py reports/measured40 all
```

## 使用

Python 3.11 以上，默认引擎只依赖标准库。一次创建数据库后，重新打开需使用相同的 epoch、fanout 和 backend。版本 0 为空，旧版本一直有效。

```python
from euler import Store

with Store("demo.db") as db:
    a = db.put(0, 7, 70)
    b = db.put(db.clone(a), 9, -9)
    c = db.delete(a, 7)
    assert db.get(a, 7) == 70
    assert db.range(b, 7, 9) == [(7, 70), (9, -9)]
    assert db.range(c) == []
    ids = db.write([(b, 2, 20), (-1, 7, None)])
    with db.stream(ids[-1]) as pairs:
        assert list(pairs) == [(2, 20), (9, -9)]

with Store("demo.db") as db:
    assert db.get(a, 7) == 70
    print(db.audit(deep=True))
```

- 键是无符号 64 位整数，值是有符号 64 位整数。None 表示缺失或批内删除。支持 INT64_MIN。版本号为正的有符号 64 位创建序号。
- Put 和 Delete 各创建一个版本，删除不存在的键也会创建版本。Clone 只复制已知有效的句柄。范围为闭区间，倒置区间返回空。
- write 接受一批三元组，按顺序创建版本。仅在同一批的第二条及以后，父版本 −1 代表上一条操作的结果。一个批次共用一次事务提交。事务中途失败则整体回滚。客户端在提交后未收到回复时，应先检查数据库状态，系统没有自动去重请求。
- 每线程或进程独立打开 Store。SQLite 串行化写事务。stream 作用域内由独立连接持有读快照，同一连接不要重入。长读事务会推迟 WAL 回收。checkpoint 会返回 SQLite 检查点结果，首项非零表示仍有忙碌连接。
- 生命周期内不回收任何合法历史版本。运行中的数据库可能依赖 WAL 文件，不应只复制主文件做备份。使用本地文件系统，确保可用磁盘空间充足。

## 构建与核验

在仓库根目录执行。需要 Python 3.11+、Lean 4.19.0 和对应的 Lake。formal/lean-toolchain 固定版本。证明仅依赖 Lean Std。

```sh
python -m unittest discover -s tests -v
python check.py --save out/local
```

第二条包含第一条，并编译两个 Lean 模块及命令行程序，扫描占位声明，检查十个定理的公理依赖，最后核对编译后索引与四个数据库后端的每条回复。若要运行 LMDB 对照，建议在隔离的 Python 环境执行以下命令。

```sh
python -m pip install -r requirements-bench.txt
python check.py --bench --save out/with-lmdb
```

从 formal 目录也可直接运行以下命令。

```sh
lake build
lake env lean Euler.lean
lake env lean Epoch.lean
lake exe trace
```

trace 读标准输入，按行接受 p v key value、d v key、g v key、r v lo hi 和 c v，文件尾结束。输入需是合法十进制命令。无参数运行全局 Euler 索引。传入两个整数时运行分期索引，首个整数指定每期修改数，第二个指定要物化快照的封存版本号，0 表示不做物化。

## 基准与耐久性

```sh
python bench.py --backends euler,tour,cow,sqlite,lmdb --out out/paired.json
python external_bench.py --out out/external.json
python soak.py --batches 16384 --out out/million.json
```

先创建 out 目录或运行上面的 check.py。默认 bench.py 只用 SQLite 相关后端。长跑和外存基准在临时目录中建库，结束后自动释放。运行小规模配对测试时 Python 保存全量参考状态。外存基准用解析公式计算历史答案，耐久性测试只保存有限个参考快照。

## 项目结构

| 文件 | 用途 |
|---|---|
| euler.py | 历史版本接口、局部 Euler 编译、事务、查询、审计 |
| pages.py | 从 V9.8 的动态多路目录改造而来的不可变页树 |
| lmdb_adapter.py | 同一页树的可选 LMDB 基准适配器 |
| formal/Euler.lean | 全局 Euler 索引、独立 Oracle 和端到端定理 |
| formal/Epoch.lean | 局部索引、封存、快照物化和端到端定理 |
| formal/Main.lean | 可执行的命令流前端 |
| tests | 穷举、差分、并发、崩溃、截断 WAL 与磁盘满测试 |
| check.py、crosscheck.py | 构建检查、公理依赖核对、逐回复对拍 |
| epoch_trials.py、audit_trials.py | 分段写入、重开验证、历史查询和日志复核 |
| replay_ssd.py、drive_info.py | 独立分段驱动和 Windows 存储设备信息 |
| fullscale.py、verify_scale.py | 早期单次运行方案与复核，非正式分段数据 |
| reports | 原始测试记录、负面结果和实验数据 |

本版专注工程和运行语义。没有宣称实现 V9.4 第 8 项的一般复杂度目标，也没有把 V9.9 下界稿视为经过 Lean 验证的论文。
