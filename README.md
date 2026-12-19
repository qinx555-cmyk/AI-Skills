# AI Skill 仓库

面向 AI 项目开发、知识库 RAG、视频内容分析、医疗行业 FDE 与模型评测的可复用 Skills。仓库统一命名为 `AI-Skills`，包含以下六个独立 Skill，以及一个 Excel 办公插件。

| Skill | 用途 |
| --- | --- |
| [ai-healthcare-fde-skill](ai-healthcare-fde-skill/SKILL.md) | 原有医疗 AI FDE 项目设计与治理 |
| [ai-project-engineering](ai-project-engineering/SKILL.md) | Vibe Coding 项目记忆、需求核对、模块边界和行为验收，减少无依据的推断与错误修改 |
| [benchmark-method-design](benchmark-method-design/SKILL.md) | 从真实问题出题，核验参考答案、证据版本与数值计算 |
| [ls-research-rubric](ls-research-rubric/SKILL.md) | 根据定稿制作和核查 1211 评分表，检验权重、风险触发和封顶结果 |
| [rag-knowledge-chunking](rag-knowledge-chunking/SKILL.md) | 清洗与结构切割，保留标题上下文、表格关系和来源范围 |
| [video-content-analysis](video-content-analysis/SKILL.md) | 解析短视频分享链接，交叉核对内容，生成拆解与落地方案 |

## Excel 办公插件

[Excel 单元格阅读器 v1.1.1](plugins/cell-reader-excel-addin/README.md)：在右侧面板查看当前单元格完整内容，支持复制、编辑与文字格式设置。它是 Microsoft Excel Office Add-in，按目录内说明单独安装。源码使用 MIT 许可证。

## 安装与调用

把需要的完整 Skill 目录复制到所用 Agent 的技能目录。例如 Codex 的 `$CODEX_HOME/skills`（未设置时通常为 `~/.codex/skills`）。如有同名目录，先备份并比较，不要直接覆盖。出题和评分可分别使用。安装其中任意一个时，请将 [bench_shared](bench_shared/trace.md) 整个目录和根目录的 `task_identity.py`、`loop_guard.py`、`delivery_checks.py`、`loop-guard.md` 一并放在技能文件夹的上一级。完整流程需要两个 Skill 并列存放。

```text
使用 $ai-project-engineering 帮我开发或修复这个项目，先核对实际入口、需求和模块边界。
使用 $benchmark-method-design 将这个真实问题转成评测题，给出经过核验的标准答案和依据。
使用 $ls-research-rubric 根据已经定稿的题目和答案，生成评分表并验证风险判据。
使用 $rag-knowledge-chunking 切割这份 Markdown，输出片段和来源完整性报告。
使用 $video-content-analysis 分析这个视频链接，区分视频主张、外部证据和推断。
```

## Benchmark 评测

出题与评分可分别使用。需要完整流程时，先核实题面、标准答案和证据，再用定稿制定评分规则。评分目录内置 [1211 模板](ls-research-rubric/references/template-1211.md)。每行只要 I 列有风险类型，E 列就须写明[普通失分条件、风险触发条件和非触发例外](ls-research-rubric/references/risk-1211.md)。

新题先按[题号规则](bench_shared/task-identity.md)核对登记来源。S01、S02 需要本地任务汇总表，仓库不含业务数据。出题与评分沿用同一题号，生成的考点编号从 `题号-C001` 依次递增。

在仓库根目录可用 `python3 -B bench_shared/guide.py question` 查看审题规则。其他阶段可选 `answer`、`design`、`table`、`calibrate`、`pilot`、`release`。

在仓库根目录用 Python 3.10+ 运行以下检查。

```bash
python3 -m pip install "openpyxl>=3.1"
python3 -B -m unittest discover -s tests -p 'check_*.py'
python3 -B tests/bench_loop_checks.py
python3 -B tests/check_boundary_cases.py
python3 -B tests/check_skill_examples.py
```

这些测试只使用临时构造的样例。新制题使用[人工试答](ls-research-rubric/references/model-pilot.md)，由用户在相同条件下转交三份独立答卷。定题后即可收卷，前三项质检通过后再盲判。无需试答 API、密钥或检索日志。答卷、轨迹、工作记录和冻结清单请保存在仓库外。

[评分校准](ls-research-rubric/references/calibration-bundles.md)与[真实试答评分](ls-research-rubric/references/pilot-focus.md)各自最多三轮。已完成的九票按本版断点续作，核查分歧、风险、决策和抽样项。按[验收流程](ls-research-rubric/references/release.md)核结后再冻结，未决问题不会因达到轮数而自动通过。历史冻结材料沿用原清单回放。

## 独立脚本

以下 RAG 和视频脚本使用 Python 3.10+ 标准库。视频内容读取需要 Agent 的浏览器和网页搜索能力，链接脚本本身只解析跳转和候选 ID，不下载视频或转写音频。

```bash
python3 rag-knowledge-chunking/scripts/chunk.py input.md --out chunks
python3 video-content-analysis/scripts/resolve_video_link.py 'https://www.douyin.com/video/<视频ID>'
python3 video-content-analysis/scripts/md_to_html.py input.md output.html
python3 video-content-analysis/scripts/verify_html.py output.html
```

视频解析目录已内置 HTML 转换和校验脚本，不需要另外安装 `markdown-to-html`。转换器支持轻量 Markdown 和基础 Mermaid LR/TD 流程图，不是完整 CommonMark/Mermaid 引擎；复杂嵌套列表和 TD 分支布局需人工复核。只转换可信 Markdown，不能将它当作不可信内容清洗器。基础校验可能将代码中的 Markdown 标记误报为残留。

RAG 脚本接受经核对的 Markdown 或结构块 JSON，不自带 PDF/OCR、Embedding 或 Rerank。质量报告检查解析后文本的来源覆盖，不等于原件解析准确或检索质量达标。目录内平台接口文档仅为原集成示例，该平台不包含在本仓库中。

## 许可与来源

`ai-project-engineering`、`rag-knowledge-chunking` 和 `video-content-analysis` 各自使用目录内的 MIT LICENSE，允许复制、修改和再分发；原医疗 FDE Skill 的许可状态保持不变。视频方法文档保留来源说明和实现边界，原视频、转录原文、私人资料、账号凭据与业务数据不包含在仓库中。第三方素材的权利归各自权利人所有。

---

## 原医疗 FDE Skill 说明

# ai-healthcare-FDE-skill

一个面向医院、药企、CRO、IVD 和医疗器械企业的 Codex Skill，用于把医疗 AI 需求转化为可运行、可验证、可审计、可复用的 FDE 项目。

本项目由文章《AI如何赋能医疗行业》整理而成，保留了文章中的核心框架：AI Native、五维准入、R1–R3 风险分层、Stage 0–7、Human-in-the-loop、Golden Dataset、Delta/Echo 行业反馈和数据隔离。原始 Word 文件未被修改，也未包含在仓库中。

## 能做什么

- 评估医疗 AI 项目是否应当启动；
- 映射真实业务流程并识别 AI 介入点；
- 制定 Baseline、KPI、Demo/PoC 和真实数据验证方案；
- 设计生产上线、审计、回滚和人工升级机制；
- 把客户项目经验抽象为可复用行业资产；
- 输出可直接填写的准入、Stage Gate、验证、验收和 Echo 评审模板。

## 使用方式

将 `ai-healthcare-fde-skill` 目录安装到 Codex Skills 目录，然后调用：

```text
$ai-healthcare-fde-skill 请评估一家 IVD 企业的研发实验记录自动化项目，并给出 Stage 0–7 实施方案。
```

Skill 内部名称按 Codex 规范使用全小写 `ai-healthcare-fde-skill`；GitHub 合集仓库名称为 `AI-Skills`。

## 重要边界

本 Skill 提供项目设计和治理方法，不替代医生、研发、RA/QA、隐私、法务或其他法定责任人的专业判断。AI 不应自动作出最终诊断、治疗、质量放行、CAPA 关闭或正式注册提交决定。
