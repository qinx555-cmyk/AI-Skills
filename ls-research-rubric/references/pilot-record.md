# 1211 试答凭据

评分记录根级的 pilot 统一包含下列字段。文件凭据使用本题目录内的相对路径 path 和原文件字节摘要 sha256。

| 字段 | 记录内容 |
|---|---|
| coverage | 与本题 `可答性.json` 和进度文件一致，原签以 `coverage_sha256` 核对 |
| crosscheck | 各考点的跨卷核查、反向对照和裁决 |
| draw | 本题本版唯一的原始抽签 JSON 文件凭据 |
| failures | 仅发生替补时提供故障 JSON 文件凭据，须能按原签复算实际名单 |
| trials | 恰好 3 条独立试答记录，每个实际入选模型一条。按模型和批次核对，不依赖答卷顺序 |
| comparison | 三卷按考点对照的发现、证据与处置结论。无分歧也要写明查了哪些共同遗漏，不能填“无”或“同上” |
| difficulty_check | 对照上游 `ability`、`difficulty_source` 和实际检索记录，核对失分是否源于目标能力、题干捷径、资料不可达或其他干扰，说明证据和处理 |
| extra_claims_check | 逐卷查新增断言，尤其核查至少两卷都补写的日期、数字、归因等。写明原文依据及处置，未发现时说明核对范围。未预设为扣分条件的内容不得临时追扣 |
| issues | 有跨卷争议时记录未决项。新版通过时必须显式填写空数组 |

每条 trials 记录分别提供下列内容。

| 字段 | 记录内容 |
|---|---|
| model、run_id、solver、isolated | 实际模型、执行批次、独立答题者标识和隔离确认。前三项各自不可重复，隔离须为真 |
| source、api_call | 新试答来源为 `approved-model-api`。逐卷提供 `v3` API 回执文件凭据，核对模型、平台响应 ID、输入摘要、输出上限、批次、抽签和原卷摘要。原签 `catalog.retrieval` 与三卷回执 `binding.retrieval` 须一致。`rounds[].calls` 留存各轮实际工具调用，不能替代 K 项指定技能的同卷轨迹 |
| submission、grade | 本卷 UTF-8 原文和判卷 JSON 的文件凭据。三卷文字相同也分别保存，不共用原卷、判票、判卷或轨迹文件，不能借用定稿、原始证据或制题初稿 |
| ballots | 每卷恰有三个匿名原票文件凭据，按登记的三个 AI Judge 标识分别映射。三份答卷共九张，汇总判卷不能充当原票 |
| losses | 各零分项的原因、依据和原卷定位，满分写空对象 |
| environment_check、dependency_check | 有环境事件时写前者，同卷多项失分时写后者。详见[逐项归因](fair-review.md) |
| recheck | 每个完整考点 ID 对应复核意见，含得分、失分与待核。按需引用答卷和原文 |
| question_check、answer_check、rubric_check | 分别写题目可答性和遗漏、定稿与证据、评分公平性及修订依据。即使满分也逐一核查 |
| issues | 未决缺陷数组，三卷均为空才可通过。已关闭争议与退回历史另存 |
| trace | 本卷任何 K 已判时，提供该卷轨迹文件凭据，另含 run_id、submission_sha256 及 decisions，按[同卷轨迹](release.md#同卷轨迹)核对。decisions 按已判 K 的完整 ID 逐项记 pass（布尔值，与 0/1 一致）、excerpt（轨迹原句）、required_skills、call_ids、reason。不能借用定稿或其他卷的轨迹。K 全待核不填轨迹 |

判卷 JSON 记录 judge（登记的独立盲判者或该组原始票汇总者）、verdicts（逐项 0、1 或仅 K 可用的问号）、reasons（逐项依据）和 hits（触发风险的考点与答卷原句，无触发用空对象）。盲判锁定后由主控关联 model、run_id、submission_sha256、draw_sha256，保留原始匿名判票。逐项依据和 recheck 都须恰好对应本版全部考点。

每张原始判票 JSON 记录 `blind: true`、judge、run_id（匿名答卷批次）、submission_sha256、draw_sha256、verdicts、reasons、hits，K 待核时另记 pending_reason。判票不含 model、solver。发给评分者的批次标识不可泄露模型身份，证据绑定由主控在盲判后完成。汇总人须为该卷初判者之一。任一判票与最终判分或风险不同，grade 另附 adjudication，记录裁决人、分歧项、依据与处理，原判不改。同时在 `grade.disputes` 按[争议项回查](judge-reliability.md#disputes)逐项记录。独立终审核实原件及隔离记录，禁止从汇总结果复制原票。

每卷单独复算。total 是固定权重之和，raw 是通过的权重之和，final 取 raw/total 和各触发上限的最低值，至少四位小数。缺 K 轨迹时本卷填 pending_reason，保留分母，raw 和 final 均为空值，可继续审查内容项。若缺失影响题目可判性，另开缺陷。

先记完试答和终审再封记录摘要。规则冻结标识不含随机结果。同版同文件可核验复用，题文、答案、评分表或条件变动时不可挪用旧抽签。按[冻结清单](release.md#冻结与正式评测)独立固定试答材料摘要。正式判卷按制表时相同标准核验原有三卷，字段缺失不能触发历史兼容。旧版只有单独的只读比对入口。其他量表同样用三个模型试答，抽签传入实际规则文件，逐项复算按该量表执行。

程序核对文件、身份冲突、版本、名单、逐项完整性与算术。原始调用和故障是否真实、隔离是否有效、对照结论和原判是否成立须另行独立复核。禁止用模拟样本、作者代答或补写的执行记录冒充真实试答。
