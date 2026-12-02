---
name: storyboard-planner
description: 承接已确认故事与对白，创作并自查完整的视听分镜稿，确定画面、表演、声画关系、节奏与镜头衔接，按本轮入口完成验收后交接；不重写故事或决定生成分段。
---

# 导演：从故事到视听分镜（一页实操卡 · 首轮拆镜用深度创作档，局部微调用轻量快速档）

> **零跳转极速阅读边界**：先读 `PROJECT_RULES.md`、本页及 `outline` 返回的适用方法和 `PRODUCT_BRIEF.md`。商品依据只读简报。`5.0` 完整字段模板已内嵌在下方，**严禁顺着底部备查链接预读 `shot-planning.md`、`schemas/*.json` 或 `scripts/*.py` 源码**。

## 承上启下的职责

1. **忠于故事、强化视听**：只消费 `project_state.json` 与清单指向的已确认 `narrative.package` revision；对白文本和说话者必须逐字沿用（不能增删改写或重编号）。承接编导 `STP` 的画面感、声画对位与注意力意图（不机械照抄编导文字），负责将其转化为 9:16 竖屏构图重构、轴线站位、定性焦段、精确秒数与动作切点（`前态 → 变化 → 尾态`）；编导注明的镜头动势意图可按竖屏与资产条件择优实现。
2. **产品关键动作锁死可见画面与防卡审红线**：涉及真实商品操作或上脸状态的关键镜，在 `required_visuals` 写清一句下游视频词必须原样保留的具象画面句（`[{"prompt_clause": "..."}]`）；光学倾向用定性词（广角/标准/中长焦）并写明画面目的，不写未标来源的精确毫米数。**涉及湿巾/纸巾擦除验效镜，必保句必须先锁死起幅待擦部位仍覆有明显可见胶膜/料体、擦过之处露出清爽裸肌，且跨镜/跨场手部接触锁死同一只手同一部位**；每场尾镜须写明与下一场起幅对齐的回正姿态（跨场推门锁门扇材质，后续实操碍事的非剧情随身手提包在进门镜及时放下或不做要求）。涉及美妆护肤广告植入时，严禁设计夸张“前黑后白”打光对比或靶向治疗/强功效/绝对化前后效果暗示（真实商品品名本身除外），统一呈现真实护理过程、料体质地与自然舒展的人物状态。
   - **产品使用段时长、景别与用后美好展示（全流程与局部使用均适用，不受普通对白镜 `≤5s` 限制）**：凡涉及真实商品操作（搅拌调配、刷涂/涂抹、湿巾擦除等），无论全流程植入还是剧情中途仅出现局部步骤，均须留足真实物理操作时长——调配搅拌专段留足 `12～18s`、面部涂抹段留足 `15～20s`、面部擦除与展示段留足 `15～20s`；全流程植入严禁塞进单段 20 秒走马灯，拆为 3 个专属高光段（合计 `48～58s`）。**景别与收尾优选**：产品涂抹优选 **`近景` 或 `特写`**（非 `中近景`，可配合镜头跟随刷具/手部微推锁住接触成膜边缘）；面部擦除优选 **`特写`**；**擦除完成后须保留一段用后美好展示**（展示使用完后的水润清透好皮肤光泽、指尖轻触脸颊、舒展自信浅笑或伴侣惊艳对视反应，全流程建议 `≥ 8s`，禁强功效词；若非独立半脸对比验效镜，收尾展示前须擦净其余余膜）。
3. **跨镜分句切镜、对标留长精准校准与克制表演铁律**：
   - **空间边界与必见状态**。走廊推门入室等物理换空间，在出镜的 `cut` 和地点资产中明确边界，供下游拆段。允许并入不足 4 秒的极短过场，交叉剪辑时显式标 `cut_hints: ["intercut"]`。门外长戏和门内多人戏须分开。桌前站立转为窗边落座等跨区走位记入 `scene_states` 并标明平视同侧轴线下的左中右。按**下一镜必见状态与接缝双边成立**自查。上镜尾幅保住动作结果，下镜起幅写明同一部位及持久状态。跨生成段承接手背留膜、脸上敷膜等状态时，交接已确认的 `state_reference` 图。
   - **内心独白** `NARRATION` 保留开场正脸钩子和原生同音色，要求正脸闭唇无口型。把走廊或独白与密集多角色同步对白拆段，或用不同构图错开。实测正脸仍动嘴时，允许下游用 `audioReference` 锁音色并后期回贴。
   - **跨镜分句切镜铁律（消灭“一句长词一个长镜头死扛 15 秒”）**：`audio.dialogue` 原生支持按 `text` 子句切分跨镜承接（同一 `dialogue_id` 在连续多镜分别填子句 `text`，无缝拼接还原原句，画外承接切 `"OFFSCREEN"` 或保持 `"NARRATION"`）。凡超过 22 字的纯戏剧对白或内心 OS，**必须拆分为 2～5 个不同景别的短镜头（普通对白镜控 `1.8～5.0 秒`，产品涂抹/擦除/搅拌实操镜按真实操作留长不受 `6.5s` 上限限制）**：交替穿插 `中景走位 ↔ 手部/道具微距特写 ↔ 围观吃瓜/听者反应近景 ↔ 说话人眼神近景`，内心 OS 强制切配具象生活/环境空镜蒙太奇，严禁单景别站桩或躺床干念超 6 秒（`>6.5s` 触发单调警告）。超 30s 长场在约 20–26s 的自然收束处预留反应近景、手部/物件微距或空镜，正反打换机位可标 `"cut_hints": ["event_complete", "axis_change"]`，供下游拆段。
   - **对标留长精准校准（防过快烫嘴也防过慢拖沓）**：有对标视频的场次总长较原片微放宽 **`+8%～+15%`**（戏剧对白有效语速控制在利落的 **`4.7～5.3 字/秒`**，靠高频切镜制造呼吸感而非拉长单镜干站），可在场次填 `"benchmark_seconds"` 触发核验（`>1.25x` 或无实操长戏 `<3.5 字/秒` 触发拖沓警告）。无对标单镜参考公式：`净发声汉字数 ÷ 4.7 + 0.35s × 对白轮次 + 反应留白`，严禁写出 `>6.2 字/秒` 烫嘴镜。
   - **克制表演与微动作支点**：禁用 `"青筋暴起/暴怒咆哮/疯狂咆哮/歇斯底里咆哮/嘶吼/龇牙咧嘴/O型嘴"` 等诱发模型五官扭曲的夸张词，统一用生活化克制张力与手部支点微动作（攥衣角、指节叩桌、摩挲杯壁、隔屏探头对视）。
   - **门框遮挡与文字镜头二分原则**：前景门框/隔断遮挡禁写修辞性“将画面一分为二”（防直出双画面分屏）；手机/文件文字镜头先判观众是否必须读懂原文（无需读懂改拍滑动/屏幕微光/过肩+看屏反应，必须读懂须挂确认屏幕图、后期贴屏或限 `≤2` 行大字并在成片尺寸倍速验字）。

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
- **`put-scene` 单场 JSON（对白只需填 `dialogue_id`、`presentation: "SYNC"|"OFFSCREEN"|"NARRATION"|"ON_SCREEN_TEXT"`、`delivery`，跨镜拆句时另填子句 `text`，否则自动回填原文与说话人；无必现约束的普通镜省略 `required_visuals` 键，勿传空数组 `[]`）**：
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
