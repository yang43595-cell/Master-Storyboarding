---
name: storyboard-planner
description: 承接已确认故事与对白，创作并自查完整的视听分镜稿，确定画面、表演、声画关系、节奏与镜头衔接，按本轮入口完成验收后交接；不重写故事或决定生成分段。
---

# 导演：从故事到视听分镜（一页实操卡 · 首轮拆镜用深度创作档，局部微调用轻量快速档）

> **零跳转极速阅读边界**：常规拆镜**只读** `PROJECT_RULES.md`、本页及 `outline` 返回的 `PRODUCT_BRIEF.md`（不读产品 PNG/MP4 原件）！`5.0` 完整字段模板已内嵌在下方，**严禁顺着底部备查链接预读 `shot-planning.md`、`schemas/*.json` 或 `scripts/*.py` 源码**。

## 承上启下的职责

1. **忠于故事、强化视听**：只消费 `project_state.json` 与清单指向的已确认 `narrative.package` revision；对白文本和说话者必须逐字沿用（不能增删改写或重编号）。用景别变化、视线轴线、手物动作起落（`前态 → 变化 → 尾态`）与动作切点传递情绪与转场咬合。
2. **产品关键动作锁死可见画面**：涉及真实商品操作或上脸状态的关键镜，在 `required_visuals` 写清一句下游视频词必须原样保留的具象画面句（`[{"prompt_clause": "..."}]`）；光学倾向用定性词（广角/标准/中长焦）并写明画面目的，不写未标来源的精确毫米数。

### 渐进式读取与逐场落盘（必须用，禁止一次读全片原文或输出整包）

```sh
P='<项目绝对路径>'; OUT='03_导演/<revision>_storyboard-package.json'
D(){ .venv/bin/python scripts/director_package.py --project "$P" --out "$OUT" "$@"; }
D outline                                         # 1. 获取紧凑段落大纲与 PRODUCT_BRIEF 路径
D init --revision <R0x> --header /tmp/rules.json  # 2. 建空骨架（旧包升级传 --from-package <旧包>，随后只用 show-scene 按场读旧镜！）
D show-scene --scene-id S01                       # 2a. 返修/升级旧包时按单场只读旧镜，严禁 read_file 读整份旧导演 JSON
D scene-source --paragraph STP-01                 # 3. 写哪场取哪场原文、对白与有效 AST（>5 场长片可用 plan-acts 多幕并发）
D put-scene --scene /tmp/s01.json                 # 4. 写入单场（≤3 镜；第 4 镜起用 D append-shots --scene-id S01 --shots /tmp/s01_more.json）
D register --artifact-id DIR-<revision>           # 5. 全片校验登记候选（多幕并发后先跑 D finalize-acts）
D self-check-template --artifact-id DIR-<revision> --authorization-id <FLOW授权ID> --output 00_项目管理/导演<revision>自查.json --observation "<真实全片复核结论>" --auto-accept
```

## 三、内嵌 `5.0` 最小完整 JSON 模板（无需另翻 schema 或模块文档）

- **`--header`（`director_rules` 必填 8 键，`technical_constraint_status` 填枚举 `"unknown_director_intent_only"`）**：
  `{"director_rules": {"aspect_and_exhibition": "竖屏9:16构图安全区说明", "narrative_viewpoint": "叙事视点", "camera_principle": "机位与运动原则", "focal_length_basis": "定性焦段原则", "editing_rhythm": "剪辑与转场节奏", "light_color_intent": "光色基调", "sound_principle": "同期声与音乐原则", "technical_constraint_status": "unknown_director_intent_only"}}`
- **`put-scene` 单场 JSON（对白只需填 `dialogue_id`、`presentation: "SYNC"|"OS"|"VO"`、`delivery`，自动回填原文与说话人；无必现约束的普通镜省略 `required_visuals` 键，勿传空数组 `[]`）**：
  ```json
  {
    "scene_id": "S01", "source_paragraph_ids": ["STP-01"],
    "dramatic_goal": "本场戏剧目标", "start_state": "开场状态", "change": "核心转折", "end_state": "收束状态",
    "space_rules": {"axis": "视轴", "screen_direction": "运动方向", "subject_positions": "人物站位", "key_objects": "关键道具位置", "directional_anchors": "空间锚点", "light_source": "主光方向", "sound_base": "环境底声"},
    "defaults": {"light_color_intent": "本场光色", "ambience": ["环境声"], "music": []},
    "audiovisual_flow": "本场视听情绪推进简述",
    "shots": [{
      "shot_id": "S01-001", "purpose": "镜头叙事与情绪作用", "source_asset_requirement_ids": ["AST-CH-01", "AST-ENV-01"],
      "camera": {"framing": "景别与构图", "movement": "运镜方式", "focus": "定性焦段与清晰范围目的"},
      "action": "起幅动作 → 过程变化 → 落幅状态",
      "cut": {"exit": "切出动作点", "handoff": "与下一镜的视觉/情绪承接"},
      "rhythm": "约3.5秒｜节奏说明",
      "audio": {"dialogue": [{"dialogue_id": "DLG-01", "presentation": "SYNC", "delivery": "语气神态"}], "sfx": ["动作音效"]},
      "required_visuals": [{"prompt_clause": "关键产品/状态镜须在下游原句保留的可见画面描述"}]
    }]
  }
  ```

## 交付合同

- **硬禁区**：不新增或修改资产需求，不制作或确认资产；不决定视频模型、生成分段、时长上限、提示词、生成参数或正式分镜图；不修改剧情、角色、事件顺序、对白、产品事实或叙事包 ID；不调用下一 Skill。
- **按需交付与备查**：交付 `<revision>_storyboard-package.json`（5.0，[JSON 交付与按需导出](../../docs/rules/artifacts.md#json-交付与按需导出)）。仅在复刻局部改戏、短序列双案比较或隔离试验时，才定向查阅 `../depth-guided-recreation/modules/recreation-method.md#局部导演回传`、`modules/shot-planning.md` 或 `../../docs/rules/experiments.md`。

### 逐段候选来源自查（不等于整稿采用）

全片未写完需局部核对来源时可查看 `D status` 输出的进度与下一步命令；正式采用一律走上文 `register` + `self-check-template --auto-accept` 全片严格校验。
