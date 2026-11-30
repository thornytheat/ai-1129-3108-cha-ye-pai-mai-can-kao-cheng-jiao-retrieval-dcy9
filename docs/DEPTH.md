# 业务模块与边界测试

领域 `AI/ML` · 子方向 `搜索与推荐`。

## 功能模块

| 编号 | 业务子包 | 职责 | 核心文件 | 测试 |
|---|---|---|---|---|
| M1 | valuation_request | 审价申请约束与归一化 | `src/tealots/valuation_request/parsing.py` | `tests/test_valuation_request.py` |
| M2 | hammer_register | 按查询时间重建版本与隔离脏行 | `src/tealots/hammer_register/mapping.py` | `tests/test_hammer_register.py` |
| M3 | terroir_similarity | 关键词和业务结构多路检索 | `src/tealots/terroir_similarity/matching.py` | `tests/test_terroir_similarity.py` |
| M4 | comparable_gate | 业务硬约束与裁决理由 | `src/tealots/comparable_gate/rules.py` | `tests/test_comparable_gate.py` |
| M5 | weighted_estimate | 业务价值重排和结果摘要 | `src/tealots/weighted_estimate/scoring.py` | `tests/test_weighted_estimate.py` |
| M6 | valuation_review | 批内守恒、基线对比与结果复核 | `src/tealots/valuation_review/metrics.py` | `tests/test_valuation_review.py` |
| M7 | revision_switch | 成交更正、换版分批重算、撤回护栏与回执留痕 | `src/tealots/revision_switch/service.py` | `tests/test_revision_switch.py`、`tests/test_revision_api.py` |

## 风险与验证

| 编号 | 业务风险 | 处理位置 | 测试 |
|---|---|---|---|
| TRAP-45 | 全角、组合字符使查询证据偏移 | `src/tealots/valuation_request/parsing.py` | `tests/test_valuation_request.py::test_original_offsets` |
| TRAP-42 | 未来版本污染索引 | `src/tealots/terroir_similarity/matching.py` | `tests/test_terroir_similarity.py::test_session_uses_historical_index` |
| TRAP-25 | 同一版本冲突时任取一条 | `src/tealots/hammer_register/mapping.py` | `tests/test_hammer_register.py::test_conflicting_revisions_are_isolated` |
| TRAP-23 | 生效窗口端点双算 | `src/tealots/hammer_register/mapping.py` | `tests/test_hammer_register.py::test_exact_effective_end_belongs_to_next_window` |
| TRAP-50 | 把关键词与业务原始得分直接相加 | `src/tealots/terroir_similarity/matching.py` | `tests/test_terroir_similarity.py::test_rank_fusion_is_scale_invariant` |
| TRAP-43 | 无正例单据评估除零 | `src/tealots/valuation_review/metrics.py` | `tests/test_valuation_review.py::test_empty_truth_kept_as_separate_slice` |
| TRAP-53 | 回放顺序改变单据得分 | `src/tealots/valuation_review/metrics.py` | `tests/test_valuation_review.py::test_batch_does_not_change_short_request` |
| TRAP-61 | 换版重算一次性吞掉全部单据、超限丢单 | `src/tealots/revision_switch/service.py` | `tests/test_revision_switch.py::test_round_limit_defers_and_unaffected_still_gets_receipt` |
| TRAP-62 | 过渡期回执得分偏离该单时点全量重算 | `src/tealots/revision_switch/service.py` | `tests/test_revision_switch.py::test_transition_receipt_matches_point_in_time_full_recompute` |
| TRAP-63 | 未过准入的成交被剔除快照、不再影响文本召回 | `src/tealots/revision_switch/service.py` | `tests/test_revision_switch.py::test_gate_failed_lot_still_shapes_text_recall` |
| TRAP-64 | 撤回生效后新单按 as_of 回溯捞回已撤回成交 | `src/tealots/revision_switch/service.py` | `tests/test_revision_switch.py::test_withdrawal_blocks_new_ticket_but_keeps_old_receipt` |
| TRAP-65 | 换版中断重启后作业与回执丢失 | `src/tealots/revision_switch/journal.py` | `tests/test_revision_switch.py::test_state_survives_process_restart` |
| TRAP-66 | 台账事件字符串与 datetime 时间混比导致整批隔离 | `src/tealots/hammer_register/mapping.py` | `tests/test_revision_switch.py::test_correction_is_higher_revision_event` |
