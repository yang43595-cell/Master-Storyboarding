---
name: creative-director
description: 从需求、素材、口播或既有脚本形成可确认的短视频编导稿与结构化叙事包，负责故事、人物、对白、冲突、情绪和资产需求定义；不负责镜头设计、资产制作、声音选择或视频生成。
---

# 编导（一页实操卡）

> **零跳转极速阅读边界**：先读 `PROJECT_RULES.md`、本页和用户需求，按 `init` 小抄核本轮适用方法及 `PRODUCT_BRIEF.md`。**严禁顺着底部备查链接预读其他 `.md`、`schemas/*.json` 或 `scripts/*.py` 源码**。

## 一、核心创作要求

1. **创作范围判定**：
   - **原创**：依据需求、人物目标与锁定事实设计连续事件和自然口语对白；不编造原片证据，现实产品事实严格对照 `PRODUCT_BRIEF.md`。
   - **授权改编 / 原样复现**：明确剧情、对白、人物场景外观与广告的保留/可改范围；状态为 `locked` 或 `confirmed` 的对白与说话人逐字保留，不借创作暗改。对标改编须在段落/对白依据中保留原片对应时间跨度参考，且预估总时长**必须扣除“对标视频通常自带 1.15x–1.30x 后期加速”的影响**——保留剧情段的 1.0x 原生生成时长应**比对标原片对应区间长约 15%–25%**，新增广告产品植入段须在此外**额外叠加**自然实操与口播时长，严禁把“原片加速后总时长”当成含植入全片的总时长上限。
2. **叙事、画面感与产品融合**：每场在 `story_paragraphs.text`（支持单 `STP` 多自然段）中写清人物当下行动、对方回应、情绪转折与**画面感/声画节奏**——须包含可见动作与物件状态链、**声画对位**（明确标注内心 OS / 现场同期声压在什么画面上，是顺承还是反差）、关键空镜意象与冷暖/空间落差、**注意力/焦点转移效果**及原片已发生的关键镜头动势（涉及运镜表现形式时注明属原片观察或视听意图，9:16 具体拍法由导演定）。涉及真实产品使用时自然融入剧情动线，固定推广金句（`kickoff.product.promotion_copy`）须有一句独立台词去标点后与之全等；严守**美妆护肤防卡审红线**——禁写靶向治疗/强功效宣称（如“专门针对出油暗沉/粗糙黄气”“专治/改善/根治/剥脱换肤/抛光焕肤”等功效承诺，真实商品品名本身除外）及绝对化前后效果保证（如“油光黄气一扫而空/立竿见影/瞬间透白发光/彻底去除”），统一改写为日常护理动作、料体质地仪式感与人物主观舒适/清爽的精神状态。
3. **资产规格一次定清**：在 `asset_requirements` 列全本片确需出镜的 `CHARACTER`（明确单图或 `人物1x4` 及各套服装 `board_output_id`）、`ENVIRONMENT`、`PROP` 与 `REAL_PRODUCT`（真实商品由 CLI 自动绑定参考包路径）。
4. **多图原片“带题核图”减负铁律**（`01_原始资料` 原片截图 >6 张时必走）：严禁在编导写稿主上下文连读大批高清截图（防多模态 Base64 垫高上下文跑几十轮写稿）；须分三步：① 先只读纯文字（`project_request.json`、ASR 时间轴字幕、`PRODUCT_BRIEF.md`），列出《定向核图考卷》——对标项目必须**加密覆盖 0–15s 黄金开场区**与**无台词状态/时空转场段**（除核对争议硬字幕、服饰空间朝向与旧商品穿帮外，须输出「时间码 → 可见变化 → 同期声/OS → 戏剧作用」节拍表）；② 派轻量快速只读子代理（每个子代理累计看图 ≤6 张）带卷查图，返回纯文字逐题结论与节拍表并标出 1～2 张存疑关键图路径；③ 编导仅抽检该 1～2 张疑点原图拍板后，轻装逐场 `put-paragraph`落盘，交审前自查以**“不看原片只读编导稿能否还原开场与关键转场节拍”**及 `compliance_warnings` 清零为准。

## 本轮执行 SOP

1. **初始化项目**（已有项目跳过）：
   `.venv/bin/python scripts/init_desktop_project.py --path "<项目路径>"`
2. **登记开工决定、画布标题与流程/生图授权**：
   `.venv/bin/python scripts/stage_context_cli.py kickoff --project "<项目路径>" --answers-json /tmp/kickoff.json --authorization-id FLOW-R01 --authorize-skill storyboard-planner --authorize-skill storyboard-director --authorize-skill voiceover-to-video-script`
   （对标路线未定时将 `creation.workflow` 填为 `pending`。`product.mode` 可选 `none|retain|replace|insert`；选用商品时由 `product_id` 自动绑定参考包。**拆解视频后必须根据视频内容开头（开场核心台词钩子或情境，原创取剧本开场钩子）定下画布标题**，格式固定为 `完成状况（进行中/定稿）/内容概括/品类`，制作期填 `进行中/<内容概括>/<品类>`、结案定稿填 `定稿/<内容概括>/<品类>`，如案例 `定稿/都在看我/碳酸`，造物者温泉酸面膜品类固定填 `碳酸`；若开工时尚未拆完原片，拆完开头后立即运行 `.venv/bin/python scripts/stage_context_cli.py set-canvas --project "<项目路径>" --canvas-title "进行中/<内容概括>/碳酸"` 补齐。`kickoff.json` 必填结构：`{"decision_ref": "<依据>", "creation": {"workflow": "creative", "creative_scope": "...", "target_duration_seconds": 50, "target_duration_note": "45-55s"}, "product": {"mode": "insert", "product_id": "<商品ID>", "product_usage": "real_use", "promotion_copy": "<固定口播或省略>", "promotion_decision_ref": "<依据>"}, "canvas": {"platform": "redframe", "model": "Seedance 2.5", "aspect_ratio": "9:16", "resolution": "480p", "target_url": "...", "target_project_id": "...", "canvas_title": "进行中/都在看我/碳酸"}, "image_generation": {"provider": "redframe", "model": "Seedream 5.0 Pro", "fee_scope": "existing_quota", "reference_upload_authorized": true, "scope": "required_assets_and_supplements", "authorization_ref": "<依据>"}}`。）
3. **渐进式生成 v2.0 叙事包**（`02_编导/叙事包/<revision>_叙事包.json`，包含稳定 `STP-*`、`DLG-*`、`AST-*`）：
   - 建空包：`PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py init --project "<项目路径>" --revision R01 --objective "<本版目标>"`
   - 分批写故事与对白（正文内发言须独立占行 `角色名（DLG-01）：“台词”`；`dialogues` 每项含 `dialogue_id: "DLG-01"`, `speaker_id: "CHR-01"`, `text: "..."`, `status: "draft"`）：
     `PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py put-paragraph --project "<项目路径>" --package 02_编导/叙事包/R01_叙事包.json --input /tmp/stp01.json`
   - 批量写资产需求（人类角色传 `character_output_kind: "人物单图"|"人物1x4"` 与 `board_output_id` 自动补齐 `entity_id` 与 `wardrobe_states`）：
     `PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py put-assets --project "<项目路径>" --package 02_编导/叙事包/R01_叙事包.json --input /tmp/assets.json`
     输入示例 `[{"asset_id":"AST-PR-01","category":"PROP","name":"礼盒","image_decision":"需要制作"}]`
4. **绑定对白证据并按已定通道交审**：
   - 若为对标改编且已绑定 `dialogue_evidence_path`（如原片字幕/ASR对白审核记录），`submit-chat-review` 会自动保留原证据不覆盖；收到用户对保留对白/争议句的对话确认后，先跑 `PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py confirm-dialogues --project "<项目路径>" --package 02_编导/叙事包/R01_叙事包.json --reference "<用户确认依据>" --dialogue-id DLG-01 [--set-text "DLG-02=校正后台词"]`。可重复传 `--dialogue-id`；改词所带 ID 同时纳入确认。用户明确确认全部对白时使用 `--all-dialogues`。
   - 默认网站审稿。原创缺对白证据时先用 `visual_stage_cli.py init-dialogue-evidence`，对标沿已核的原片对白证据。运行 `review_text_cli.py prepare --project "<项目路径>" --narrative <叙事包> --output <阅读稿> --artifact-id <候选ID>`，再按[编导网站往返](../../docs/development/review-workbench-operations.md#网站往返)发布并读取决定。
   - 已获准对话审稿时一键交稿（内部传 `--chat-review`）：`PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py submit-chat-review --project "<项目路径>" --package 02_编导/叙事包/R01_叙事包.json`
   （交稿时用对应通道的 prepare 登记准确候选与阅读稿，交审前核清 `compliance_warnings`。收到准确版本的对话整稿通过后，协调方执行返回的 `confirm-script-in-chat`。）

## 三、职责边界与特殊分支备查（常规执行免读）

- **硬禁区**：不自行设计景别、机位、构图、运镜、切点、镜头表、生成提示词、模型选择或生成路径（即不锁死机位轴线、9:16 构图安全区、焦段参数、秒级切点与镜头编号等底层工程参数；正文写出空镜意象、声画对位、焦点转移效果及注明原片镜头动势/视听意图属于编导职责，交导演按 9:16 画幅实现）。用户已锁定的开场或拍法属于输入约束，原样连同来源保留在“事实与范围锁定”及既有 `locked_facts`，交导演沿用；记录要求不等于本阶段重新设计。不制作资产、不选择声音、不生成图片或视频、不调用其他 Skill 或伪造用户确认。
- **按需交付规范**：按 [JSON 交付与按需导出](../../docs/rules/artifacts.md#json-交付与按需导出) 维护唯一业务源 `<revision>_叙事包.json`（v2.0 省略 `human_readable_path`）。仅在命中网站工作台往返、复杂对白溯源争议或深度方法排障时，才按需查阅 `modules/story-method.md`、`references/dialogue-lineage-contract.md` 或 `references/asset-image-necessity.md`。
