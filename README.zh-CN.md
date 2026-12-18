[English](README.md) | 简体中文

# StatAudit — 证据优先的科研统计分析 Skill

StatAudit 是为 **Agentic Science Playground 题目 `agent-6aefb2fd`「多步骤数据分析 Agent」**制作的可被 Agent 调用的纯文本 Skill。它不只给出一串数字，而是把数据清洗、检验选择、效应量、置信区间、图表、代码与结果解释连成可复核的证据链。

> 正式固定案例由平台在评测时提供。本仓库只包含通用 Skill、方法文档、合成示例和工程验证证据，**不包含预制的官方答案**。下方记录的是平台对本次已提交包分配的实际总评结果；仓库不声称拥有隐藏案例的逐案输出或分项分数。

## 项目定位：解决什么真实问题

科研数据常含有缺失、非法数值文本、重复记录、离群观测、单位不明，以及独立组、配对组、多组或多变量结构。默认跑一个检验很容易误把缺失当 0、静默丢行、把三组塞进两样本 t 检验、忽略非正态/异方差、只报 p 值或用多重比较“凑显著”。StatAudit 把这些高风险步骤变成可见、确定、可复算、可解释的流程，帮助科研人员和 Agent 判断：差异有多大、方向如何、有多不确定、假设是否成立、结论能写到哪一步。

## 核心功能

| 模块 | 实际能力 |
|---|---|
| 多格式读取 | 自动嗅探分隔符/编码的 CSV/TSV/文本表、JSON/JSONL、清单内联表、SQLite 表/视图、清单或 SQL 文件中的单条只读 SELECT/WITH；无表头的纯数值 `.data` 会使用诚实生成的通用列名；保存来源与 SHA-256 |
| 质量审计 | 逐列缺失数、非法数值及行号；全字段精确重复组；Tukey 1.5/3×IQR 围栏与 MAD 改进 z 尾部候选；仅采用输入元数据中的单位；**先标记、不静默删除、不拿 0 补缺失** |
| 描述统计 | n、均值、样本标准差、SEM、均值 t 区间、线性 type-7 四分位数/中位数、极值、IQR、偏度、峰度、MAD、CV；分类频数 |
| 独立两组 | 根据分布与方差诊断自动选 Student 合并方差 t、Welch 异方差 t 或 Mann–Whitney；原始单位均值差区间、Cohen d/Hedges g 及区间、秩二列相关、Hodges–Lehmann 位移、优势概率 |
| 多组 | 经典单因素 ANOVA（η²、ω² 及组内 bootstrap 区间）、Welch ANOVA、Kruskal–Wallis；按主检验配套 Tukey HSD、Games–Howell 或带并列校正的 Dunn+Holm；保留其他方法的敏感性结果；自动筛查记录跨结局与跨相关对的多重校正家族 |
| 配对与关联 | 配对 t/Cohen dz 及区间、Wilcoxon 符号秩与匹配秩二列相关；Pearson/Spearman 相关与区间；卡方、小样本 2×2 Fisher 精确检验、优势比、Cramér V；不同/不明单位无法解释原始差时显式警告 |
| 探索性 OLS | 原始单位系数、SE/t/p/CI、总体 F、R²/调整 R²、残差 Shapiro–Wilk、Breusch–Pagan、VIF、条件数；拒绝把观察性回归写成因果，不靠逐步 p 值筛变量 |
| 可读可复核产物 | `result.json` 完整机器证据、带克制解释的 `report.md`、规范化 `cleaned*.csv`、原始值快照、逐行质量 CSV、适用时的 PNG/SVG 描述图、包版本、输入哈希、固定种子及确定性 bootstrap |
| 契约闭环 | 对无歧义的常见 `output_contract` 字段做保守自动映射并记录依据；Agent 复核语义、覆盖任务特有字段；`finalize` 原子回填、验证 `case_id`、`validate-output` 对缺失字段关闭式失败 |

### 多步骤编排链

`inspect → 导入/字段对齐 → 质量审计 → 分析计划 → 统计与图 → 报告 → 契约核对` 都是显式阶段。`inspect` 产出输入清单；`analyze` 把各阶段结果写入 `result.json`、`run.log`、清洗表、原始快照、逐行质量台账和 `figures/`；`validate-output` 核对最终输出契约。每个阶段都留下可复查的持久产物，后续阶段或失败恢复不必从头重跑。报告与图表由同一份计算证据生成，Agent 在交付前核对语义映射、异常与不确定性。

完整入口见 [SKILL.md](SKILL.md)，公式、假设与边界见[方法参考](references/methods.md)。

## 快速使用

需要 Python ≥3.10、NumPy、SciPy；matplotlib 仅用于画图。本机验证版本记录在 [requirements.txt](requirements.txt)，运行时不需要联网。`SKILL_DIR` 指包含 `SKILL.md` 的目录（平台安装到 `/skills/weekly-skill`）。

```bash
python3 "$SKILL_DIR/scripts/multistep.py" --version
python3 "$SKILL_DIR/scripts/multistep.py" run \
  --input /input --case /input/case.json --out /app/output --work /app/work \
  --seed 20250308 --bootstrap 1500 --timeout 780
```

带检查点的编排器按 `inspect → analyze（导入/审计/计划/诊断/推断/图/报告）→ 可选契约 finalize → validate-output` 执行，并把每阶段命令、耗时、返回码、实际产物哈希写入 `/app/output/pipeline_manifest.json` 与 `/app/work/pipeline_state.json`。中断后用相同参数运行 `multistep.py resume`：只跳过仍然有效且产物齐全的阶段；上游阶段重跑会自动使下游检查点失效。退出码 `0` 表示分析与契约均完成，`3` 表示分析完成但契约仍需复核，`1` 表示失败。需要定点调试时仍可分别调用底层命令。

若实际 `case.json` 带有显式 `analysis_plan`/`analysisPlan`（以及可选 `derive`、`group_order`、`cleaning.duplicate_policy`），`analyze` 会自动编译并执行该计划，`applied_plan.source` 记录来源。若清单未给出计划，不带 `--plan` 的 `analyze` 是**探索性证据筛查**；正式主问题应先读实际题面、字典、设计，再写只含真实列名/操作的 `plan.json`，加 `--plan` 运行。接口模板见 [templates/plan.example.json](templates/plan.example.json)，字段说明与示例见[计划模式](references/plan-schema.md)。

引擎会自动映射常见且无歧义的契约字段（如 `n_rows`、`variables`、`key_findings`、`assumptions`、`outputs`、`cleaned_data`、`report_path`、`p_value`、`effect_size`、`confidence_interval`），依据记在 `contract_validation.auto_mapping_basis`。分析完成后，由 Agent 核对语义，并把任务特有或仍有歧义的字段映射到真实计算值，再执行：

```bash
python3 "$SKILL_DIR/scripts/statlab.py" finalize \
  --input /input/case.json --canonical /app/output/result.json \
  --values /app/work/contract_values.json --out /app/output/result.json
python3 "$SKILL_DIR/scripts/statlab.py" validate-output \
  --input /input/case.json --result /app/output/result.json
```

无法识别的字段留在 `needs_agent_mapping`，通用引擎不会编造统计量；映射表、字段路径、部分成功/证据不足时的诚实规则见[契约与输出](references/contract-and-outputs.md)。

## 最小示例与目录

[examples/minimal_demo](examples/minimal_demo/README.md) 提供 18 条合成的模拟观测、四字段玩具契约、调用命令及实际生成的报告/结果。它明确标为 `example-synthetic-not-official-001`，**不是真实实验，也不是任何正式案例答案**；用于展示“分析 → 读证据 → 回填计算值 → 验证”的完整接口。

```text
submission/                         # Git 仓库根目录，也是 Skill 提交包根目录
├── SKILL.md                        # 可安装 Skill 入口（frontmatter name: weekly-skill）
├── SUBMISSION.md                   # 中文提交说明：好任务 / 好作品 / 好效果
├── GITHUB_URL.txt                  # 公开仓库链接
├── README.md / README.zh-CN.md     # 英文 / 中文项目文档
├── requirements.txt                # 本地验证依赖与可选包
├── scripts/
│   ├── multistep.py                # 带检查点的 inspect→analyze→finalize→validate 编排器
│   ├── statlab.py                  # CLI、读取、审计台账、图、报告、契约工具
│   ├── case_adapter.py             # case.json 计划/派生列编译与保守契约映射
│   └── statcore.py                 # 推断检验、效应量与区间计算
├── references/
│   ├── methods.md                  # 公式、诊断规则、边界与解释
│   ├── contract-and-outputs.md     # 证据结构、字段映射、回填与部分结果
│   ├── plan-schema.md              # 显式分析计划接口
│   └── troubleshooting.md          # 异常处理与恢复
├── templates/                      # 明确标注为接口占位的计划/回填模板
└── examples/minimal_demo/          # 合成输入与示意输出，不是官方结果
```

开发测试脚本、公开数据冒烟运行及临时产物位于仓库之外的同级项目工作区，不纳入提交包。

## 验证事实与边界

- **数值交叉核对**：90/90 项通过；与 SciPy、statsmodels 和闭式公式比较统计量、自由度、p 值、区间、效应量、Tukey、Welch ANOVA、OLS 系数/SE/t/p、VIF、Breusch–Pagan。
- **检查点编排实测**：合成端到端演示四阶段全部通过；再次 `resume` 四个有效检查点全部跳过；删除 `report.md` 后 `resume` 只重跑 `analyze`，随后自动使 `finalize`、`validate` 失效并重跑，最终恢复契约有效。
- **清单适配测试**：6/6 项通过；覆盖 `analysis_plan` 别名/嵌套问题单、保守 `derive`（分箱/比值/表达式）、列名大小写与空格解析、显式分组子集与顺序、JSON Schema 必填/可选区分、常见契约字段自动映射与状态枚举，以及未知字段保留待人工映射而不编造。
- **端到端合成测试**：18 行脏 CSV 的缺失/非法/精确重复/尾部候选审计、默认保留策略、确定性复跑；显式去重 16 行主视图与原始 18 行审计并存；5 个计划操作、SQLite 2 表 + 1 个只读查询 + 1 个故意失败查询的如实记录；纯数值 OLS、内联 JSON、契约回填、错误 case_id 拒绝、常量/过小样本不崩溃且不发明 p 值、无表输入不虚构结果均通过。
- **规模冒烟**：公开 Iris（150×5）、Wine（178×14，补公开列名）、Concrete（1030×9）工程测试无分析错误；Wine 单文件、默认 1500 次 bootstrap 的 13 个分组分析与 12 张图在本机约 17 秒完成；Concrete 的探索 OLS 成功给出 8 个预测项、R²≈0.6155。它们是工程观察，不是官方得分。
- **不提供的能力**：生存分析、混合/纵向模型、聚类稳健推断、多重插补、正式等价/非劣效及因果识别等。遇到这类真实需求应说明边界并用正确方法，不能用内置标准检验冒充；也不负责实验设计、样本量估算或论文写作。
- **不编造隐藏明细**：仓库记录平台返回的官方总评结果（见下节）；不包含隐藏案例逐案输出、分项分数或基础 Agent 对比数字。

## 竞赛亮点与合规

- **实际效果**：每个结论绑定原始单位估计、区间、匹配效应量、n/排除、统计量/df、p 值与解释；多重比较家族明确，自动筛查标为探索性。
- **可靠体验**：退化/常量/过小样本、非法数值、过量缺失、未知单位、查询失败和软件边界都会显式暴露；结果 JSON 不含 NaN/Infinity，计算可确定性复跑。
- **创新增益**：不是换名包装 t 检验，而是将分布/方差诊断、假设匹配、效应区间、敏感性对照、单位与设计边界、审计台账、契约回填串成可执行证据工作流；分层/配对 bootstrap 与自动多重校正有固定规则与种子。
- **生态贡献**：英文操作手册、公式参考、输出结构、计划模板、故障恢复、中文提交说明与合成示例可独立复用。
- **合规与卫生**：Skill 仅文本、无符号链接、无官方预制答案、无凭证；提交说明与示例均声明合成性质与结论边界。请勿提交 API token、口令、个人隐私或私有运行时数据。仓库无须登录即可阅读，并区分本地工程验证与平台评测。
