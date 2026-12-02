# ACE 首轮低资源划分与复现

基础文档划分和低资源句子抽样都采用预先固定的种子 `42`。它是复现约定，不是根据模型性能选出的数值。项目保留原始 ACE 中文压缩包，未更改标注或切句规则。

## 两层规则

1. **基础划分**：633 篇源文档先按体裁（`bn`, `nw`, `wl`）和文档 ID 排序，再用 `random.Random(42).shuffle` 全体打乱。按 443 / 95 / 95 篇切成训练 / 验证 / 测试；在每篇文档内部保留既有规则切出的片段，Unified 视图去掉纯空白片段。三组互不共享文档。
2. **句子抽样**：按 Unified JSONL 的文件行序读入。训练用一个 `random.Random(42)` 打乱一次，取 `[0:500]` 为人工种子，`[500:2000]` 为扩充池。验证用一个独立的 `random.Random(42)` 打乱一次，取 `[0:100]` 为开发。两组训练侧样本不重复；不额外限制源文档重叠。Test 不参加抽样。
3. **抽完再检查**：核对三组的七类实体、三种提及形式、三种体裁及无实体句覆盖。种子的 `VEH` 和 `WEA` 分别至少有 15 个提及、分布于至少 5 篇源文档；开发的这两类分别至少有 2 篇源文档。不满足则报错，不重抽或按标签补样本。

在 `trial-data/ace2005-chinese-head-entity-mentions-low-resource-v1/` 下：

| 用途 | 文件 | 记录数 |
|---|---|---:|
| 人工种子（指南生成与下游训练） | `seed/training.jsonl` | 500 |
| 小开发集（下游选点） | `development/validation.jsonl` | 100 |
| 两组共享的待标注文本 | `annotation-input/input.jsonl` | 1,500 |
| 扩充池离线评分金标 | `scoring-only/reference.jsonl` | 1,500 |

`annotation-input/input.jsonl` 每行只含 `sample_id` 和 `text`，顺序与评分金标一样。不要把 `scoring-only/` 给指南生成器或标注模型。划分的机器可读清单（`trial-data/ace2005-chinese-head-entity-mentions-low-resource-v1/scoring-only/split-manifest.json`，本地生成，属衍生数据）记录有序样本 ID、完整文档集合、覆盖检查和基础文档清单摘要。`VEH` 在种子中有 45 个提及、来自 19 篇；`WEA` 有 19 个，来自 14 篇。基础测试集为 1,070 条，仅保留做最终评估。

## 从基础数据复现首轮划分

在项目根目录运行，`--output` 指向一个尚不存在的目录：

```powershell
python -B data_process/ace2005/scripts/build_low_resource_split.py --output trial-data/ace-low-resource-reproduced
```

自动化测试会只复制基础训练、验证以及文档清单到临时目录（不带任何 `test.jsonl`），重建并对五个输出逐字节比较：

```powershell
python -B -m unittest discover -s data_process/ace2005/tests -p test_low_resource_split.py
```
