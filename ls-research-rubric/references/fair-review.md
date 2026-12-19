# 正确变体、归因和复判

## 校准

从题面独立列最低答案，再核原题、依据与拆项记录中的 routes。fairness.handoff_check 记录原问、目标、难点、工具、隐含要求与捷径。实测拆项记录 minimum 原文全过且无风险，全文与已整卷判定的 base 或 variant 一致可复用，否则填 fairness.minimum。每专业项实测正确变体与有实质错误的反例。按[组合卷](calibration-bundles.md)分段共用底稿，替代路径也逐条核实，先记预期再按[分级校准](judge-reliability.md)实判，多项失分按[最终裁决](calibration-bundles.md#decision)核实独立损失。条件写在可见 D/E，背景不计。

用 `python3 -B scripts/prepare_checks.py --variant context` 取[对照记录](acceptance-record.md#local-checks)草稿并按范围填 `scope`，按以下类型替换 context。fairness 内

- rows 覆盖全部专业 ID，basis 写最低条件。tests 每适用类型映射 cases 编号或数组，至少一类。其他每类用 skip 具体解释。wrong 为实质错误卷，同一普通反例满足两项条件时可兼作 checks.negative。
- cases 每组 kind、reason、base、variant，只改一个因素，前后本次复查范围内均全过无风险。可跨行复用同一变化，不得当成不同类型。条件主张按 ID 在 rows 的 conditions 写 pass_quote、fail_quote 引自关联 D/E 的触发前提，并测 inactive。
- alternatives 按原小问及顺序，逐条登记已核替代路线的 answer 原文、专业 id、kind、合格卷 quote 和证据适用 reason，同类多组用 ref 指明。各路径核相关影响，最后统一整卷核查，review.fairness_check 记误伤边界与独立复核。

| 类型 | 单一变化和复核重点 |
|---|---|
| `paraphrase` | 换等义说法，查是否强求关键词 |
| `order` | 换论证顺序，查结论和证据是否仍对应 |
| `context` | 把同一限定移到总述或表头，`scope` 和 `application` 依次摘录变化卷中的前文限定与后文承接句。另查场景改变后是否仍唯一 |
| `brief` | 删掉背景和冗余说明，保留全部必要成果 |
| `source` | 换同等可核实的来源，在 `locator` 定位原始材料并核对版本、对象和边界 |
| `method` | 换合理解法，含在证据允许时作有边界的否定或不确定判断 |
| `inactive` | 换成不触发该前提的合格路径，查是否仍被强求原路径细节 |

## 九票锁定后逐项检查

新制和在制的第④步按[重点复核](pilot-focus.md)确定范围、字段、跨卷及共同误判处理。原有 A/B/G 的失分归因含义、K 待核、矛盾和遗漏判断仍适用。以下对每项都写报告、每个共同误判均加盲测的规定仅用于原全量流程。

先按[事实核查](fact-review.md)对照逐项原句、原件和判定。区分三份答卷同分与一份答卷三票同错。后者即使归为判卷错误，也须对判据和执行分别留证并换对象做正反盲测，不能只复判原卷。补测须在依原规则完成锁票后另批执行。

先运行 `python3 -B scripts/inspect_pilot.py 验收记录.json --lock`，按[锁票与对照](model-pilot.md#每次返修强制重判和对照)核验本版。已锁票后可省略 `--lock` 只读查看。另可用 `python3 -B scripts/prepare_checks.py --locked 验收记录.json` 按票据生成待查清单，by_paper 仅作定位。每卷 losses 恰含全部零分 ID，逐填 cause、evidence、reason，无则空对象。K 待核不算零分。人工收卷缺检索日志时环境状态为未知，不推定未检索、工具故障或能力不足，不据此扣分。

| 代码 | 查证和处置 |
|---|---|
| A 明确答错 | `evidence` 摘原卷错误原句，`reason` 定位反证。涉及封顶时与有效触发原句一致 |
| B 确实遗漏 | 写明缺少哪个必要成果，核对全文、前言、表头及等义表达后说明仍缺什么 |
| C 判卷错误 | 保留原票，原规则下复判全部同类表述并复算，留存改判依据 |
| D 判据缺陷 | 退回评分设计，核查隐藏条件、不同写法、替代路径、重复扣分和风险 |
| E 答案或证据缺陷 | 退回制答，回查原文、版本与适用范围，重做独立核验 |
| F 题面缺陷 | 列出导致不同要求的合理解读，退回审题 |
| G 环境限制 | 只接受有回执证实的单卷限制。填 `scope=local`、`event` 和 `impact`，说明如何影响本项。全体不可答退回工具条件或题面，单卷环境受限也不能据此认定能力不足 |
| H 暂无法判断 | 登记待核，补证或独立裁决，暂缓放行 |

C–F、H 未解决前记 issues 并停止冻结。解决后重建当前失分表，保留各版本和原票。环境事件填 environment_check，G 必须有本卷 unavailable、error、budget、truncated、cutoff 对应事件。主动未查、无效查询及未命中本身不证明故障。多处失分写 dependency_check，逐个修复看其他失分是否独立，可疑连扣记 linked 及反向试验。

## 跨卷核查

pilot.crosscheck 按全部 ID 含 K/L 写脚本 signals、独立发现 flags（无则空数组）、finding（原卷、证据、原判和结论）。

| 信号 | 追加核验 |
|---|---|
| `all_fail` | 三卷同失，含三卷原票一致判零后有改判的情形。`question、answer、rubric、judge、tools` 分别写题面能否推出、原证据是否支持、规则是否多要、评分者是否漏读、统一工具能否取得必要材料。每项独立举证，再逐卷归因 |
| `two_fail` | 两卷失分。以通过卷为对照，核实差异是否足以改变判定 |
| `dispute` | 原票与汇总不同，`adjudication` 说明具体分歧、裁决与其余卷是否受影响。保留原票与汇总判卷的裁决记录 |
| `cap` | 原票或汇总出现风险，在 `risk_check` 核对原句、适用前提、纠正或否定语境及封顶影响 |
| `multiple` | `independence` 逐项说明与同卷其他扣分是否独立 |
| `all_pass` | `consistency` 对读三卷是否有相互冲突的主张同时获分，以及正确结论是否掩盖了错误前提 |

额外发现的问题在 `flags` 按实登记并补对应记录。`contradiction` 对应 `conflict_check`，`synonym` 对应 `equivalence_check`，`same_error` 对应 `shared_cause`，`new_source` 对应 `source_check`，`linked` 对应 `reverse`。`context` 必须回到上下文承接对照。多项触发逐项处理。

凡另发现异常，或出现 `all_fail、two_fail、dispute、cap` 中任一项，独立审阅者即使同意所有原判也要分别填写 `support`（支持给分的最强理由）、`against`（支持扣分的最强理由）、`decision`（原句、证据、判据及裁决）、`control` 和 `outcome`。专业项 `control` 取本行实测的正确变体类型，承接争议取 `context`。K、L 写实际轨迹或表达对照。不能编造不存在的反证，查无依据时记录排查的具体解释和排除理由。

## 复验后再放行

`outcome` 仅在核实后写 `confirmed` 或 `regraded`。同轮改判须保留异于最终判定的原票，另在 `replay` 记录原判、改判、受影响卷及分数变化。仅判卷错误按原规则复判同类表述。共同误判另核异例复验记录。未决问题保存在本卷、`pilot.issues` 和总记录，全部核结后分别写空数组。

每次返修另建版本，按[分级返修](../../bench_shared/focused.md)对照判定与全卷分数，验证原缺陷与新增反例。题目纠错、题文或作答条件改变时，重审后立即提醒用户按新版重新提交三份试答，从 0/3 另收。终审在 `review.pilot_check` 写明试图推翻的判定、原始证据、复验结果和剩余边界。
