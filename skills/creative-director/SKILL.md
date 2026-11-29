---
name: creative-director
description: 从需求、素材、口播或既有脚本形成可确认的短视频编导稿与结构化叙事包，负责故事、人物、对白、冲突、情绪和资产需求定义；不负责镜头设计、资产制作、声音选择或视频生成。
---

# 编导（一页实操卡）

> **零跳转极速阅读边界**：常规制作**只读** `PROJECT_RULES.md`、本页及涉及商品的 `PRODUCT_BRIEF.md`（与本次用户需求单），读完立即动笔！**严禁顺着底部备查链接预读其他 `.md`、`schemas/*.json` 或 `scripts/*.py` 源码**。

## 一、核心创作要求

1. **创作范围判定**：
   - **原创**：依据需求、人物目标与锁定事实设计连续事件和自然口语对白；不编造原片证据，现实产品事实严格对照 `PRODUCT_BRIEF.md`。
   - **授权改编 / 原样复现**：明确剧情、对白、人物场景外观与广告的保留/可改范围；状态为 `locked` 或 `confirmed` 的对白与说话人逐字保留，不借创作暗改。
2. **叙事与产品融合**：每场写清人物当下行动、对方回应与情绪转折；涉及真实产品使用时自然融入剧情动线，固定推广金句（`kickoff.product.promotion_copy`）须有一句独立台词去标点后与之全等。
3. **资产规格一次定清**：在 `asset_requirements` 列全本片确需出镜的 `CHARACTER`（明确单图或 `人物1x4` 及各套服装 `board_output_id`）、`ENVIRONMENT`、`PROP` 与 `REAL_PRODUCT`（真实商品由 CLI 自动绑定参考包路径）。
4. **多图原片“带题核图”减负铁律**（`01_原始资料` 原片截图 >6 张时必走）：严禁在编导写稿主上下文连读大批高清截图（防多模态 Base64 垫高上下文跑几十轮写稿）；须分三步：① 先只读纯文字（`project_request.json`、ASR 时间轴字幕、`PRODUCT_BRIEF.md`），列出《定向核图考卷》（如关键动作与开口先后、争议时间点原片硬字幕原字、人物服饰与空间朝向、台面有无旧商品穿帮）；② 派轻量快速只读子代理（每批 ≤6 张）带卷查图，返回纯文字逐题结论并标出 1～2 张存疑关键图路径；③ 编导仅抽检该 1～2 张疑点原图拍板后，轻装逐场 `put-paragraph`（`put-scene`）落盘。

## 本轮执行 SOP

1. **初始化项目**（已有项目跳过）：
   `.venv/bin/python scripts/init_desktop_project.py --path "<项目路径>"`
2. **登记开工决定与流程/生图授权**：
   `.venv/bin/python scripts/stage_context_cli.py kickoff --project "<项目路径>" --answers-json /tmp/kickoff.json --authorization-id FLOW-R01 --authorize-skill storyboard-planner --authorize-skill storyboard-director --authorize-skill voiceover-to-video-script`
   （`product.mode` 可选 `none|retain|replace|insert`；选用商品时由 `product_id` 自动绑定参考包。`kickoff.json` 必填结构：`{"decision_ref": "<依据>", "creation": {"workflow": "creative", "creative_scope": "...", "target_duration_seconds": 50, "target_duration_note": "45-55s"}, "product": {"mode": "insert", "product_id": "<商品ID>", "product_usage": "real_use", "promotion_copy": "<固定口播或省略>", "promotion_decision_ref": "<依据>"}, "canvas": {"platform": "redframe", "model": "Seedance 2.5", "aspect_ratio": "9:16", "resolution": "480p", "target_url": "...", "target_project_id": "..."}, "image_generation": {"provider": "redframe", "model": "Seedream 5.0 Pro", "fee_scope": "existing_quota", "reference_upload_authorized": true, "scope": "required_assets_and_supplements", "authorization_ref": "<依据>"}}`。）
3. **渐进式生成 v2.0 叙事包**（`02_编导/叙事包/<revision>_叙事包.json`，包含稳定 `STP-*`、`DLG-*`、`AST-*`）：
   - 建空包：`PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py init --project "<项目路径>" --revision R01 --objective "<本版目标>"`
   - 分批写故事与对白（正文内发言须独立占行 `角色名（DLG-01）：“台词”`；`dialogues` 每项含 `dialogue_id: "DLG-01"`, `speaker_id: "CHR-01"`, `text: "..."`, `status: "draft"`）：
     `PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py put-paragraph --project "<项目路径>" --package 02_编导/叙事包/R01_叙事包.json --input /tmp/stp01.json`
   - 批量写资产需求（人类角色传 `character_output_kind: "人物单图"|"人物1x4"` 与 `board_output_id` 自动补齐 `entity_id` 与 `wardrobe_states`）：
     `PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py put-assets --project "<项目路径>" --package 02_编导/叙事包/R01_叙事包.json --input /tmp/assets.json`
4. **一键绑定对白证据、校验并提交对话交审**：
   - 若为对标改编且已绑定 `dialogue_evidence_path`（如原片字幕/ASR对白审核记录），`submit-chat-review` 会自动保留原证据不覆盖；收到用户对保留对白/争议句的对话确认后，先跑 `PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py confirm-dialogues --project "<项目路径>" --package 02_编导/叙事包/R01_叙事包.json --reference "<用户确认依据>" --dialogue-id DLG-01 [--set-text "DLG-02=校正后台词"]`。可重复传 `--dialogue-id`；改词所带 ID 同时纳入确认。用户明确确认全部对白时使用 `--all-dialogues`。
   - 提交对话交审：`PYTHONPATH=scripts .venv/bin/python scripts/narrative_package.py submit-chat-review --project "<项目路径>" --package 02_编导/叙事包/R01_叙事包.json`
   （交稿时用对应通道的 prepare 登记准确候选与阅读稿；用户确认“全部通过”后，运行该命令输出的 `confirm-script-in-chat` 命令正式采用。）

## 三、职责边界与特殊分支备查（常规执行免读）

- **硬禁区**：不自行设计景别、机位、构图、运镜、切点、镜头表、生成提示词、模型选择或生成路径。用户已锁定的开场或拍法属于输入约束，原样连同来源保留在“事实与范围锁定”及既有 `locked_facts`，交导演沿用；记录要求不等于本阶段重新设计。不制作资产、不选择声音、不生成图片或视频、不调用其他 Skill 或伪造用户确认。
- **按需交付规范**：按 [JSON 交付与按需导出](../../docs/rules/artifacts.md#json-交付与按需导出) 维护唯一业务源 `<revision>_叙事包.json`（v2.0 省略 `human_readable_path`）。仅在命中网站工作台往返、复杂对白溯源争议或深度方法排障时，才按需查阅 `modules/story-method.md`、`references/dialogue-lineage-contract.md` 或 `references/asset-image-necessity.md`。
