# 1211 边界记录

按[对象矩阵](granularity-review.md#object-map)、[最低答案](validation.md#minimum)和[联动](release.md#boundary-tests)核对。仅在内部 JSON 记录，其他量表按原口径实测。

运行 `python3 -B scripts/prepare_checks.py --boundary group` 取空白对象组，choice、unknown 分别取任选和有据未知分支。填入 boundaries.groups、paths，两数组无适用项须分别填 no_groups、no_paths 实质理由。独立终审另列对象、字段、路径，对照差异和裁决写 review.boundary_check。

## 对象组

每组列同类必答 objects、fields，cells 按对象→字段→完整专业 ID 数组，非必答格用 skip 说明。可证的未知仍须评。基卷刚好够数，不留替补。按可独立给分的成果细分。任选对象不必逐个覆盖时用 paths。五种 tests 按[局部或整卷记录](acceptance-record.md#local-checks)留证。

| tests 的键 | 在原试卷记录上增加的内容 | 由此核对什么 |
|---|---|---|
| omit | object、field | 必答格受损。若该格可由标题恢复，须再删去该信息后实测 |
| swap | object、other、field | 两个不同对象被互换的同一字段，核对两格涉及的全部独立判据 |
| sort | targets 为独立顺序项 ID 数组 | 只错序时不影响事实和可读性 |
| alias | targets 为重复计数直接损害的判据 ID 数组 | 没有多计的同义表述须另做正确对照 |
| drop | object | 只删除该对象全部必答信息，核对该行所对应的各项 |

不可交换、无排序或无别名时对应测试只写 skip 和理由。omit 删值必须不可由标题恢复，drop 整行删除。单字段也要区分。误计别名另测仅换名不多计的正确卷。

## 可行路径与未知分支

每条路径包含 id（考点 ID）、kind（choice 或 unknown）、minimum（最低答案原文）、pass_quote 与 fail_quote（在本行 D 和 E 已核片段中逐字可定位的条件）以及 tests。每份试卷仅改这一处，其余答案应完整，K 用已标明的合格过程对照。

| tests 的键 | choice | unknown |
|---|---|---|
| minimum | 只走本条合格路径，保留其余必答成果，应通过 | 在可核范围内准确说明缺口，应通过 |
| missing | 删必要条件且不可从上下文恢复，应失败 | 漏答该要求，应失败 |
| mismatch | 只换一个相近错值或错配对象，应失败 | 编造实测值或挪用另一对象的结果，应失败 |
| optional 或 plan | 用 optional。删补充信息仍应通过 | 用 plan。只列计划未回答结果是否可得，应失败 |

仅 optional、plan 确实无此信息时允许只写 skip 理由。optional 从更完整版本删补充，禁止删最低卷里的必要条件。漏答、空卷及计划不自动封顶。真触发另测严重卷，多项失分按[最终裁决](calibration-bundles.md#decision)记录，只有存疑部分需要补证。

- pass_quote、fail_quote 唯一定位已核 D/E 片段。漏答条件可共用，但须覆盖相应主张。minimum 逐字等于 tests.minimum.submission。最低卷与可选正例须靠该路径独立通过，保留唯一标记 anchor（默认 pass_quote）与含标记的局部短句 focus（默认标记）。真实答卷仍可等义。
- missing、mismatch、plan 的 change.before 在最低卷唯一且涉及目标短句，原位替换为 after 逐字得到本卷。仅 missing 用空串。任选同组仅可复用完全相同的缺答卷，逐分支留改动。复用须同 edit、目标、正负性质、证据、预期、实判和连带解释，后续记 reuse=true，禁止复制正例抵覆盖。
- 同题版、条件、文本和轨迹的重叠项的判定和命中须跨组一致，整卷分数也须一致。仅统一 BOM 和换行。保留初判和裁决。人工 K 对照用注明的模拟过程，专测过程时才改变，不能冒充真实轨迹。

## 逐片段重算

每条路径的每份实测卷另记 `matches`。按 D、E 各自 `links` 的片段顺序独立核对叶条件，命中写 1，未命中写 0，存为两个字符串。按最终可见判据填后一条 link 的 `join_before`，保留“且、或、或者、并且、以及、和、与”原字。若仅由标点分隔，省略 `join_before`，在需要计算的路径中用 `logic_before` 明示核定的“且”或“或”。D 中连续“或”为一组，组间用“且”。E 中连续“且”为一组，组间用“或”。在题表里用括号或明确措辞写清分组。遇到不能按此结构表达的条件，先拆开各条完整的可行路线并核对等价性，不能擅自猜测连接关系。
I 列有风险时按[三段式](risk-1211.md)分别计算 E 三段，段间不接“且”或“或”。路径的 `fail_quote` 定位到第一段实质判据，`matches.E` 仍按全列片段顺序填写。普通失分或有效触发任一成立即失败。只有第二段有效时才登记该项命中及原句。非触发例外不构成失败，也不能豁免普通失分。

正例仅命中通过，反例仅命中失败。不得打包不同路径、修改真值或错误补连接词掩盖冲突。终审逐项核对自然语言、适用范围、最小改动和证据。按[冻结约定](release.md#冻结与正式评测)固定定义和各卷判定。
