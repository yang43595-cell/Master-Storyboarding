---
name: storyboard-director
description: 视频提示词前必须核对本轮全部拟写镜号的视觉依赖。先实看可用素材并登记依据，只补实际缺少的静态状态，继承已定剧情和导演拍法。
---

# 视频前视觉核对与按需补图（一页实操卡 · 建议轻量快速执行档）

> **零跳转极速阅读边界**：常规核对与补图采用**只读** `PROJECT_RULES.md`、本页及 `outline` 返回的 `PRODUCT_BRIEF.md`！**严禁顺着底部备查链接预读其他 `.md`、`schemas/*.json` 或 `scripts/*.py` 源码**。

## 一、看图减负与防卡死铁律

1. **已确认母版不重复全量重看**：上游资产关已实看确认通过且本轮用途未变的常规人物/场景/道具母版（`AST-*`），直接按 `outline` 清单核对覆盖并登记 `reuse_existing`，**无需把十几张基础母版原图再挨个重新 `read_file` 一遍或另派看图孙子代理**！
2. **新补图与关键状态图必实看（单代理 ≤6 张）**：凡本轮待采用的候选补图（`SUP-*` / `VS-*`）或存在空间/服饰穿帮疑点的图片，必须用 `read_file` 原尺寸实看（核对五官服饰、手物接触、无水印穿帮、产品上脸状态）；若待实看新图超过 6 张才分批派干净子代理。

## 本轮执行 SOP

1. **查看各场镜号、已确认资产及既有补图全貌**：
   `PYTHONPATH=scripts .venv/bin/python scripts/visual_stage_cli.py outline --project "<项目路径>"`
   （若存在真人敷造物者抛光面膜上脸缺口需补图，再按需读取 `on_demand_docs` 中的真人上脸半透明胶膜模板，并在对应请求设 `creator_mask_face_effect: true`。）
2. **批量保存全部镜号的视觉检查请求**（覆盖全片所有镜号，无缺口填 `reuse_existing`，确缺关键静态状态填 `request_supplement`）：
   `PYTHONPATH=scripts .venv/bin/python scripts/visual_stage_cli.py batch-save-checks --project "<项目路径>" --input /tmp/vs_batch.json`
   并写出简明汇总 `05_分镜/分镜图选择记录.md`（列清请求 ID、路径、适用镜号与复用/补图结论）。
3. **实看合格后，一键登记/换绑补图并自动完成变更单与 `accept-artifact` 采用**：
   - 确需上红帧首次生新补图时，直接运行 `python -m scripts.redframe_image_revision create --project "<项目>" --request <请求.json> --receipt <回执.json> --output <目标图> --apply`（返修传 `--previous`），严禁手写临时 Playwright 坐标脚本。
   `PYTHONPATH=scripts .venv/bin/python scripts/visual_stage_cli.py batch-register-supplements --project "<项目路径>" --input /tmp/sup_batch.json --authorization-id "<FLOW授权ID>" --auto-accept`
   （单张可用 `register-supplement --auto-accept`；新图及字节变化须传实看 `observation`。自动采用还须在 `checks` 的 `identity_wardrobe / hands_support / product_geometry / ownership / space_objects / product_phase / boundary_state` 七项填写实看的 `result / observation / locator`；仅登记观察可先保留候选。显式 `rebind_from` 同字节且上游核验仍有效时可继承观察。只衔接唯一目标为本补图的待交候选变更单；需新开单时先处理已有活动变更单。注意：`source_shot_ids` 须写全下游视频同段拟共用该补图的全部镜号！）
4. **确保红帧视频模型能力取证就绪**（`06_视频/` 已有则跳过）：
   `PYTHONPATH=scripts .venv/bin/python scripts/visual_stage_cli.py capture-redframe-capability --project "<项目路径>"`

## 三、职责边界与特殊分支备查（常规执行免读）

- **硬禁区**：按需补图而非每镜出图；不新建或修改 `AST-*`，不改剧情、对白或导演镜头契约；发现实看穿帮先重制合格新图再登记采用，切勿先把瑕疵图塞进正式采用。
- **特殊场景备查（仅命中时按锚点查阅）**：新边界分镜图的生图输入须遵守 [独立基础参考规则](references/reference-asset-contract.md#新边界分镜图独立取基础参考)（禁止把前一张生成的边界图递归作为下一张边界图的生图输入）；持续场景变化、拆段切点返工或用户限定接受局部偏差时，再定向查阅 `references/reference-asset-contract.md` 或 `references/image-evidence-admission.md`。
