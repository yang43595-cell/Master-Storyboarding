---
name: storyboard-director
description: 视频提示词前必须核对本轮全部拟写镜号的视觉依赖。先实看可用素材并登记依据，只补实际缺少的静态状态，继承已定剧情和导演拍法。
---

# 视频前视觉核对与按需补图（一页实操卡 · 建议轻量快速执行档）

> **零跳转极速阅读边界**：先读 `PROJECT_RULES.md`、本页及 `outline` 返回的适用方法和 `PRODUCT_BRIEF.md`。**严禁顺着底部备查链接预读其他 `.md`、`schemas/*.json` 或 `scripts/*.py` 源码**。

## 一、看图减负与防卡死铁律

1. **已确认母版不重复全量重看**：上游资产关已实看确认通过且本轮用途未变的常规人物/场景/道具母版（`AST-*`），直接按 `outline` 清单核对覆盖并登记 `reuse_existing`，**无需把十几张基础母版原图再挨个重新 `read_file` 一遍或另派看图孙子代理**！
   同一房间的多人连续戏即使跨 S02→S03→S04，同一走位状态的相邻段共用场次位置关系约束图（`SUP-*`，`roles: ["layout", "spatial_anchor"]`）。9:16 中近景和特写只约束画框内可见角色。远处躺椅上的熟睡同事可留在画外，回全景时再核验其原位。
2. **新补图与关键状态图必实看（单个子代理累计 ≤6 张）**：凡本轮待采用的候选补图（`SUP-*` / `VS-*`）或存在空间/服饰穿帮疑点的图片，必须用 `read_file` 原尺寸实看（核对五官服饰、手物接触、无水印穿帮、产品上脸状态）；若待实看新图超过 6 张才分批派干净子代理。
3. **粗线稿构图故事板与切镜解耦规范（可选构图辅助）**：复杂空间透视或多动作连续段需绘制竖版 `2×2` 构图故事板（`1024×1536` 整板直出）时，统一采用**纯白底粗黑外轮廓留空线稿**（人物头面与面膜区纯白留空，**不画五官、衣纹、刷毛细节，零箭头星芒**；过肩偷拍须锁死“前景后脑—双手举手机—前方背影三点一线”朝前瞄准透视，防画成自拍）。**故事板格数 ≠ 镜头切镜数**：以 `03_导演` 镜数为唯一切镜准绳；同一连续镜拆多格展示动作态时**严禁跳景别或写跳景别词**，格底标注 `镜1A(起幅)` / `镜1B(同镜不切)`；湿巾擦除镜起幅格须圈出待擦残余胶膜区域。登记补图时设 `roles: ["layout"]`（下游自动豁免红帧人脸认证，无需手动绕绑场景 ID）。

## 本轮执行 SOP

1. **查看各场镜号、已确认资产及既有补图全貌**：
   `PYTHONPATH=scripts .venv/bin/python scripts/visual_stage_cli.py outline --project "<项目路径>"`
   查看 `planned_segments` 的段号、镜号和切点，按 `recommended_seam_supplements` 核同场多人拆段。用 `room_chain_shot_ids` 或 `required_source_shot_ids` 对照同一状态的镜号范围。桌前站立转为窗边落座等跨区移位或换座，须按 `scene_states` 分段，分别登记和绑定各状态的平视构图约束图。
   优先使用**平视主导机位的纯白底空心黑线构图约束图**（沿导演指定的 180° 同侧轴线锁定屏幕左中右；房间具备非对称地标且在下游 `[素材分工]` 明确绑定屏幕左右时，也兼容 45° 无五官素体场次位置关系图）。角色以对应发型轮廓、身高姿态、所倚靠或坐卧的具体家具、头脚和视线朝向区分。图内禁止彩色服装色块、五官及中英文标签。**凡本场存在已确认场景母版，必须传入该场景母版作家具结构基准，严禁脱离场景母版用纯文本凭空盲画家具（防止把沙发误画成躺椅或篡改背景墙地标），且实看 `space_objects` 须与场景母版逐件核对家具款式及落位一致**（仅无独立场景母版时才用纯文本）。此图免红帧人脸认证，仅用于方位约束，禁止作为成片分镜。
   核对 `supplement_generation_readiness`；就绪后用 `visual_stage_cli.py build-create-request --project "<项目>" --target "SUP-01@站位" --output-image "05_分镜/补图/SUP-01.png" --sources "AST-LOC-01" --source-roles "全屋门窗与家具方位" --prompt "<本图提示词>" --out "05_分镜/补图/请求/SUP-01.json"` 构建请求（仅本场无确认场景母版时才可省略来源参数），随后执行返回的 `next_command`。
   （若存在真人敷造物者抛光面膜上脸缺口需补图，再按需读取 `on_demand_docs` 中的真人上脸半透明胶膜模板，并在对应请求设 `creator_mask_face_effect: true`。）
2. **批量保存全部镜号的视觉检查请求**（覆盖全片所有镜号，`reuse_existing`（复用已确认图）、`no_supplement`（无需图）、`request_supplement`（确缺关键静态状态）、`return_upstream`（须改上游契约））：
   `PYTHONPATH=scripts .venv/bin/python scripts/visual_stage_cli.py batch-save-checks --project "<项目路径>" --input /tmp/vs_batch.json`
   并写出简明汇总 `05_分镜/分镜图选择记录.md`（列清请求 ID、路径、适用镜号与复用/补图结论）。
3. **实看合格后，一键登记/换绑补图并自动完成变更单与 `accept-artifact` 采用**：
   - 确需上红帧首次生新补图时，直接运行 `python -m scripts.redframe_image_revision create --project "<项目>" --request <请求.json> --receipt <回执.json> --output <目标图> --apply`。返修由轻量终端子代理运行同一模块的入口 `--project <项目> --previous <原回执> --request <新请求> --receipt <新回执> --apply`，省略 `create`，严禁手写临时 Playwright 坐标脚本。多张图用 `python -m scripts.redframe_image_revision batch-create --project "<项目>" --requests 请求1.json 请求2.json --apply`，同一会话先提交全部目标再统一回收。每项目标指定 `output_path`，可用 `receipt` 指定独立回执。
   `PYTHONPATH=scripts .venv/bin/python scripts/visual_stage_cli.py batch-register-supplements --project "<项目路径>" --input /tmp/sup_batch.json --authorization-id "<FLOW授权ID>" --auto-accept`
   （单张可用 `register-supplement --auto-accept`；新图及字节变化须传实看 `observation`。自动采用还须在 `checks` 的 `identity_wardrobe / hands_support / product_geometry / ownership / space_objects / product_phase / boundary_state` 七项填写实看的 `result / observation / locator`；仅登记观察可先保留候选。显式 `rebind_from` 同字节且上游核验仍有效时可继承观察。只衔接唯一目标为本补图的待交候选变更单；需新开单时先处理已有活动变更单。注意：`source_shot_ids` 须写全下游视频同段拟共用该补图的全部镜号！）
4. **确保红帧视频模型能力取证就绪**（`06_视频/` 已有则跳过）：
   `PYTHONPATH=scripts .venv/bin/python scripts/visual_stage_cli.py capture-redframe-capability --project "<项目路径>"`

## 三、职责边界与特殊分支备查（常规执行免读）

- **硬禁区**：按需补图而非每镜出图；不新建或修改 `AST-*`，不改剧情、对白或导演镜头契约；发现实看穿帮先重制合格新图再登记采用，切勿先把瑕疵图塞进正式采用。
- **特殊场景备查（仅命中时按锚点查阅）**：新边界分镜图的生图输入须遵守 [独立基础参考规则](references/reference-asset-contract.md#新边界分镜图独立取基础参考)（禁止把前一张生成的边界图递归作为下一张边界图的生图输入）；持续场景变化、拆段切点返工或用户限定接受局部偏差时，再定向查阅 `references/reference-asset-contract.md` 或 `references/image-evidence-admission.md`。
