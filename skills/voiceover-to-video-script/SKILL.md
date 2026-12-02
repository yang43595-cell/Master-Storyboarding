---
name: voiceover-to-video-script
description: 根据导演包或采用的复刻分段、原文对白和真实素材编写分段视频提示词，按授权保存画布草稿、生成或查询下载已有视频任务；新稿由本轮专属生产执行者自查修改，不重写导演镜头或制作图片资产。
---

# 视频提示词与红帧交付（一页实操卡 · 首轮写词用创作档，局部返修与上画布用轻量快速档）

> **零跳转极速阅读边界**：原创导演线**只读** `PROJECT_RULES.md`、本页顶部标准快速路径及 `outline` 返回的 `PRODUCT_BRIEF.md`！**严禁顺着底部字典链接预读 `video-method.md`（46KB）、`delivery-snapshot-checks.md`、`video-script-template.md`、`schemas/*.json` 或 `scripts/*.py` 源码**。

## 输入与读取

### 三层入口

原创导演线只读第 1 层（`PROJECT_RULES.md` + 本页快速路径 + `PRODUCT_BRIEF.md`）即可直做；旧版长文档字典与排障指南仅在报错或兼容手工分支按需查阅。

## 原创线五步标准快速路径（`v2.0` 自动打包 + 一键上红帧）

1. **查看全局大纲、产品小抄与可用素材清单**：
   `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py outline --project "<项目>"`
   按 `recommended_segments` 或 `plan-acts` 取连续镜号。Seedance 2.5 每段 4–30 秒，同地点顺承短场可跨场合段。**同场连续文戏优先用足 `20–27s`，硬上限 `30s`，段内写清 5～7 次景别硬切；产品使用段（涂抹/擦除/搅拌等，无论全流程植入还是中途局部实操）必须留足物理操作时间：搅拌调配段 `14–20s`、面部涂抹段 `15–22s`、面部擦除与用后展示段 `15–20s`**；有对标时对齐对标 `+8%～+15%`、戏剧口播控制在 `4.7–5.3 字/秒`；美妆护肤 `real_use` 全流程严禁把 6 个产品步骤塞进单段，按三段式 `48–58s`（含用后好皮肤 `≥ 8s` 多角度近景/特写停留）切分高光段。**产品景别与收尾优选：涂抹优先用 `近景` 或 `特写`（非 `中近景`，可配镜头跟随刷子/手部微推防干刷空气），擦除优先用 `特写`，擦完后须保留一段用后美好展示（展示使用完后的水润清透好皮肤效果与舒展微笑/对视反应；经过时间跳跃已退场不再使用的前序碗刷容器按需断除参考以解放双手）**。合段时须计入段内每次切镜约 `0.5s` 过渡损耗，避免单段塞入过多高密台词挤压口播。在刷涂完成→等待成膜等时间省略或互斥视觉状态处切开。同场连续戏无需按 `14–18s` 切碎。
   **空间与接缝**。走廊推门入室等物理换空间一律拆段，允许并入不足 4 秒的极短过场或保留显式 `intercut`，门外长戏和门内多人戏须分开。强因果动作在同一空间和模型上限内优先同段。同场拆段优先用相差 ≥2 档的景别、空镜、反应镜或 `axis_change` 正反打，各段保留同一环境底声。按**下一镜必见状态与接缝双边成立**验收。上段收尾保住下镜必须看见的动作结果，下段起幅明确承接，手背留膜、脸上敷膜等持久物理状态须挂已确认的 `state_reference` 图。显式登记 `same_scene_split.state_id` 时，图须覆盖下段首镜并绑定同一状态。必须同机位一镜到底续动作时，可沿已确认的末帧承接。
2. **初始化 v2.0 提示词包**（绑定当前导演包与红帧能力取证 JSON；>6 段长片可先跑 `plan-acts` 并发写稿）：
   `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py init --project "<项目>" --revision R07 --output 06_视频/R07_视频提示词.json --capability-evidence 06_视频/红帧Seedance25原生模型能力取证.json`
3. **按段取源并逐段落盘**（每回合最多写 1–2 个生成段 JSON）：
   - 取本段源镜与对白：`PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py segment-source --project "<项目>" --shots S01-001,S01-002`。按 `visual_readiness` 查就绪镜号，在 `available_supplements` 核对职责、状态与 `covers_all_requested_shots`；核对 `asset_profiles` 的造型候选与 `same_scene_earlier_props`（多套造型显式传 `AST@输出` 并在 `[素材分工]` 原样带出造型 `name`、核对资产板图面状态与 `[声音]` 衣料器物材质；同空间前序道具再次入画须补挂母图并按具体道具承接“已揭盖”等尾态；禁写修辞性“将画面一分为二”；关键屏幕文字在成片尺寸与正常倍速下逐字验读）。同房间同走位状态的相邻段在 `materials` 共用已采用的构图/位置关系约束图（`SUP-*`，`roles: ["layout", "spatial_anchor"]`）。跨区移位或换座须按 `scene_states` 分段，各段绑定对应状态图。
   - **平视主导机位的纯白底空心黑线构图约束图**沿导演指定的 180° 同侧轴线锁定屏幕左中右（房间具备非对称地标且在 `[素材分工]` 绑定屏幕左右时，也兼容 45° 无五官素体场次位置关系图）。以对应角色发型轮廓、身高姿态、所靠或坐卧的具体家具、头脚和视线朝向区分人物。图内禁止彩色服装色块、五官及中英文标签。`[素材分工]` 说明对应图片只约束人物与家具方位，成片按导演景别呈现。9:16 中近景和特写正文只写框内可见角色，远处角色留在画外，回全景时核验原位。
   - **内心独白** `NARRATION` 保留开场正脸钩子和原生同音色，正脸闭唇无口型。走廊或独白段与多角色密集同步对白拆开，或错开构图。实测正脸仍动嘴时，用 `audioReference` 锁音色，后期回贴独白。
   - **正文结构与四条底线**（`put-segment` 自动校验并输出 `craft_warnings`）：① 采用**无时间戳版 Seedance 2.5 原生五段式模板**直出：`[格式与风格]` → `[素材分工]` → `[分镜正文]` → `[声音]` → `[约束]`（**不写秒级时间戳**，也不写 `[镜头1]` 等分镜编号标签；**按步骤 1 的段长和切镜节奏，正文每镜句首写明景别变化如 `中景：...` → `切手部微距特写：...` → `切后排同事近景：...`**，避免长难句、机械拆解微动作或把 6 个产品步骤硬塞单段；**禁用 `"青筋暴起/暴怒咆哮/疯狂咆哮/歇斯底里咆哮/嘶吼/龇牙咧嘴/O型嘴"` 等诱发五官扭曲的夸张词**，改用生活化克制微动作支点；**绑定粗线稿故事板时，`[素材分工]` 须写明各格是独立切镜还是同属单一机位连续不切的动作时刻，声明“仅取构图与动作顺序，不借用黑白粗线画风、分格黑框与底部文字”，且同镜多格在 `[分镜正文]` 合并为单镜连续动作句严禁拆切**）；② **单次前端 `@` 防脏铁律**：每个 `@图片k` / `@视频k` **只在 `[素材分工]` 出现唯一一次**定死核心职责（人物 1×4 拼板合并加半句“仅取五官与衣着，不借用纯白底与分格构图”），**`[分镜正文]` 纯用角色名/场景名/物件名写戏，严禁在动作句反复粘贴 `@图片k` 造成白底色温污染**；导演包 `required_visuals[].prompt_clause` 直接作为对应镜头的动作主句（以 `。` 或 `；` 独立成句，严禁先写概括句再重抄一遍必保句），单段精选核心参考素材（不乱塞常规白底小道具）；③ 出现定性焦段词（广角/标准焦段/中长焦）在同句写明画面效果/目的，**严禁写 `35mm` 等精确毫米数**；**产品与跨段实拍防穿帮**：造物者温泉酸真人上脸写“半透明乳白色胶体乳膜（湿润贴肤、保留柔和乳白刷痕）”，**禁写“泡沫薄膜/透明贴膜”**防果冻贴片感；湿巾擦除验效镜切镜首句必先锁死“起幅脸颊/手背仍覆有明显半透明乳白水润胶膜，湿巾贴合擦过之处露出透亮裸肌”且跨段锁死同一只手同一部位；每段最后 `0.8s` 写明与下段首帧对齐的回正落幅，收尾反应镜写明具体五官表情；④ `[声音]` 用 `<音效>` 明确标出动作拟音与环境声并声明无 BGM（**无对白默剧段须显式加写“严禁任何拨弦、钢琴等器乐旋律配乐”；内心独白禁写“轻声自语”，统一写“双唇轻抿不开口（闭唇无口型），画外内心独白音：‘……’”**），100% 覆盖本段原词对白及指定赠品口播。
   - 将下面的完整 JSON 保存到该执行者独占的段号文件，例如 `<本轮临时目录>/V01.json`。并行执行者分别使用自己的段号文件（如 `V07.json`），每回合写 1–2 段并立即落盘，单文件 ≤90 行。示例对应无参考素材、人物说“早上好呀。”的一镜六秒段；按本次 `segment-source` 输出，把 `shot_ids` 填入 `source_shots`，参考 `suggested_duration_seconds` 与 `recommended_min_duration_seconds`（已计入段内每次切镜约 `0.5s` 过渡损耗；有对标时比对标对应区间略长，严禁压缩时长塞入高密台词导致烫嘴）填入充裕的 `duration_seconds`，并替换素材、动作与应发声的原句。
     ```json
     {
       "segment_id": "SEG-01",
       "title": "晨起问候",
       "source_shots": ["S01-001"],
       "duration_seconds": 6,
       "materials": [],
       "prompt": "[格式与风格]\n9:16 竖屏，6秒，写实生活剧质感，晨光从窗边自然漫射进卧室，画面克制自然，无背景配乐，无字幕水印。\n\n[素材分工]\n本段无外部参考。\n\n[分镜正文]\n中近景固定机位：公主接过手镜。粉金手镜镜面清晰映出公主正脸。她望着镜面轻声说：“早上好呀。”\n\n[声音]\n<室内晨间轻微环境底声> <拿取手镜轻响>，无 BGM。\n\n[约束]\n保持人物五官、手镜外观与晨光方向一致；禁止多余人物入镜、禁止字幕水印与背景配乐。"
     }
     ```
   - 写入单段（`materials` 传 `[{"ref": "AST-CH-01", "role": "character"}, {"ref": "SUP-S03-MASK-R01"}, {"ref": "PROD:ACTION-01"}]` 自动解析路径、哈希和动作键）。连续动作确需拆段时，按实际依据填写 `same_scene_split`、`continuity`、`physical_continuity` 及素材的 `physical_scope`。
     `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py put-segment --project "<项目>" --package 06_视频/R07_视频提示词.json --input "<本轮临时目录>/V01.json"`
4. **校验范围、登记候选并一键自查采用**：
   - `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py register --project "<项目>" --package 06_视频/R07_视频提示词.json --artifact-id VID-R07`
   - 分批制作时，在登记命令加 `--selected-shots S01-001,S02-001`，准确列出本稿全部已写镜号。登记和采用均逐镜核该范围，其他镜头可以继续准备。
   - `PYTHONPATH=scripts .venv/bin/python scripts/video_prompt_package.py self-check-template --project "<项目>" --artifact-id VID-R07 --authorization-id "<FLOW授权ID>" --output 00_项目管理/视频R07自查.json --observation "<真实全包复核结论>" --auto-accept`
5. **一键写入红帧画布草稿、同步三段画布标题、等缩略图查重叠并自动拍三张验收图**（写前须已按 `完成状况（进行中/定稿）/内容概括/品类` 登记 `canvas.canvas_title`，如 `进行中/都在看我/碳酸`，结案定稿跑 `redframe_draft.py rename-canvas --project "<项目>" --completion-status 定稿` 切为 `定稿/都在看我/碳酸`；严禁手写临时 Playwright 脚本，未经明确授权绝不点击生成视频）：
   `.venv/bin/python scripts/redframe_draft.py write-creative --project "<项目>"`（离线干跑加 `--preflight`；对已写入画布只读复验并补拍截图加 `--verify-only`；对既有画布按七框分组模版单独无损整理加 `arrange-canvas`）

### 自查记录与正式采用

统一入口正式采用直接运行上文步骤 4 的 `self-check-template --auto-accept`；兼容分支、复刻线或底层排障按以下字典按锚点查阅（**常规快速路径严禁预读**）：

| 本轮任务 | 执行范围与读取 |
| --- | --- |
| 全片写稿 | 标准快速路径执行上文步骤 1–4；旧版 v1.0 手工稿排障才按[全片写稿](modules/video-method.md#全片写稿)与[自查与修改](modules/video-method.md#自查与修改)核完整来源。 |
| 局部返修 | 已采用稿先用 `stage_context_cli.py open-change` 针对 `video.prompt` 开案，再用 `video_prompt_package.py init --from-package <旧包>` 指定新修订及新输出，随后在新包对受影响段执行 `put-segment`，复核直接接缝。旧版局部门禁排障才按[局部返修](modules/video-method.md#局部返修)核源段与直接依赖。 |
| 保存／更新画布草稿 | 标准快速路径直接跑 `write-creative`；跨平台或底层回读排障才查[草稿参考与交付](references/seedance-delivery-package.md#草稿参考与交付)、[正式草稿写前检查](references/seedance-delivery-package.md#正式草稿写前检查)、[画布紧凑排版](references/seedance-delivery-package.md#画布紧凑排版)及[红帧成批写入和整节点回读](../_shared/redframe-operations.md#成批写入和整节点回读)。 |

1. 1:1 深度复刻线按 `../depth-guided-recreation/modules/recreation-method.md#分段交接` 读取局部写词输入并运行 `redframe_draft.py write-recreation`。
2. 连续事件因时长拆段需核切点共用状态图时，按需查阅 [连续事件因时长拆段时的实际衔接参考](../storyboard-director/references/reference-asset-contract.md#连续事件因时长拆段时的实际衔接参考)；选用声音参考时按需查阅 `../voice-reference-manager/modules/voice-method.md#确定性命令与用途核对`。
3. 职责硬边界：不改对白、不猜素材、不改导演决定、不制作图片资产。
4. 仅本轮获准平台操作时，按上文 `write-creative`（或复刻线 `write-recreation`）保存刷新、核验回读与三张布局截图后默认停止；仅当用户明确授权本次付费生成视频时，才按 `references/seedance-delivery-package.md#已授权生成的取证` 提交生成或下载质检。
