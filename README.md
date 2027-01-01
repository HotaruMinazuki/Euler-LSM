# Euler-LSM

**[HotaruMinazuki](https://github.com/HotaruMinazuki)** · [研究快照 v10.1](https://github.com/HotaruMinazuki/Euler-LSM/tree/v10.1) · [署名与引用](NOTICE.md) · [CITATION.cff](CITATION.cff)

Euler-LSM 是一个有序键值存储研究原型，支持**从任意历史版本分叉并继续写入**。每次修改都会生成一个新版本，原版本和其他分支的内容保持不变。这种能力称为全持久化（full persistence）。

**什么时候值得推迟复制 B+ 树的更新路径？** 写时复制通常在每次更新时复制受影响的路径。Euler-LSM 按创建顺序把版本分期。每个新版本先记录它与父版本的差异，等到后续某一期首次从它分叉时，引擎才把累积的修改合入树中。实验中，这种做法在连续写入时节省了空间，却在 64 条分支交错写入时降低了吞吐量。

当前版本 V10.1 用局部 Euler 区间索引和不可变 B+ 树组织历史版本，由 SQLite WAL 提供事务和恢复。实现中没有传统 LSM 树的 SSTable 分层和后台归并。

[分叉示例](#分叉示例) · [实验结果](#实验结果) · [正确性验证](#正确性验证) · [接口与运行注意事项](#接口与运行注意事项)

## 分叉示例

使用 Python 3.11 或更高版本，在仓库根目录运行。默认引擎只依赖标准库。下面从 `base` 分出两支，一支新增键 `9`，另一支删除键 `7`。关闭数据库再打开，三个版本仍可分别读取。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from euler import Store

with TemporaryDirectory() as tmp:
    path = Path(tmp) / "demo.db"
    with Store(path, epoch=2) as db:
        base = db.put(0, 7, 70)
        left = db.put(base, 9, 90)
        right = db.delete(base, 7)

    with Store(path, epoch=2) as db:
        assert db.get(base, 7) == 70
        assert db.range(left, 7, 9) == [(7, 70), (9, 90)]
        assert db.range(right) == []
```

### 三次写入，三种读取路径

每期默认容纳 128 次修改。示例把期宽设为 2，让 `base` 和 `left` 正好填满第一期。封存时，引擎按深度优先顺序给期内的版本编号，把每次写入或删除的有效范围记录为一个或多个区间。查询时，落在同一区间内的版本共享这次修改。

第三次写入从上一期的 `base` 分叉。引擎把 `base` 的修改应用到基础 B+ 树上并保存新树根，这一步称为**物化**。以后再从 `base` 跨期分叉时，可以复用这个根。

| 读取版本 | 此时的状态 | 引擎如何得到结果 |
| --- | --- | --- |
| `base` | 已物化 | 直接查已保存的树根，键 `7` 的值仍是 `70`。 |
| `left` | 已封存，尚未物化 | 查第一期的 Euler 区间，与基础树合并，得到键 `7` 和 `9`。 |
| `right` | 仍在当前期 | 沿期内父链回溯，删除记录遮住了从 `base` 继承的键 `7`，结果为空。 |

实现见 [版本与区间索引](euler.py) 和 [不可变 B+ 树](pages.py)。

## 实验结果

两组实验都把分期索引与直接写时复制的 B+ 树放在同一个 SQLite 存储层上比较。写入计时包含检查点。

| 负载 | 指标 | Euler 分期索引 | 写时复制 B+ 树 |
| --- | --- | ---: | ---: |
| [连续写入 1,024 个版本](reports/paired.json) | 检查点后的主文件大小 | 192 KiB | 492 KiB |
| 连续写入 | 写入吞吐量（版本/秒） | 9,963 | 10,058 |
| [64 路交错写入 4,000 万个版本](reports/measured40/comparison.csv) | 在用页总容量 | 21.92 GiB | 20.30 GiB |
| 64 路交错写入 | 写入吞吐量（版本/秒） | 17,283 | 33,729 |

- **连续写入**　每次都从最新版本继续写，期宽为 32。取三个随机种子的中位数，Euler 的主文件小 **61.0%**，写入吞吐量相近。
- **交错写入**　64 条分支轮流更新，期宽也为 64。第一期之后，每次写入都要物化一个不同的父版本，几乎没有复用机会。Euler 的写入吞吐量低 **48.8%**，在用页总容量高 **8.0%**。这组数据来自单机、每个后端各一次运行，每个版本最多有 128 个有效键。

**这组读延迟测到了什么？** 按[写入顺序](external_bench.py)、[查询生成代码](epoch_trials.py)和[实验种子](reports/measured40/plan.json)重建，交错实验中 Euler 的 65,536 次计时查询（含重复）全部命中已物化版本。这是根据调度推算的结果，原始日志没有逐次标记读取路径。未物化版本的区间查询性能仍需单独测量。

使用以下命令可以核对三个后端的分段记录、返回条数和计时汇总，无需重建数据库。第三个后端是使用 LMDB 的写时复制树。

```sh
python audit_trials.py reports/measured40 all
```

[小规模配对实验与故障测试](Euler-LSM-V10.0.md) · [SSD 实验方法与完整结果](Euler-LSM-V10.1.md) · [原始日志](reports/measured40)

## 正确性验证

[全局 Euler 索引](formal/Euler.lean)和[分期索引](formal/Epoch.lean)都有可执行的 Lean 4 实现。两套索引均已在 Lean 中证明，从空状态执行任意命令序列时，每条回复都与参考模型一致。证明不覆盖 Python 引擎、SQLite 事务恢复或磁盘 I/O 复杂度。

仅运行 [Python 测试](tests) 时无需安装 Lean。测试覆盖历史分叉、并发读写、进程崩溃、WAL 截断和磁盘写满等场景。

```sh
python -m unittest discover -s tests -v
```

完整验证需要 [Lean 4.19.0](formal/lean-toolchain) 和对应的 Lake。下列[验证脚本](check.py)包含上述测试，还会编译两套索引、检查 10 个定理的公理依赖，并用 [5,120 条命令](crosscheck.py)核对 Lean 实现与四种 SQLite 后端的回复。

```sh
python check.py --save out/local
```

<details>
<summary>单独运行 Lean 索引</summary>

在 [formal](formal) 目录中执行以下命令。证明只依赖 Lean 标准库。

```sh
lake build
lake env lean Euler.lean
lake env lean Epoch.lean
lake exe trace
```

[命令行程序](formal/Main.lean)从标准输入逐行读取 `p v key value`、`d v key`、`g v key`、`r v lo hi` 或 `c v`，到文件尾结束。无参数时运行全局索引。`lake exe trace 32 64` 运行分期索引，每 32 次修改封存一次，在第 64 次修改后物化快照。第二个参数为 `0` 时不物化快照。

</details>

<details>
<summary>运行基准与长时间写入测试</summary>

在仓库根目录的 Python 虚拟环境中运行。第一条命令安装可选的 [LMDB 适配器](lmdb_adapter.py)所需的依赖，第二条命令会创建 `out` 目录并执行包含 LMDB 的小规模验证。

```sh
python -m pip install -r requirements-bench.txt
python check.py --bench --save out/with-lmdb
python bench.py --backends euler,tour,cow,sqlite,lmdb --out out/paired.json
python external_bench.py --out out/external.json
python soak.py --batches 16384 --out out/million.json
```

[配对基准](bench.py)保留完整参考状态，[交错写入基准](external_bench.py)用公式计算历史答案，[长时间写入测试](soak.py)会定期重开数据库并抽查历史快照。以上命令在临时目录建库。重新运行每个后端 4,000 万版本的 SSD 实验前，请先阅读[磁盘空间要求与复现步骤](Euler-LSM-V10.1.md)。

</details>

## 接口与运行注意事项

- **版本**　`0` 是空版本。`put` 和 `delete` 各产生一个新版本，删除不存在的键也一样。`clone(v)` 直接返回传入的版本号，只检查数值范围。分叉时可以直接对同一父版本写入多次。
- **键值与查询**　键为无符号 64 位整数，值为有符号 64 位整数。`get` 查不到键时返回 `None`。`range(v, lo, hi)` 按键升序返回闭区间内的键值对，若 `lo > hi` 则返回空列表。
- **批量写入**　`write` 接收一组 `(parent, key, value)`，返回新版本号列表。`None` 表示删除。从第二条起，父版本 `-1` 表示上一条操作产生的版本。整批在同一事务中提交。若提交后丢失回复，重试前应先核对状态，系统不会自动去重。
- **连接与快照**　每个线程或进程分别打开 `Store`。SQLite 串行执行写事务。`with db.stream(v) as pairs:` 使用当前连接的读事务，请在块内消费迭代器，期间不要在同一连接上开启其他事务。长读事务可能推迟 WAL 回收。`db.checkpoint()` 返回值的第一项非零表示检查点操作遇到忙碌的连接。
- **重开与备份**　重开时保持 `epoch`、`fanout` 和 `backend` 与建库时一致。所有历史版本永久保留，请预留磁盘空间。运行中的数据库可能依赖 WAL 文件，单独复制主文件可能遗漏已提交的写入。
