# 1211 内部记录

可运行 `python3 -B scripts/prepare_checks.py --table 新表.xlsx --split 拆项.json` 为默认权重新表提取考点、H 原句、文件摘要、未审试卷和边界空表。结果仅为草稿片段，补全实查材料，禁止覆盖已签记录。冻结清单只用 [check_release.py](release.md#冻结与正式评测) 生成。

保存在本题目录。工具将[拆项记录](granularity-review.md)原样带入 `split`。核对每条非背景候选的 `split_links`，填写可见 D/E 原文。完成实际校准与边界记录后，用 `granularity_review.py table 验收记录.json` 更新 `split_alerts` 并核实新增提示。终审填写 `review.split_check`。

内部 JSON 由制作记录和真实初判整理，不要求用户填写，不随成品交付。盲判者只接收允许的题面、判据、答卷与可见记录，不给预期或表中隐藏答案。各字段约定如下。

- `task_id` 对应首页 D19，`revision` 为本次版本，`upstream_review` 为上游通过记录定位。所有参与制作和裁决者列在 `authors`，`judges` 登记三个独立 AI Judge，以互异且可追溯的标识区分。上游作者、找错者和终审者不参加初判。`ballots` 和 `ballot_sha256` 均以初判者标识为键，分别给出最小充分答案三张独立原票的相对路径和文件字节摘要。根级 `judge_plan` 按[预设正反例及判票格式](judge-reliability.md)登记。原卷记录须包含判卷人、试卷标识和逐项依据，禁止共用一份或仅复制改名。`high_impact` 仍标识是否高影响，不改变所需票数。`issues` 只列尚未关闭的缺陷，历史另存。
- 专业项用 `checks[考点ID].fact_relations` 关联可见 D/E。按[事实核查](fact-review.md)保留各票独立摘录、每卷核查和共同误判复验。新清单的 `fact_plan_sha256` 固定这些关系。
- `pilot` 按[试答凭据](pilot-record.md)登记。定题即收，前三项质检通过且原卷收齐后才盲判。首轮三卷九票，返修按[改动范围](../../bench_shared/focused.md)留新票和对照。
- `requirements` 是题面要求到完整考点 ID 数组的映射。`checks` 以实际完整考点 ID 为键，每项含 `basis`（题意、答案原句或过程条件）、`source`（证据位置）、`aligned`（核对通过为 true）、`negative`（单项试卷记录）。仅 K 项另含 `missing`（缺轨迹试卷）和 `required_skills`（本项必须调用的具名 Skill 数组），终审逐项核对任务原文和 D/E 栏，不能按实测结果倒填。
- `gold` 按实际评分行顺序逐项写入定稿的 0、1、? 字符串。`gold_evidence` 指向完整逐项判卷依据。逐题填写 `scope`，仅交付设计用 `design`，要求正式得分用 `score`。`trace_basis` 为真实平台记录或实际缺失原因。缺轨迹测试用 ? 仅标记 K，其他反例用明确标识的合格过程对照，不能混入定稿得分。
- `identified_risks` 为独立枚举的高影响错误。`hazards` 按[三组风险对照](risk-1211.md)填写 `id`、`eligibility`、`trigger`、`ordinary`、`severe`、`control`，三组各填 `risk_matches`。无风险时两处均为空，写 `no_hazards_reason` 并独立确认。
- 每份校准卷用 `submission` 存整卷原文，空卷填空字符串。`edit` 提供精确改动或唯一卷定位，`evidence` 指向可还原的初判和裁决。局部按 `scope` 内的表序、整卷按完整表序提供 `expected` 和 `actual` 两个等长字符串，`expected_hits` 和 `hits` 是预期及实际触发风险的完整考点 ID 数组。每个实际命中还须在 `hit_quotes` 按完整 ID 附本卷逐字触发原句，无命中时省略或填空对象。整卷 `final` 为实际封顶后 0–1 小数，至少保留四位小数，局部和缺轨迹卷填 null。若预期与实判有分歧，保留事前预设及原票，按最终裁决核结并按实判复算。
- `review.fulltext_review` 按[独立全文复核](fulltext-review.md)留存盲读附件及逐来源双向比对。正式验收、冻结和回放时校验，原清单未设此项的历史回放除外。
- `review` 含 `reviewer`、`approved`（布尔值）、`answer_sha256` 和 `rubric_sha256`（最终文件字节的小写十六进制摘要），以及四条实际审核依据 `content_check`、`risk_check`、`artifact_check`、`replay`。赋权专项提示按下节处理，其他结构提示在 `audit_resolutions` 将原文映射到已解决的核验依据。非标准 Markdown 另在 `layout_check` 说明题文边界，正文中仍须含完整 B3。

新版设计记录另含 [boundaries 与 review.boundary_check](boundary-record.md)，使用相同试卷格式。逐项 negative 和 reverse 测普通未满足情形，严重错误另用 severe 测试。

<a id="local-checks"></a>

### 集中找错和局部复查记录

第②步使用[组合材料及原票格式](calibration-bundles.md)。新组卷执行 `calibration_bundles.py --preflight` 核范围、改动和预期风险。多个考点可同时失分。已有组合卷保留原始材料，按[最终裁决](calibration-bundles.md#decision)登记轮次和裁决。`stages.bundles` 保存局部反例及正确变体。每条变体的局部范围取直接引用它的所有考点及关联项并集。

在评分技能目录执行。首次用 `prepare_checks.py --table` 生成草稿时保留 `judge_plan.stages`。先保存初稿和 `baseline` 逐行摘要，统一修改后不要用新表覆盖本轮基线。跨轮以该轮修改前版本为基线。已留证的旧式全量记录仍可完整校验，局部记录不得删掉阶段字段。

- `scan` 按初稿和现稿全部 ID 记录逐项核查发现或排除理由。`findings` 按问题编号写 `problem`、`targets`（改动 ID 数组）、`fix`。改动包含增删、权重及题面变更，删除项同时列出承接或受影响的存续项。无问题用空对象。未解决项继续列在顶层 `issues`。
- `links` 以数组记录人工核实的关联，例如 `{"ids":["A3","A4"],"reason":"同一证据缺失可能扣两次"}`。实际用完整 ID。脚本自动加入 D/E 共用主张的双向关联。旧关联消失、间接传递、共享条件、风险或互斥等另补实际影响关系，独立复核遗漏。范围扩大后重新计算。全局权重和分母在末轮复算。
- 执行 `python3 -B scripts/calibration_scope.py 验收记录.json 评分表.xlsx`。命令只读，集中列出变更 `changed`、本轮复查并集 `recheck`、逐项范围 `scopes`、局部摘要 `local_hashes` 和待补清单 `problems`。首次运行可能因缺复查记录退出 1，按清单完成实测再查。`rechecks` 恰按并集的每个 ID 记录 `failure`、`neighbor`、`variant` 三类实测依据或可追溯定位。未受影响的项目不再填一次。
- `checks[id].negative` 和 `fairness.rows[id].wrong` 采用相应 `scope`。K 缺轨迹、正确变体、推理、单风险、边界和反向对照也按实际局部范围填写，多个直接目标取范围并集、去重后按表序排列。共用正例覆盖所有引用项及其关联，范围不同可分别登记。整卷对照省略 `scope`。局部仅记录本范围的判分、理由、事实和风险。不得把未判行补为 1 或 0。重叠项在同文同条件同轨迹下判定及风险必须相同。
- `stages.panels` 按相同 `scope` 合并第③步尚未由同一材料三审核实的风险对照。此前逐份校准的记录仍包括专业项 wrong 和 K/L negative。每组含 `scope`、`calibration`、`trials`，凭据沿用[盲判格式](judge-reliability.md)。局部预设加 `scope`，`rubric_sha256` 用对应 `local_hashes`，原票与预设一致。裁判名单、权重和过程项取本版对应行。按[精简规则](../../bench_shared/focused.md)设置 policy、priority 和 review.focus。普通一票、重点三票，原文、条件、判据、证据或范围变化即重测。受影响组必须本轮新票。无影响的原组连同原版本凭据保留，禁止复制换名。
- 局部全部核结，给上面的命令追加 `--ready` 集中检查局部对照、分组和票数。仍有缺口时不输出签核摘要，补齐后把 `stages_sha256` 写入**末轮预设文件**。根级 `judge_plan.calibration` 和 `trials` 只用于最后一批整卷，绑定本版工作簿实际摘要。正例取最小充分答案，必要时单列 `fairness.minimum`。另在 `judge_plan.integrated` 登记一份整卷综合反例及 `targets`（直接失分 ID 数组），优先组合可共存、可能干扰的错误。该卷逐项齐判，额外失分保留逐项裁决依据。最小充分答案、综合反例和 `multi_risk` 不可只判局部。摘要同时固定局部记录和实测内容。末轮预设与局部凭据、当前版本有冲突不得签发。预检只查结构，正式验收另核原票、事实、裁决及文件。

<a id="weight-review"></a>

### 按研究目标核对赋权

1. 制表前用一句话写下本题最终要交付的结果或决策，记入根级 `weight_plan.goal`。按[定档规则](scoring-design.md)比较不同遗漏的后果。不要从模块名称或表中已有分数倒推角色。
2. 用 `prepare_checks.py --table` 提取实际有考点的 A–J。按表序核对 `weight_plan.modules` 下各字母的 `ids`、`weight`，补入 `role`（核心、分析、支撑）、`quote`（原问或 B3 的逐字片段）、`loss`（其余全对时删掉该模块的具体损失）。各模块分别说明。核心至少对应一个最终成果。用户、数据集指定或同版复建的例外在该模块另记 `override`，含 `source`（user、dataset、frozen）、整数 `weight` 和原件定位 `basis`。角色仍据研究用途填写。
3. 终审在 `review.weight_check.comparison` 记录模块间的相对重要性、实际条数乘权重后的占比和普通删项实测是否符合预期。对照已核的 `checks[id].negative`，分别核目标项及连带损失。只看普通失分，风险封顶另验。独立核对原问、指定依据和实测卷，脚本只检查记录、分档和算术。

以下情形在 `review.weight_check` 下分别补核。草稿按默认分档提示，终审按实际任务角色重算。缺依据退回，确认合理可保留原权重。

| 字段 | 触发情形与复核内容 |
|---|---|
| `all_five` | 至少两个有考点的专业模块全为 5。结合各自的删除损失，说明为什么都是并列核心，或核对指定依据。 |
| `support_over_core` | 支撑项合计占分超过核心项。核查重复拆项、支撑条数与目标的关系。 |
| `loss_order` | 较低档的普通反例损失达到或超过较高档。回查提示中的考点、连带扣分和例外依据，说明保留理由或返修重测。 |

新清单以 `weight_review_sha256` 绑定方案与终审意见。已冻结版本凭原清单、冻结标识及独立清单摘要回放，不追改。

### 连带失分和联合风险

1. **连带失分**　每项注明独立受损成果，用原句和可见判据核对。多项失分或实判偏离预期，按[最终裁决](calibration-bundles.md#decision)填写 `loss_reviews`。已有 `dependency_review` 原样保留，核结后无需逐项另出反向卷。
2. **并发与互斥**　风险行至少两行时，在顶层 `multi_risk` 数组保存独立联合试卷，每卷同时触发至少两个不同风险行。逐卷核对完整命中集合和最低上限，联合卷主动触发的多行无需另证连带，超出命中集合的失分仍逐项验证。每行至少参与一次。若某行与其他行均无法同时触发，在 `exclusive_risks` 以该 ID 记录 `reason`（具体互斥条件和可见条款）和 `control`（只触发该行的独立边界卷，改动须与严重卷不同）。独立终审核实排除依据。

### 推理检查的内部记录

在原记录中增加以下字段。预判与试判分开保存，场景编号仅用于内部对应，不占评分行。

| 字段 | 填写及检查要求 |
|---|---|
| `reasoning.plan` | 生成候选评分行前留存的错误分析定位，含日期、题意、证据位置和允许的解释。 |
| `reasoning.excluded` | 不适用的 R 编号到具体理由的对象。没有排除项时用空对象。 |
| `reasoning.scenarios` | 按场景编号索引。每项有 `types`（R 编号数组）、`need`（与 requirements 的题意键相同）、`boundary`（条件和结论上限）、`fault`（足以误导该项的具体推论）。R01–R12 各自须被采用或排除，二者互斥。清单外错误可用 RX。相同推论合并类型，不同推论分开。 |
| `reasoning.tests` | 场景编号须与 scenarios 完全相同。每项有 `id`（该题意下的完整专业考点 ID）、`fail_quote`（题目页 E 列可见的实质触发原句，风险行普通反例引第一段正文，高影响反例引第二段正文）、`mode`（append 追加或 replace 替换）、`positive`（完整合格对照卷），以及 `negative`（普通错误卷）或 `hazard`（同一考点 hazards 中的错误名称）二选一。 |
| `review.reasoning_check` | 独立终审对推理覆盖和误伤的复核依据，含新发现和处理结果。 |
| 顶层 `conditions` | 只写统一的作答条件，含可用工具、材料范围和限制，须与发题时的工具条件文件一致。评分版、权重和内部判据另记。不要填某一答卷的实际执行结果。 |

正反卷均按前述试卷格式填写，包含准确改动、范围内逐项预期与实判、风险和适用的最终分。普通反例目标为 0，不触发风险。合格对照全为 1，无风险。高影响反例直接复用已经测试的 severe 卷。可按场景选择 append 或 replace，不能用同一反例冒充多种独立错误。相同的测试可同时满足原有逐项试错要求。无推理场景时，scenarios、tests 均为空对象，逐类说明排除理由并给出 `reasoning.no_inference_reason`，仍须完成已有逐项试错。
