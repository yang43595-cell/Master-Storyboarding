---
name: asset-image-assistant
description: 在叙事包正式采用后直接按已登记 AST 需求核对和复用已有图片，只为缺口制作角色、场景、道具、产品与风格资产。首批与导演规划并行，视觉质量由用户终审。
---

# 图片资产（一页实操卡 · 建议轻量快速执行档）

> **零跳转极速阅读边界**：先读 `PROJECT_RULES.md`、本页及 `outline` 小抄返回的适用方法和 `PRODUCT_BRIEF.md`。**严禁预读任何 `references/*.md`、`modules/*.md`、`redframe-operations.md`、`schemas/*.json` 或 `scripts/*.py` 源码**（仅当本轮确需上红帧新画缺失资产时，才按需查阅生图小节）。

## 本轮执行 SOP

1. **查看待办 AST 需求表**：
   `PYTHONPATH=scripts .venv/bin/python scripts/asset_stage_cli.py outline --project "<项目路径>"`
2. **实看候选原图并一键挂图交审**：
   - 用 `read_file` 实看拟复用或新产出的候选图（单个子代理累计看图 ≤6 张，核五官服饰、无水印穿帮、真实商品包装一致；严禁盲信文件名）。
   - 准备紧凑候选数组 `/tmp/asset_candidates.json`，每项格式：
     `{"target": "AST-CH-01@CH-01_单图", "src": "<图路径>", "kind": "人物单图|大头照|服装三视图|场景母图|道具母图", "purpose": "...", "final_output_id": "<服装三视图对应的1x4输出ID>"}`（`REAL_PRODUCT` 商品图 `kind` 填 `"道具母图"`）。
   - 运行一键登记与交审单生成（默认不弹窗）：
     `PYTHONPATH=scripts .venv/bin/python scripts/asset_stage_cli.py stage-and-show --project "<项目路径>" --input /tmp/asset_candidates.json`
3. **用户确认后一键落账 + 本地自动拼出 1×4 人物板**：
   `PYTHONPATH=scripts .venv/bin/python scripts/asset_stage_cli.py confirm-round --project "<项目路径>" --shown <上步shown编号> --quote "<用户原话>" --compose-boards`
   （`--quote` 必填真实用户原话。用户已看过并明确确认该批拼版成品时，传 `--auto-confirm-boards --boards-quote "<确认该批拼版的用户原话>"`，可用 `--boards-review-ref` 绑定消息。）
   - 编导升版后，用户明确同意沿用原图时，用 `rebind-unchanged --project "<项目路径>" --quote "<用户同意沿用的原话>"`。程序核对各 AST 的旧版和当前需求，发生变化或缺旧版依据时停止沿用。

## 二、仅在“缺图需新生成”时按需执行的规则（纯复用项目跳过）

- **只为真实缺口生图**：先复用合用图；确需新生成时核对开工单 `image_generation` 授权，每批最多 8 张目标图。交用户审核时只发候选目录绝对路径、准确文件名与对应 AST，不内嵌大图载荷。
- **场景母图全景硬规格**：新制场景母图一律用 16:9（或指定超宽画幅）退到房间一角朝对角线拍全景，同框露出入口、通道与全部行动区，禁止拍成单张桌椅占满画面的中景局部；复刻场景母图还须实看可辨的生活痕迹与台面商品摆放。上脸膜态卡从该角色已确认大头照生成，登记来源输出及字节，独立建卡过本图人脸认证后交视频段接线；真人实拍参考仅供制卡时核对。
- **红帧生图与人脸认证**：仅当本轮实际调用红帧生图时，按需查阅 [红帧生图 SOP](../_shared/redframe-operations.md#生图) 办理源卡上传与带脸人物源卡认证；涉及造物者抛光面膜真人上脸效果生图时，再读 `outline` 中 `on_demand_docs` 给出的真人上脸生图模板。
  - 首次生新图直接运行 `python -m scripts.redframe_image_revision create --project "<项目>" --request <请求.json> --receipt <回执.json> --output <目标图> --apply`。返修由轻量终端子代理运行同一模块的入口 `--project <项目> --previous <原回执> --request <新请求> --receipt <新回执> --apply`，省略 `create`，严禁手写临时 Playwright 坐标脚本。多张图用 `python -m scripts.redframe_image_revision batch-create --project "<项目>" --requests 请求1.json 请求2.json --apply`，同一会话先提交全部目标再统一回收。每项目标指定 `output_path`，可用 `receipt` 指定独立回执。

## 三、硬禁区（常规执行免读外部文档）

- 只按已采用叙事包 `asset_requirements` 与已登记用户调整生产白名单内资产；不自行增删改名 AST、不改剧情对白或导演镜头、不写视频提示词。
- 不把未确认候选图冒充正式母版；异常淘汰或用户增删资产需求时按需查阅 `../../docs/rules/visual-production.md` 对应小节。
