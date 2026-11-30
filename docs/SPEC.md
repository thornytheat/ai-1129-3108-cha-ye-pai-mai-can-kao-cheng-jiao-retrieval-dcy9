# 茶叶拍卖参考成交检索的输入与排序

核对台账接入或结果异常时阅读。先固定 `as_of` 并运行主样例，再按候选 ID 核对台账条目和复核单。

## 查询单字段

`text` 保存自由检索文本，`as_of` 为必填带时区时间，`top_k` 为 1 至 30。下列字段放入 `criteria`。

| 字段 | 业务含义 | 类型 |
|---|---|---|
| `region` | 产区 | `text` |
| `cultivar` | 品种 | `text` |
| `process` | 工艺 | `text` |
| `grade` | 等级 | `int` |
| `grams` | 批量克数 | `int` |
| `lookback` | 回看天数 | `int` |

## 台账与有效版本

`sample_data/茶拍成交底账.json` 中的记录包含 `id`、`revision`、`published_at`、`effective_from`、`effective_to`、`status`、`title`、`index_text`、`group` 和 `facts`。业务事实字段为 `region`、`cultivar`、`process`、`grade`、`grams`、`age`、`hammer`、`sold`、`affiliated`。

收录条件是快照时点已发布，且落在左闭右开的生效区间。区间内优先取修订号最大、发布时间最新的版本。同一修订和发布时间有冲突、或最新版本业务值不合法时隔离该标识。下架时不退回旧版。

## 召回与裁决

- 查询保留 NFKC 文本与原始字符区间映射。关键词通路与业务信号通路分别求秩，再使用指数秩衰减融合。各通路得分含义不同，合并以同一通路下的候选相对顺序为准。
- 产区等级与工艺邻近、落槌时间、稳健可比权重。具体筛选与排序证据见 `rejections[].evidence`、`results[].evidence`；所有失败原因同时保留。
- 纯关键词基线也使用同一套硬约束。批量评估使用人工 0–3 级标签，NDCG、召回和精确率仅对存在正例的单据求平均，无正例单独计数。

## 内置待验场景

- **明前龙井成交可比** · L-11、L-31、L-41
- **限定近一周** · L-11
- **无有效匹配** · 核验无放行候选

## 成交更正与换版

- 更正就是同一 `id` 的更高 `revision` 台账事件，沿用左闭右开生效区间与高修订优先规则；撤回追加 `status=retired` 事件，下架不回退旧版。
- 换版作业状态为 `running → interrupted → completed`，可中断后恢复。每轮全量重算受 `batch_limit` 笔数约束，超出部分进入 `pending_ticket_ids` 顺延；未受影响单据在当轮同样出回执，轮次报告区分 `recomputed` 与 `unaffected`。
- 回执一律由完整检索流水线在该单 `as_of` 时点视图上产出，过渡期回执的得分与排序与该单时点全量重算逐字段相等（`RevisionService.full_recompute` 为对照基准）。
- 未通过准入的成交不从快照剔除：仍参与关键词通路的 IDF 与排序，只在准入环节进入 `rejections`，故其文本变更会改变其它单据的文本原始分。
- 撤回护栏按受理时点（`acceptance_at`）而非 `as_of` 生效：撤回生效后受理的新单即使回溯更早 `as_of` 也捞不回该笔，视图将其计入隔离；撤回生效前已发回执不可变，按原 `snapshot_stamp` 永久可查。
- 作业、回执与更正事件持久化在 `workbench/revision_switch/revision_journal.json`，进程重启后从日志重建台账、撤回集合与未完成作业。

