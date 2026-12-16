# 共用证据台账

一题一套内部记录。先核上游，再核[评分关联](criteria.md)。仅审查保留原件、重建可查关联并注明缺口。冻结回放用原清单，不补签。交接或重发必须在该版本完成实查。不能虚构身份、原件、日志或判断。UTF-8 文本，附件路径相对各记录且在该目录内。文件摘要取实际字节 SHA-256 小写十六进制。可在出题技能运行 `python3 -B scripts/prepare_record.py receipt 记录目录 相对路径` 生成 path、sha256。无原生文件时按权限逐字保存交付与任务定位。

## 从来源到主张

- 根级 task_id、revision、question、mode（direct、synthesis、reuse）、cutoff、authors、issues、requirements、sources、evidence、claims、openness、handoff、review。日期 YYYY-MM-DD，无指定截止用检索日并解释。authors 含实际制答、裁决、补查、修改者。稳定非空 ID，引用数组去重。requirements 每问映射主张 ID，至少一个非补充项。
- sources 按来源 ID 保存 url 或原件标识、version、published 对应版本首次公开日、accessed 实查日，label 默认来源 ID，标记唯一。按主张选原件，多次披露分别留证但研究去重。截止后更新、题外背景和未决冲突另存。版本变化、撤稿、同源疑问做[影响回查](impact.md)。
- evidence 按证据 ID 保存 source_id、locator 具体表行或条款、excerpt 可核短摘、fact、boundary 人群时间终点层级、counter 反证与冲突、capture 原文留证相对路径、sha256。记录抽取方法。授权范围内留原件或必要摘录，留证摘要只绑定留证。摘要只能支持明载内容。区分不能取得、未报告、检索后仍不足，否定判断记录日期、范围和反证。
- claims 以最小可独立改变结论的事实为单位。按 ID 写 quote 待发原句、source 原始定位、boundary 限制、verified 和 numeric 布尔值、evidence_ids、decision、reason。核对数字、决策条件、反例与推断上限。多个证据与主张可交叉关联，不留游离记录。
- 独立逐条打开原件。decision 取完全支持、有条件支持、部分支持、与原文矛盾、无法核实。有条件支持的 condition 必须逐字可见于答案或判据。后三者分别收窄、修正、补证或改为已核实的有限未知，重审后方能关闭。

<a id="numeric-check"></a>

numeric=true 附 calculation，按[原数、单位、复算、反例](numeric.md)实测。直报且无法重估的统计量按直接事实核对。synthesis 另按[六稿、初裁、补查和终裁](production.md)记录 production。

## 必要条件与其他可接受答案

新题与实改在独立审阅前完成。每个主张只取一种 role。explicit 为明问，necessary 用 necessity 说明删除后为何失真、不可核或误导，conditional 用 when 逐字摘出 quote 中的触发前提，只约束该路径。仅 background 设 supplement=true。与证据支持层面的 condition 分开。

openness 与 requirements 同键。逐问填 access，说明允许工具在指定日期能获得哪些资料和层级，未定假设试答前复核。alternatives 逐条写独立找到的 answer、boundary、evidence_ids，连同替代来源登记、核实、关联影响。唯一解才用空数组并以 exclusive 说明搜索和排除依据，仍接受同义表达。存在替代时省略 exclusive。

<a id="task-handoff"></a>

## 内部任务交接

新题根级 `task_id` 与 `task_identity` 依[项目题号规则](task-identity.md)填写，纳入独立终审依据和上游摘要。`handoff.original` 仅填改写前完整原问，补充条件另存 `handoff.conditions`。

handoff 写 schema=bench-handoff-v1、original 原问、ability、difficulty_source、materials 可见材料与限制、minimum_answer 可独立提交的最小充分答案全文、minimum_by_need 按全部小问逐一摘该答案原句。保留明问、必需论证及所选路径前提。另记合法替代，不要求同卷列全。以上不发给试答者。

handoff.mode 可取 open、prompt（必要材料在原题）、attachment、closed、clarification。retrieval 默认 combined，明确限指定平台 MCP 时取 mcp-only，禁止检索取 none，未定取 pending。closed 只能 none。试答仅支持 open 或 prompt 且允许前两种检索。按[试答条件](../ls-research-rubric/references/model-pilot.md)逐问核验，缺口保留原题，标明未完成及恢复条件。

<a id="delivery-checks"></a>

## 提交前的独立复核材料

制作、找错、终审各自独立，保留各自原件。review.evidence 指向独立终审 JSON，程序禁止从制作台账生成终审意见。先独立摘题意，再查成稿中的断言、否定、例外与更正，最后对台账。终审件应含

- task_id、revision、reviewer、sha256 待发全文摘要、challenger、challenge 找错记录及原始定位、rebuttal 逐项裁断与证据、issues 未决数组、requirements 每问题面原句、claims 每项答案原句、scope_check 最有力异议、另一路径实查、裁决及实体名称、别名、角色与去重。synthesis 另填 counter_search、workflow_check、disputes，检查十人互异、隔离、原稿和补查处置，禁止用补查代替独立反查。reuse 另写 prior_version、reuse_check。
- source_checks 按正文实际引用的 HTTP(S) 来源 ID 写全部 evidence_ids、checked 实查日和 finding 具体位置、事实及限制。无网址可省或填空对象。逐条打开待发链接查落地版本、日期、专业用语与数值口径。题干链接作为依据须在答案引用。published 不晚于 cutoff，checked 不早于 accessed。可事后查历史原件，禁止用当前状态倒推。保留参数和版本，仅忽略纯 PDF 页码片段，页码仍查 locator。失效或不足须换原件、同步修订重审。封闭题只核允许材料。[离线校验](../delivery_checks.py)不能核实网站和事实。

## 绑定审阅过的材料

1. 终审核准实际定稿和 `python3 -B scripts/evidence_trace.py 上游核验记录.json --review-basis` 输出，将结果写入独立终审件 basis_sha256。该摘要覆盖除 review 外的上游记录。
2. 填上游 review 的 reviewer、evidence、evidence_sha256 终审件摘要、sha256 待发件摘要、approved 布尔值。两处 issues 均空且真实审签通过才放行。
3. 在对应技能目录用 `python3 -B scripts/evidence_trace.py 记录.json` 计算 review.trace_sha256，先上游后下游，再执行各自验收。来源、输入、裁决、映射或版本变化即使结论未变也要重新核验。保留新旧原件、定位、原因、反证与复验，不得只更新摘要。
