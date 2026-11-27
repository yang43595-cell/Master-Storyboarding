---
name: voiceover-to-video-script
description: 根据导演包或采用的复刻分段、原文对白和真实素材编写分段视频提示词，按授权保存画布草稿、生成或查询下载已有视频任务；新稿由本轮专属生产执行者自查修改，不重写导演镜头或制作图片资产。
---

# 视频提示词与生成

开始本职任务前读取[项目规则](../../PROJECT_RULES.md)与[共用三层规范](../_shared/skill-layers.md)。本 Skill 按开工路线承接导演稿或采用的编导分段、对白和真实素材，负责生成分段、正文转写与素材引用。导演拍法的变更回导演阶段，上传与生成沿本轮授权。

新一轮实质创作按[项目执行分工](../../docs/rules/execution.md#skill-执行分工)交全新专属生产执行者，同轮返修续用。用户明确要求独立审核时，按[直接审核分支](../stage-reviewer/modules/review-method.md#视频提示词的直接审核分支)交当前准确候选与来源。读取复用与回传按[定向读取与证据](../_shared/knowledge-access.md#读取与执行开销)及[等待与工具回传](../../docs/rules/execution.md#等待与工具回传)执行。适用的计量运行按[直接读取和画布检查点](../../docs/development/token-budget.md#直接读取和画布的同一计量检查点)执行 `usage-check`。

## 执行顺序与停止点

### 原创导演线渐进式写稿与一键上红帧（标准快速路径，严禁手拼整份大 JSON 或通读画布底层脚本）

原创线统一采用 `video.prompt`（`schema_version: "2.0"`，免除手抄 `director_coverage` 切片锚点）与 `scripts/video_prompt_package.py` 分批写入，每轮只写 2–3 个生成段，避免单轮超长流式输出断连：

1. **查看全局大纲、产品必读小抄与可用素材清单**（首条命令顶部自动返回 `must_read` 必读方法与产品规范，先实读再动笔；**严禁翻阅 `scripts/*.py` 源码或 `schemas/*.json`**）：
   `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py outline --project "<项目>"`
2. **初始化 v2.0 提示词包**（绑定当前导演包与红帧模型能力取证 JSON；若有旧版视频包可传 `--from-package <旧包路径>` 克隆并自动重绑最新导演包与补图；**超过 6 段的长片由主协调对话直接跑 `plan-acts --project "<项目>" --max-segments-per-act 6` 生成锁死首尾接缝的 `06_视频/分幕接口卡.json`，随即并发派 2 个干净子代理跑 `put-segment`，每回合最多写 1–2 个生成段 JSON**）：
   `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py init --project "<项目>" --revision R07 --output 06_视频/R07_视频提示词.json --capability-evidence 06_视频/红帧Seedance25原生模型能力取证.json`
3. **按段取源并逐段落盘**（写哪段调 `segment-source --shots S01-001,S01-002`，单段 JSON 只需填 `segment_id`、`title`、`source_shots`、`duration_seconds`、`materials`（传 `{"ref": "AST-CH-01", "role": "character"}` / `{"ref": "SUP-S10-MASK-R07"}` / `{"ref": "PROD:ACTION-01"}` 即可自动解析 `@图片k`/`@视频k`、路径、哈希、动作键、对白与连续性字段）和 `prompt`；注意导演包中 `required_visuals[].prompt_clause` 原句须单独占一行）：
   `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py put-segment --project "<项目>" --package 06_视频/R07_视频提示词.json --input /tmp/seg01.json`
4. **全包校验、登记候选并一键自查采用**：
   - `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py status --project "<项目>" --package 06_视频/R07_视频提示词.json`
   - `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py register --project "<项目>" --package 06_视频/R07_视频提示词.json --artifact-id VID-R07`
   - `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py self-check-template --project "<项目>" --artifact-id VID-R07 --authorization-id "<FLOW授权ID>" --output 00_项目管理/视频R07自查.json --observation "<真实全包复核结论>" --auto-accept`
5. **一键写入红帧画布草稿、等待缩略图加载查重叠并自动拍三张验收图**（自动上传源卡、人脸认证、宽图防重叠间距排布、标题持久化、连线、直传视频参考、序列化原生 `{{ref}}`、刷新回读，并在等齐缩略图 `naturalWidth > 0` 后校验零重叠、在回读目录 `screenshots/` 下自动产出 `panorama.png` / `assets_closeup.png` / `drafts_closeup.png`，**严禁再手写临时 Playwright 截图/测距脚本，且绝不点击生成**）：
   `.venv/bin/python scripts/redframe_draft.py write-creative --project "<项目>"`（可先加 `--preflight` 干跑预检；对已写入画布只读复验并补拍三张截图可加 `--verify-only`）

压缩或会话恢复后，先按 [主动恢复核对](../_shared/knowledge-access.md#压缩后的主动恢复核对)逐项核本轮状态、可选分支与 9:16、平台参数及采用路径；未核范围明确保留，不等用户追问。本 Skill 继续直接读取，不建 prepare 或阅读凭据。

先按[网站审核到画布的统一入口](../../PROJECT_RULES.md#网站审核到画布的统一入口)确定采用分支：统一入口逐段自查后继续并完成全片检查，不送网站、不停等逐段人审，保存并核对指定画布草稿后停止。只有未采用统一入口的兼容路径才逐段等用户确认，取得准确整稿确认后沿人审采用入口交接。正式采用或下游消费前核当前有效的采用依据，缺项保持候选。

再按实际任务选择步骤；同一请求可以在授权范围内组合操作，不为查询或下载先重走创作流程。

| 本轮任务 | 执行范围与读取 |
| --- | --- |
| 全片写稿 | 执行步骤 1–3。按[全片写稿](modules/video-method.md#全片写稿)读完整来源、分段与自查；候选可先交稿。 |
| 局部返修 | 执行步骤 1–3 的受影响范围。按[局部返修](modules/video-method.md#局部返修)读准确源段、变化项和直接依赖，先锁定范围再补相关方法。 |
| 保存／更新画布草稿 | 执行步骤 4。读[草稿参考与交付](references/seedance-delivery-package.md#草稿参考与交付)、[正式草稿写前检查](references/seedance-delivery-package.md#正式草稿写前检查)和[画布紧凑排版](references/seedance-delivery-package.md#画布紧凑排版)，再按平台选择[红帧成批写入和整节点回读](../_shared/redframe-operations.md#成批写入和整节点回读)或[小云雀网页草稿](references/seedance-delivery-package.md#小云雀网页草稿)。只有同时要求改稿时才走局部返修或全片写稿 |
| 生成新视频 | 按实际入口执行步骤 5，读取平台合同、[已授权生成的取证](references/seedance-delivery-package.md#已授权生成的取证)和执行说明；复用覆盖本次范围的有效用户授权 |
| 查询／下载已有任务 | 直接执行步骤 5，读执行说明的查询下载部分、真实任务 ID、原提交记录与结果；不重写提示词、不重新选择模型、不重做全片创作审查 |

本轮操作红帧时按[连接与登录](../_shared/redframe-operations.md#连接与登录)和[视频画布定位](../_shared/redframe-operations.md#视频画布)核当前目标。有跨场边界时按[红帧跨场写前检查](modules/video-method.md#红帧跨场写前检查)核对。

**按编导分段的复刻线。** 按[分段交接](../depth-guided-recreation/modules/recreation-method.md#分段交接)写稿。单段或局部批次首次取稿及来源变化时，使用[按段读取写词输入](../depth-guided-recreation/modules/recreation-method.md#按段读取写词输入)，仅传本轮实际负责的段号。复用上下文中已读的同版范围。正文用原生 @ 标明参考职责，写清身份、对白、声音和接缝。对深度视频写明[使用范围和字幕、原声等排除项](../depth-guided-recreation/modules/recreation-method.md#深度参考职责与排除项)，合并组依实际切点和[本轮产品分流](../depth-guided-recreation/modules/recreation-method.md#原片产品核对与制作分流)说明各镜的参考分工。段内切镜、走位与节奏按各自参考。缺实操参考只补对应工序，只有戏剧动作发生实质变化才派本段导演。写入项目 `06_视频/复刻视频提示词.json`（narrative_id、narrative_sha256、plan_sha256 与 segments，每项 id、prompt），沿用按段入口返回的编导及分段标识。运行普通 handoff 核对交稿状态，先修正缺失或与采用稿不符的编导标识。平台能力、草稿保存、生成授权及实际看片分别核实。

以下导演稿、逐镜视觉交接和正式导演来源要求适用于导演重拍线。

1. 写稿或返修时：核当前导演修订、已定平台以及同模型、参考方式和分辨率的时长能力，再读本轮原文和前序素材结论。已有适用证据直接用，缺项只核该项。缺料的镜头在同一候选记请求 ID、路径和影响范围；实际成图获准采用后才填素材产物 ID。可以继续完成独立范围。
2. 全片写稿按[分段与依据](modules/video-method.md#分段与依据)定完整连续事件，局部返修只重判实际变化的边界。同一连续事件确因承载需拆段时，按[切点回查](../../docs/rules/visual-production.md#补图范围与计数)回传准确切点和镜号，落实两侧参考后完成受影响镜段的正式提示词。红帧出现不足 4 秒的拟独立镜头时读[短镜合并](modules/video-method.md#红帧短镜优先并入下一段)。有持续场景状态时核[场景状态覆盖](modules/video-method.md#场景状态覆盖)。按本轮任务范围运行现有分段检查并记录结果。
3. 交付本轮准确 JSON 及完成范围，按上文采用分支推进。全部段落写完后另做全片覆盖、节奏和接续复核；正式采用按下文“自查记录与正式采用”执行，不直改确认或 manifest。

4. 仅本轮获准平台操作时，按表中本轮的草稿写前和平台小节核引用、版本、布局要求及内容审查，写入并整理画布。新建、复制或局部更新时，每段提示词提请验收前先完成[对应段的画布排版](references/redframe-canvas-layout.md#执行与验收)。保存后刷新，回读原生字段，并在正常审阅缩放下按[画布紧凑排版](references/seedance-delivery-package.md#画布紧凑排版)复核布局，查看全景和关键细节截图。有排版缺口先修正再交付。记录准确目标、节点、实际保存范围与缺口。默认完成草稿交付即停止。用户已明确授权本次生成时，沿[生成入口](references/seedance-delivery-package.md#已授权生成的取证)继续步骤 5。
5. 仅本轮获准生成、查询或下载时，按实际入口操作并保留真实任务 ID、提交参数、结果与输出路径；结果未知先查原任务。授权包含接缝验证时，按[关键接缝试剪](references/video-qc-checklist.md#关键接缝试剪)从风险最高的相邻段起步。交付媒体前检查实际落盘文件及 `ffprobe` 结果，未落盘或技术检查失败先处理，不能以平台成功替代文件通过。明确要求结果内容质检时再实际看/听，按[质检清单](references/video-qc-checklist.md)记录范围、问题时窗与结论；普通下载不自动扩成全片内容验收。
6. 收尾按本轮实际交付对象分别说明：提示词自查、平台保存/提交、媒体技术检查、已授权的听看质检和用户采用。未执行、阻塞、不适用分别说明；修订、重新提交或媒体换版后只复核受影响项与直接依赖，不能把文字修好说成旧任务输入或旧成片已修好。完成本 Skill 后停止，不自动进入下阶段。

## 输入与读取

### 三层入口

1. 第一层从项目规则、本页的任务入口和本轮输入确定职责、版本、范围与停点。沿实际任务直接读原件。查询和下载从原任务与提交记录开始，历史稿沿原入口追溯。视频的旧 prepare、任务索引、阅读凭据、逐块任务及编码格式已经退役。
2. 第二层写改稿按任务表读取视频方法的相应小节，再读[正文模板](templates/video-script-template.md)、[共用语言红线](../_shared/prompt-language.md)与[视频语言规范](references/prompt-language-hard-rules.md)的适用部分。专业方法按 [knowledge-profile.json](knowledge-profile.json) 的 `direct_read_when` 读取。先用 `.venv/bin/python -m scripts.core.knowledge_runtime`（无参数）核验仓库固定知识包，再实读基础方法与素材职责方法。选定 Seedance 2.5 时加读控制方法，已确认准确商品且本轮涉及其展示或真实使用时加读商品方法。草稿、生成、质检和排障沿各自入口读取本轮所需合同。
3. 第三层按具体问题选用本轮登记的案例原件和仓库内明确引用的参考资料。核对来源覆盖和适用范围，区分已核事实、推断及待验证处理。原片、商品实物和动作参考按本轮实际来源核验。同任务同版本已读资料复用，缺失或状态冲突记准确缺口。

### 核本轮写稿输入

写词前必须按[导演到视频的视觉交接](../../docs/rules/visual-production.md#导演到视频的视觉交接)核对全部拟写镜号的同版检查记录及结论依据，并运行现有按镜号检查。复用图与已采用补图按获准用途使用。未检查或仍缺关键参考时补核对应镜段，独立且就绪的镜段可继续。

存在 `分镜图选择记录.md` 时同时读取其中的共用状态和适用镜头。每段按其涉及镜头把已确认的场景关系图纳入素材与正文引用，保留位置关系与画外人物位置，说明本段明确变化；不把参考展示视角或画面左右当作固定机位。超出适用状态时按前序选择记录处理，不能把“已选择补图”当作“图片已确认”。草稿及样片提交前按[草稿身份与回读](references/seedance-delivery-package.md#草稿身份与回读)逐段核关系图的实际输入槽和原生引用。

核对范围、导演包及其叙事包的准确版本、最终对白和所用素材。写改提示词及保存画布时，从项目需求的 `kickoff.canvas` 读取平台、模型、画幅、分辨率和目标画布，可用 `python scripts/stage_context_cli.py kickoff --project <业务项目>` 只读核对。范围未变时沿用开工决定。正式产出使用已确认来源；仅在用户明确授权试写时使用候选来源并标出阻塞，不能据此提交生成。

候选返修遵守[未确认稿生命周期](../_shared/draft-lifecycle.md)；使用参考图时核[图片连续性的共用检查](../storyboard-director/references/image-continuity-hard-rules.md#共用检查)。指定图片承担开场状态时读[真实开场状态](../storyboard-director/references/reference-asset-contract.md#真实开场状态)，引用人物 1×4 时核[唯一面部来源](../asset-image-assistant/references/02-character-master-guide.md#唯一面部来源)，涉及灯光表达时读取[灯光提示词规范](../storyboard-planner/references/lighting-prompt-standard.md)的适用小节。涉及真实外观时实际查看本段选中的确认输出，不从文件名推断；已核验且用途未变的图片复用既有结论，只在新用途、版本变化或结论不足时补看。声音参考仅在用户明确提出或选用时读取，按[项目可选边界](../../docs/rules/visual-production.md#导演稿之后的生产顺序)处理；视觉补充只在使用时读取。

已在开工选择本地产品参考包时，通过同一 `kickoff --project` 输出读取 `product_reference_pack`，把本段所选包内文件作为实际输入。按[产品参考对接](../_shared/product-usage-contract.md#广告中的产品展示与使用)核参考职责和缺口。

## 创作、自查与交付

按原镜头顺序理解连续事件，再决定生成分段；普通切镜不是独立生成的理由。按[逐场创作与确认](../../docs/rules/execution.md#逐场创作与全片复核)完成当前创作段落，由本轮专属生产执行者自查并直接修改，不模拟生产/审核角色。普通写稿不要求问题 ID、逐块登记或另建机器报告；正式采用所需报告见下文，不据此省略。

默认在完整导演包确认、全片复核及前序素材检查完成后，按创作段落逐段完善同一 JSON 业务稿，采用[正文模板与交付结构](templates/video-script-template.md)。内置绑定方法提供知识与约束，本地模板负责组织方式，不改写其原文；没有真实素材时省略素材区。每个创作段落可含多个生成片段，推进按入口已选分支执行。沿用同一稿件及确认记录，标明范围与完成情况；用户明确要求整稿交付时可一次完成。局部返修只改相关段与直接影响，已确认稿另存新版本。对白沿用原文，视频生成正文的指定发音写法按[对白与时长](modules/video-method.md#对白与时长)处理，不编码、不另抄登记表。按项目 JSON 唯一业务源规则保存完整来源、范围、分段正文、参数、素材职责与真实未决事项；Markdown 仅按需导出，不维护同义稿、逐段副本、CSV 或退役 production_plan。

交付前检查当前范围及跨段依赖，全部完成后另做全片复核。按[视频方法](modules/video-method.md#自查与修改)核来源动作、对白、时间范围的完整唯一覆盖、说话者、时长、素材与接续；未生成时检查文字安排是否漏写／重播，只有实际听核后才报告播放结果。

### 自查记录与正式采用

普通写稿把实际范围、正文位置、检查结果、修复依据和未决事项简记在同一业务 JSON。统一入口正式采用时，另按既有[下游自查证据](../../docs/development/artifact-adoption.md#下游自查证据)整理一份绑定准确稿件／上游／检查 profile 字节的结构化自查报告，业务稿不重复抄整份报告；报告不放进被绑定正文中填自身 hash，自查也不等于人审或生成效果验证。

- 统一入口：完整稿及全片复核通过后登记准确候选和上述报告；按本轮读取[首次采用](../../docs/development/artifact-adoption.md#首次自主采用)或[自主修订](../../docs/development/artifact-adoption.md#自主修订)。
- 兼容人审：准确整稿经用户确认后按项目规则首次 `adopt-package`；已有正式版本仍走修订控制，不用它覆盖旧稿。

缺授权、仍有未决或验收失效时保持候选；不得冒用 `adopt-package` 的人审字段。采用不上传、不生成、不发布，也不选择渠道。

内容审查的触发与同稿结论复用统一见[提示词内容合规审查](modules/video-method.md#提示词内容合规审查)；写入前仍核当前版本、引用和目标，写后回读单独报告。涉及屏内或叠加文字时读[叠加文字与实物文字](modules/video-method.md#叠加文字与实物文字)。

关键摄影决定的按需转写与精简检查见[视频方法](modules/video-method.md#正文与素材)：保留影响拍法的信息，常规细节留给模型，不以逐镜参数齐全作为验收目标。

连续事件因时长拆段时，执行[具体切点参考](../storyboard-director/references/reference-asset-contract.md#连续事件因时长拆段时的实际衔接参考)：前段尾态/后段动作前态绑定可核验的共用图或同状态参考组，缺图/缺确认则阻止相关提交。返工导致切点参考换版，后一段旧绑定也须重查。记录留在现有选择记录和本修订 JSON，不新建逐段计划。

剧情涉及放大/缩小时，按[比例来源](../storyboard-director/references/reference-asset-contract.md#放大缩小剧情的比例来源与适用范围)核对唯一的剧情尺寸状态与适用图。每个有关生成段都须实际上传含正常尺度参照的适用确认图；人物板仅管身份/服饰，不能重置角色对世界的比例。缺图、越界复用或跨段比例冲突先处理真实缺口，不把多写“微缩”当作修复。已取消补图不机械重开，能复用则先核对新增用途范围。

## 按需执行

本轮明确选用声音参考时，按[声音用途与现代稿引用](../voice-reference-manager/modules/voice-method.md#确定性命令与用途核对)核实际用途与确认范围，在同一 `video.prompt` JSON 保留 `audio_policy: voice_reference` 或准确 `voice_reference_manifest_path`，并使登记依赖可追溯到所用 `voice.character.<角色ID>`；沿导演/叙事的准确对白映射引用，不用自然语言说明替代机器可核的选择。未选用时不新增这些字段或声音前置。

- 确定分段与模型参数时，红帧读[视频节点时长](references/redframe-canvas-usage.md#视频节点时长)，小云雀读[网页写入选择](references/seedance-platform-contract.md#小云雀网页写入选择2026-10-23-用户要求)，CLI 按[历史基线](references/seedance-platform-contract.md#一核验基线)核本轮帮助。参数以实际入口能力与用户本轮选择为依据。
- CLI 生成读[提交前](references/seedance-cli-notes.md#提交前)，已有任务读[查询、下载和结果](references/seedance-cli-notes.md#查询下载和结果)。网页操作沿实际平台及原提交入口。
- 生成异常读[排错](references/troubleshooting.md)。该页的第三层面部表演资料仅在对应问题出现时选读。

模型选择不等于上传、付费或提交授权；已有授权仅在原范围内有效，缺实质参数才询问。来源或授权冲突阻塞相关动作，不改对白、不猜素材、不改导演决定、不进入其他 Skill。

逐段列实际选中的参考文件、版本、职责与拟上传顺序。选用 `04_资产/当前资产清单.json` 中的人物、场景或道具母版时，使用已确认的具体输出。提交前用 `python -m scripts.core.asset_refs --project <项目> --require-final-image <AST-ID@OUTPUT-ID...>` 核这些图片，裸 `AST-ID` 只用于资产可用性检查。需核的图片无图、输出不存在或已取消时暂停受影响段；导演与视觉交接允许仅用文字表达的人物或物件，按来源在正文写清外观、在场状态与对白归属。产品包、按需补图及已选声音参考沿各自的来源合同核验。平台操作后按同一清单核实际上传和原生绑定。采用首尾帧模式时，核准确端点和制作端点时所用人物板，由端点继承身份、服装和空间尺度。
分镜补图按准确 ART-ID 用 `--require-reference` 核对，同时传 `--for-shots <本次镜号...>` 并按[观察证据准入](../storyboard-director/references/image-evidence-admission.md)核对登记中的本用途观察；可与 `--require-final-image` 同次检查。文件/确认通过不等于切点状态正确，仍须实际看图并核对获准用途。旧ID失效时返回相应返工步骤，不按同名文件自动换新版。

有广告产品出镜时，按[广告中的产品展示与使用](../_shared/product-usage-contract.md#广告中的产品展示与使用)核对展示、使用动作、参考覆盖与有效时长。涉及使用动作时按同一合同读取当前资产清单的 `product_usage` / `action_references`，只取本轮镜头实际对应的动作；缺关键参考或拍法时返回上游。开管承托、重复出料或参考阶段重叠有疑问时，选读[产品动作案例](references/product-action-case-notes.md)，对照本轮产品与实际取用片段。

## 视觉生产衔接细则

本阶段涉及资产、按需分镜或场景状态时，读取 [视觉生产与资产调整](../../docs/rules/visual-production.md)，仅执行本职及已授权分支。
