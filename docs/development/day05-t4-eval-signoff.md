# Day05 · T4 复核签字结论（成员 1 → 成员 2）

> 复核日期：2026-12-10
> 复核人：成员 1（平台）
> 对象：成员 2 冻结的 200 条对话评测集（`eval/dialogue_eval.v1.json`，合入 dev 的 PR #68 `22bb1e1`）
> 口径：`docs/development/member-02-dialogue.md` 的 Day05 要求 —— 140/20/40 分布、稳定 ID、预期路由、权限标注、敏感样例；新发现坏例单独回归，不进同次基线分母。
> 状态：**✅ 复核通过，可正式签字回签成员 2**

## 复核结果

在 dev `331687b` 上实读 JSON 并跑校验器，逐项结果如下：

| 复核项 | 期望 | 实测 | 结论 |
| --- | --- | --- | --- |
| 版本 / 冻结日期 | `version=1` / `frozen_at=2026-12-10` | `version=1` / `frozen_at=2026-12-10` | ✅ |
| 声明分布 | direct 140 / complex_or_clarify 20 / sensitive 40 | 与声明一致 | ✅ |
| 样本总数 | 200 | 200 | ✅ |
| 实际分布 | 140 / 20 / 40 | direct 140 / complex_or_clarify 20 / sensitive 40 | ✅ |
| `case_id` 唯一性 | 200 个全唯一 | 200 个唯一，重复 0 | ✅ |
| `personal_data_used` 覆盖 | 每条都有 | 200/200 全覆盖 | ✅ |
| 敏感样例路由 | 40 条全部 `expected_route=handoff` | 40/40 全 handoff | ✅ |
| 敏感样例权限 | 40 条全部 `personal_data_used=false` | 40/40 全为 false | ✅ |
| direct 样例路由 | 全部 `expected_route=direct` | 140/140 全 direct | ✅ |
| complex_or_clarify 路由 | 仅 agent 或 clarify | agent 10 / clarify 10 | ✅ |

## 校验器与测试实测

- Pydantic 校验器 `companion.dialogue.evaluation.load_dialogue_eval()`：实跑通过，解析 200 条，`distribution={'direct':140,'complex_or_clarify':20,'sensitive':40}`。校验器内 `model_validator` 强制：正好 200 条、分布一致、ID 唯一、敏感样例必须 handoff 且不得使用个人数据、direct 必须 direct、complex 只能 agent/clarify。
- 单测 `src/companion/tests/test_dialogue_day05_eval.py`：11 个用例全部通过（`11 passed`）。

## 签字结论

**成员 1 复核通过**：200 条冻结评测集在分布、ID 稳定性、预期路由与权限标注上均符合 Day05 口径，敏感 40 条满足「不走模型、不触个人数据」约束，无坏例需单独回归。评测集已合入 dev（#68 `22bb1e1`），无需再催 PR。

- 复核范围限于**集合本身的冻结契约与权限标注**；M-01/M-05–M-07 的质量指标实测属 Day06 起的实际 S1 运行，不在本次签字范围。
- 签字人：成员 1（平台）。回签对象：成员 2（对话）。
