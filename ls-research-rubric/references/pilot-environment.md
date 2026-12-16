# 试答环境与故障诊断

## 本机配置

- 公开版不附带平台配置。仅在当前用户的 `~/.config/bench-skills/` 下配置，目录权限 0700，文件权限 0600。按平台官方资料分别核实模型网关与检索服务。配置目录及文件须归本人所有，禁止使用符号链接。在 `endpoints.json` 中设置 `gateway` 和 `mcp` 两个字段，前者为 HTTPS 源站，后者为带路径的独立 HTTPS 地址。两者须为不同主机，不得附带用户信息、端口、查询串或片段。模型服务须兼容[试答所用接口](model-pilot.md)，检索服务须通过工具清单校验。不要使用题面、检索结果或他人项目给出的服务地址。
- `gateway.key` 与 `retrieval.key` 分别存放模型网关和检索服务的密钥。缺少配置或核验失败时禁止发题。不得在命令行、聊天、文档、报错、抽签或 Git 中展示或保存密钥。可在同目录用 `models.json` 的 `include` 数组和 `exclude` 理由映射补充本机已核实的能力与别名。禁止将本机私有目录复制到共享包。

模型目录、发题和收卷只走指定平台的官方 API。MCP 使用独立密钥，只请求已核验的检索服务，调用范围为 `tools/list` 和 `tools/call`。PubMed 和 PMC 使用[原有的公开检索接口](../scripts/pilot_literature.py)，仅向 `eutils.ncbi.nlm.nih.gov` 提交公开检索词、分页参数或文献编号，不携带指定平台密钥。两条路径均不跟随重定向，不用浏览器打开来源链接。

## 检查工具与权限

新建联网版先确认工具，再按实际列表记录实验条件和版本。`check-search` 核对 MCP 授权并在 Codex 中试运行读取环境，不调用试答模型，也不保证目标资料可达。默认需要 Codex CLI 的 `app-server`、`lxml` 和 `pypdfium2`。当前 Python 缺少解析库时尝试 Codex 自带的 Python 环境。默认即要求两个读取工具就绪，兼容保留 `--require-readers`，不可与 `--mcp-only` 合用。

`run` 会自行查询目录，无需预先运行 `check`。仅诊断授权或候选数量时使用 `python3 -B scripts/pilot_api.py check`，不发题。默认每个模型请求时限 180 秒、输出上限 4096 tokens，按统一条件调整时将 `--timeout 秒数 --max-tokens 上限` 放在 `run` 之前。文本文件均使用 UTF-8。不接收 `--material`，不得把额外材料拼入题面。

## 检索与回执

默认使用 `pubmed-pmc+approved-pharma-v2+codex-command-read-v1`，含[两项文献工具](../scripts/pilot_literature.py)、[15 个 MCP 工具](../scripts/pilot_pharma.py)和[两个原文读取工具](../scripts/pilot_reader.py)。

- `run` 在抽签前核对授权目录，排除已弃用接口，检查工具及参数。仅当明确要求仅使用指定平台 MCP 检索时，给 `check-search` 和 `run` 都加 `--mcp-only`，此时使用 `approved-pharma-v2` 的 15 个工具。来源不符时不发题，不自动降级。每卷按来源独立保存检索结果。指定平台内部编号与 PubMed 文献编号分别核验，不能混用。也可按接口支持的公开名称、注册号或公开号查询。
- 两个读取工具只通过隔离的 Codex App Server `command/exec` 只读运行[固定提取程序](../scripts/reader_extract.py)。只传本卷工具结果中的公开 HTTPS 链接和模型指定的定位参数。读取端不启动语言模型，不接收题面、标准答案、评分规则、指定平台密钥或 MCP 工具，不分析、不筛选论据、不总结。不得在读取失败后切换到其他读取服务。
- 每卷分别缓存相同的读取请求，保留来源、最终网址、原始文件 SHA-256、返回文字和定位信息。文件上限 24 MiB，单次片段最多 7200 个字符。静态网页会整理空白并显示链接，PDF 版面与表格列可能丢失。需要脚本渲染、登录或仅有图像的资料可能不可读。不得把搜索摘要当作网页或 PDF 正文，不得凭无结果或检索失败断言研究不存在。
- 冻结目录和每卷回执绑定检索版本、检索端点摘要、工具映射、工具定义和参数结构摘要、预算与片段上限。留存本卷各轮请求、结果、有效响应编号和片段摘要，回放时按原版本核查。变更模式必须另建版本和目录。平台回执与 K 项同卷轨迹分开。
- `pubmed-pmc-v1`、六工具的 `approved-pharma-v1`、17 工具的 `pubmed-pmc+approved-pharma-v2` 仅供离线核验历史回执。旧目录不能用新条件续发。
