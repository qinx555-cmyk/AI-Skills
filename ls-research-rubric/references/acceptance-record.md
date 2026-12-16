# 1211 内部记录

可运行 `python3 -B scripts/prepare_checks.py --table 新表.xlsx` 为默认权重新表提取考点、H 原句、文件摘要、未审试卷和边界空表。结果仅为草稿片段，补全实查材料，禁止覆盖已签记录。冻结清单只用 [check_release.py](release.md#冻结与正式评测) 生成。

内部 JSON 由制作记录和真实初判整理，不要求用户填写，不随成品交付。盲判者只接收允许的题面、判据、答卷与可见记录，不给预期或表中隐藏答案。各字段约定如下。

- `task_id` 对应首页 D19，`revision` 为本次版本，`upstream_review` 为上游通过记录定位。所有参与制作和裁决者列在 `authors`，`judges` 登记三个独立 AI Judge，以互异且可追溯的标识区分。上游作者、找错者和终审者不参加初判。`ballots` 和 `ballot_sha256` 均以初判者标识为键，分别给出最小充分答案三张独立原票的相对路径和文件字节摘要。根级 `judge_plan` 按[预设正反例及判票格式](judge-reliability.md)登记，校准通过后才进入试答。原卷记录须包含判卷人、试卷标识和逐项依据，禁止共用一份或仅复制改名。`high_impact` 仍标识是否高影响，不改变所需票数。`issues` 只列尚未关闭的缺陷，历史另存。
- `requirements` 是题面要求到完整考点 ID 数组的映射。`checks` 以实际完整考点 ID 为键，每项含 `basis`（题意、答案原句或过程条件）、`source`（证据位置）、`aligned`（核对通过为 true）、`negative`（单项试卷记录）。仅 K 项另含 `missing`（缺轨迹试卷）和 `required_skills`（本项必须调用的具名 Skill 数组），终审逐项核对任务原文和 D/E 栏，不能按实测结果倒填。
- `gold` 按实际评分行顺序逐项写入定稿的 0、1、? 字符串。`gold_evidence` 指向完整逐项判卷依据。逐题填写 `scope`，仅交付设计用 `design`，要求正式得分用 `score`。`trace_basis` 为真实平台记录或实际缺失原因。缺轨迹测试用 ? 仅标记 K，其他反例用明确标识的合格过程对照，不能混入定稿得分。
- `identified_risks` 是先行独立盘点的具体高影响错误名称数组。`hazards` 以每个名称为键，按[六份对照](risk-1211.md)填写 `id`、`eligibility`、`trigger`、`positive`、`ordinary`、`severe`、`append` 和 `control`。连同 `checks[id].negative` 逐卷填 `risk_matches`。无风险需两处均为空，记录 `no_hazards_reason` 并由终审确认。不能仅因 I 列为空就认定无风险。
- 每份校准卷用 `submission` 存整卷原文，空卷填空字符串。`edit` 提供精确改动或唯一卷定位，`evidence` 指向可还原的初判和裁决。按实际行序提供 `expected` 和 `actual` 两个完整字符串，`expected_hits` 和 `hits` 是预期及实际触发风险的完整考点 ID 数组。每个实际命中还须在 `hit_quotes` 按完整 ID 附本卷逐字触发原句，无命中时省略或填空对象。`final` 为实际封顶后 0–1 小数，至少保留四位小数，缺轨迹卷填 null。若预期与实判有分歧，保留原判，完成裁决后重测。
- `review` 含 `reviewer`、`approved`（布尔值）、`answer_sha256` 和 `rubric_sha256`（最终文件字节的小写十六进制摘要），以及四条实际审核依据 `content_check`、`risk_check`、`artifact_check`、`replay`。若结构脚本提示待复核，`audit_resolutions` 将每条提示原文映射到已解决的核验依据。非标准 Markdown 另在 `layout_check` 说明题文边界，正文中仍须含完整 B3。

新版设计记录另含 [boundaries 与 review.boundary_check](boundary-record.md)，使用相同试卷格式。逐项 negative 和 reverse 测普通未满足情形，严重错误另用 severe 测试。

### 连带失分和联合风险

1. **连带失分**　若单项试卷还使其他考点失败，在该试卷的 `dependency_review` 中以每个额外失败 ID 为键，分别记 `loss`（实际独立缺损）及 `reverse`（完整的反向试卷记录，字段同前）。反向卷恢复原目标，单独保留该独立错误，复判其余项全通过。无法分离时回到考点边界和重复扣分复核，不编造对照。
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
| 顶层 `conditions` | 该版本固定的任务、工具和判分条件。不要填某一答卷的实际执行结果。 |

正反卷均按前述试卷格式填写，包含准确改动、逐项预期与实判、风险和最终分。普通反例目标为 0，不触发风险。合格对照全为 1，无风险。高影响反例直接复用已经测试的 severe 卷。每个被映射的专业考点至少一次 append，不能用同一反例冒充多种独立错误。相同的测试可同时满足原有逐项试错要求。无推理场景时，scenarios、tests 均为空对象，逐类说明排除理由并给出 `reasoning.no_inference_reason`，仍须完成已有逐项试错。
