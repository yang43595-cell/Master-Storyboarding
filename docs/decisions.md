# 技术决策记录

> 我和未来的 Claude 之间，靠这份文档对齐"**我们当初为什么这么定**"。每一次重启我都是全新会话，短期记忆清零；只有落在这份文档里的理由才跨会话活着。
>
> 这份是**决策记录，不是更新日志**：git 已经把"改了啥"记得很清楚了，这里只补 git 补不上的部分——"为什么这么定 + 否掉了什么"。读了它，未来的我才不会把当年删掉的东西又加回来、把否掉的方案重新发明一遍。
>
> **本文件是历史与理由参考，不是开工必读，也不覆盖现行规则。** 读取顺序以 `AGENTS.md`、`PROJECT_RULES.md` 为准；想知道"某个东西为什么被删、某个方案为什么被否"时再查对应条目。条目与现行规则冲突时以现行规则为准，并在该条目末尾按「记法约定」加现行状态注、指向现行出处，**原文不改写**。

## 问题与修正留档

项目遇到可复现、可能反复发生或影响出片的问题时，执行者在本轮收尾前主动留档。已授权的修复、优化和规则调整随改动一起记录，无需单独请用户确认。留档只描述本轮处理和证据，专业方法晋升或扩大改动范围仍按原授权。仅影响单个业务项目的故障或返修记在该项目现有任务或回执文件里，交接时给出准确路径。涉及仓库共同流程、校验、跨阶段交接、历史兼容或取舍的决定记在本文件。普通错字、排版和能从差异直接看明白的小修沿用现有任务记录或 Git 提交说明。

动到已有行为前，以待改文件名、入口、函数名、字段或具体报错在本文件定向检索。业务项目续作时同时查该项目现有任务记录或回执。只读相关条目，核对现行规则、代码和测试。查不到时，沿目标文件的 Git 历史核对已有依据。若新方案与旧决定冲突，先查原问题是否还存在，再说明要保留、替换或废止什么。新的决定链接旧条目，旧条目追加状态注并指向新的现行出处。

### 记法约定

- **背景与原因**：具体症状、触发条件和已证实的根因。未查明时注明待核。
- **决定与边界**：采用的做法、原因、影响范围，以及必须保留的检查或兼容行为。若否掉了容易被重新提出的方案，简记后果。
- **验证与依据**：写实际复现或回归结果，以及当前规则、代码、测试、任务或提交的准确定位。未实施或未验证的部分如实标注，后续有结果再补。

同一问题沿已有条目补充，正文写上可用于后续检索的文件名及准确入口、函数或字段。现行规则仍写在原规则文档，这里只留背景、取舍和证据。交接只带相关条目的链接和本轮差异。发布或提交对应改动时，记录随改动进入同一分支或工作树，供新会话查阅。

依据引用的文件若日后佚失，就地把链接降为纯文字并标注「原记录已佚」与核对日期，保留原文件名，不猜测、不改指其他文件。

决定被后续规则或实践取代时，不改写原条目，只在条目末尾追加一条「现行状态注（日期）」，写明哪部分已被取代、现行出处在哪；未被注明的部分继续有效。

---

## 已沉淀的决策

### 红帧画布原生 `canvasGroup` 七框分组模版与全图预解码验收（2026-12-02）

- **背景与原因**。《都在看我》中式换装变体画布（`画布2.json`）在用户手工整理出标准七框分组模版后，后续自动运行 `write-creative` 时暴露四处排版缺陷：① 旧 `_layout_five_zones` 不支持红帧原生 `canvasGroup` 分组容器（`parentNode` + 组内相对坐标），直接写世界坐标导致原分组解绑散落；② 上游节点识别仅匹配英文大写 `HEAD`/`OUTFIT`，中文命名的对标原图（`01_男一_脸部对标`、`图一~三`）、通用灰模（`大头照_通用灰模`）与人物部件生成卡（`AST-02_女一_大头照`、`服装三视图`）全部被误归入 `history_ids`，与旧轮次 `R05` 视频节点混堆在左下角 4 列长网格，数十条参考虚线斜穿整张画布；③ 视频生成节点被放到最右侧第 5 区且 `≤6` 段被拆成多行，人物与场景连线被迫横向穿过中间所有资产；④ 截图验收仅等待当前 `video.prompt` 直引图片加载，未加载上游过程图与历史图，且复刻线 `redframe_recreation.py` 仍残留 `300×290` 硬编码窄网格。
- **决定与边界**。① 在共享 UI 层 [redframe_draft_ui.py](../scripts/core/redframe_draft_ui.py) 实现 `GroupLayoutPlan`、`plan_template_canvas_layout`、`apply_group_layout_to_graph` 与 `probe_canvas_media_sizes`：严格对齐红帧前端 `canvasGroup` 协议（组内边距 `24/40/24/24`、组节点在 `nodes` 数组前置、子节点绑定 `parentNode` 与相对坐标及 `expandParent: false`），将画布固定排为「左中六框顶边对齐横排（`① 对标与参考原图` → `② 通用灰模` → `③ 人物部件生成`［按角色左头照+右三视图配对］→ `④ 人物资产` → `⑤ 场景环境` → `⑥ 产品道具与分镜补充`［按普通道具行/产品膜态行/动作视频行/分镜线稿行分层］）+ 右上 `⑦ 视频生成`（`≤6` 段单排横排，右边线与框 ⑥ 对齐悬于上方）+ 右下可选 `⑧ 历史候选与试验留档`」。② 统一接入原创线 [redframe_creative.py](../scripts/core/redframe_creative.py)、复刻线 [redframe_recreation.py](../scripts/core/redframe_recreation.py)、单图生图收尾 [redframe_image_revision.py](../scripts/redframe_image_revision.py) 及独立无损整理命令 `redframe_draft.py arrange-canvas`，并在 [project_variant.py](../scripts/core/project_variant.py) `prune_canvas_for_variant` 自动清理裁剪视频后变空的视频分组框。③ `verify_and_capture_layout` 区分卡片与 `canvasGroup` 双层零重叠校验，并分批等待全画布全部带输出图片卡解码完成再拍 `panorama.png`。规范正文同步更新至 [redframe-canvas-layout.md](../skills/voiceover-to-video-script/references/redframe-canvas-layout.md)。
- **验证与依据**。新增七框分组模版、组内相对坐标、变体空组裁剪与双层重叠检测单测，通过 [架构边界](../scripts/tests/test_architecture_boundaries.py)、文档引用完整性与红帧相关回归测试，并在《都在看我》中式换装变体画布（`画布2.json`）实测 `arrange-canvas` 验收全景与局部截图。

### 2026-12-02　局部返修沿用原生草稿身份，同一笔事务采用新稿

- 红帧过去按提示词修订隔离节点映射，升版会重复建卡和下载。现在按画布 URL、项目 ID、画布文件和段号查原节点，核对图片入边顺序、视频槽字节和原生引用。改词、改名、改时长可沿用原节点。换槽重建，仅清理同画布历史回执所属且现场仍为空的废草稿及其边。已生成节点保留数据和位置。定向回写保留未选段原有版本标签；正文、段标题、时长或槽位确有变化时，须把该段列入。写前可复用同次会话的源卡摘要，正式回读独立读取全片。
- 导演和视频的 `patch-revision` 将多次命令间的候选状态收在项目锁内。正式采用复用有效授权、变更单、全包校验和指纹自查，最后将稿件、自查和账本作为一笔可恢复事务提交。上游改变仍需满足本版视觉、对白和素材门禁。视频自查逐段注明本次观察或与采用基底逐字段相同的继承依据。
- 业务返修和框架开发通过真实写入口隔离。开变更单、采用、局部返修和正式写原创画布时检查仓库的 `scripts/`、`skills/`、`schemas/`。测试、临时项目、仓库内项目和显式联调豁免。
- 验证覆盖六段升版、生成结果保护、定向与全片回读、媒体请求计数，以及独立 CLI 进程的 R01 → R02 采用、错误回滚、进程中断恢复和脏仓拦截。[离线验收用例](../scripts/tests/test_incremental_rework_fastpath.py)


### 全运行阶段四维审查修复与网站资产轻量落账闭环（2026-12-02）

- **背景与原因**。三批审查发现网站资产决定落账、分段与对白证据、红帧刷新回读及事务恢复之间存在断点。旧稿或旧回执可能掩盖当前画布、节点和实际依赖的差异。
- **决定与边界**。网站资产沿现有逐图确认落账，制作阶段走一页卡和现行 CLI。红帧以项目、子画布文件、节点及采用版本绑定，写前预期与刷新后读数独立核对。未知创建先对账原节点。定稿派生保留源结案与继承依据，受影响范围进入重做或复核。备种断流按已登记的画布图摘要确认原写入。未决事务由 `doctor` 给出 `recover-tx`。
- **验证与依据**。离线测试覆盖[工作区读写与子画布映射](../scripts/tests/test_redframe_workspace.py)、[生成对账](../scripts/tests/test_reconcile_video_delivery.py)、[定稿派生](../scripts/tests/test_project_variant.py)、[阶段 CLI](../scripts/tests/test_stage_context_cli.py)及[架构门禁](../scripts/tests/test_architecture_boundaries.py)。

### 创作证据、分段接缝与复刻分流（2026-12-02，Batch 2）

- **背景与原因**。分镜和视频的保存入口曾漏存作者证据，部分镜头缺图会挡住已就绪范围；对白的自动归类和按编号排序曾丢失原片归属与插场顺序；复刻段改戏后，相邻已写词段仍可能沿用旧接缝。
- **决定与边界**。视频逐段保存与正式采用共用导演的硬切依据，显式选镜只核本次覆盖的镜号。补图绑定视觉请求、实看和准确图片字节。人工接受偏差按真实决定及准确用途落账，保留原失败或未知观察。红帧首次生图与返修共用请求哈希归属索引。对标对白先绑定来源，正文按已采用的角色及对白表核发声。复刻以原片商品窗限制深度引用，目标商品按开工配置分流。子片及相邻首尾状态参与正式交付核验。换编导版时，仅同步剧情动作、对白和段落依据无变化的段。
- **验证与依据**。[分段硬切](../scripts/tests/test_segment_planner.py)、[视频所选范围采用](../scripts/tests/test_cross_segment_continuity.py)、[分镜补图回执](../scripts/tests/test_supplement_and_board_receipts.py)、[对白与角色](../scripts/tests/test_batch2_narrative.py)、[声音绑定](../scripts/tests/test_voice_reference_cli.py)、[复刻分段与跨版续作](../scripts/tests/test_recreation_package.py)与全仓离线 pytest。涉及浏览器的实机编辑器用例按本轮要求排除。

### 资产工作台落账与修订保护（2026-12-02）

- **背景与原因**。制作库退役后，资产网站决定缺本地落账。资产快捷入口也可能使用默认确认原话、覆盖同名候选，或沿用已变化的资产需求。编导送审标记会误触发变更案清单漂移，重跑导演和视频自查可能改写已采用的原报告。
- **决定与边界**。网站确认复用现有资产母版与逐图确认契约。退回按原审批范围撤销，独立确认仍有效的图继续沿用。快捷确认使用非空用户原话，按旧版证据逐项核对资产需求。编导打回绑定原候选字节，变更案指纹保留正式版本和其他条目的核验。正式稿写前在项目锁内核对，自查续作回读原报告。
- **验证与依据**。离线通过了工作台合成决定、带依赖段的撤回、候选升版、代审提交与正式稿和自查报告写保护回归。[网站操作](development/review-workbench-operations.md#资产网站决定与交接) · [编导返修](development/artifact-adoption.md#编导对话确认) · [写保护回归](../scripts/tests/test_package_write_protection.py)

### 同场景长戏跨段无缝衔接：少拆段减缝、六档景别差防跳切门禁与同场双人空间锚定图（2026-12-01）

- **背景与原因**。30s 生成上限迫使长戏拆段。同机位中景硬接容易暴露两次生成的差异，人物板与空景母图也难以锁住双人比例与主光色温。
- **决定与边界**。同场文戏优先 20–27s；规划器优选相差至少两档的景别、反应镜、空镜或换轴反打。已有包只报软告警；双人紧接戏按需共用一张空间光色补图。[视频分段](../skills/voiceover-to-video-script/SKILL.md)与[衔接参考](../skills/storyboard-director/references/reference-asset-contract.md#连续事件因时长拆段时的实际衔接参考)
- **分镜到画布**。05 分镜用视频关的同一规划器预演拆段，按相邻两段完整镜号登记锚定图。`build-create-request` 解析独立头照、服装和场景参考，开工与红帧创建共用 Seedream 简称归一及补图授权诊断。06 的 `segment-source` 列出可挂载的已采用补图。写实人物源卡保留认证；纯场景道具状态图与无五官构图板自动免认证。临时项目回归覆盖单图创建离线预检、补图采用及两段写入后的正式校验。
- **现行状态注（2026-12-02）**。《贤妻归我》实测审图发现，写实过肩剧照会把原机位和景深带入其他段。跨段统一共用场次位置关系约束图（`SUP-*`，`roles: ["layout", "spatial_anchor"]`），用俯斜视无五官素体标定人物与家具方位，免人脸认证，禁止作为成片分镜出现。
- **历史成片回测（V1/R02）**。《销冠睡岗真香》的连续办公室戏与《贤妻归我》的反打和换景蒙太奇揭示四处盲区。① 用边界镜地点、时间和状态判断连续空间，允许跨场号；② 以编导资产分类识别人和地点，排除误标角色的产品碗；③ 反打、特写可免跳切提醒，多人站位仍单独核查，连续三段检查背景人物漏挂；④ 核对相邻段是否共用同一张多人锚定图，排除单人敷膜图、空景及各段独立线稿板。连续多段按整串镜号规划一张写实全局站位图。
- **验证与依据**。以 50s 同场戏检查段数和实际切点，并覆盖强制跳切、共用补图与换景免报。成片连续性仍需看相邻段剪接效果。[跨段回归测试](../scripts/tests/test_cross_segment_continuity.py)
- **现行状态注（2026-12-02，Stage A）**。空间锚定改用导演平视同侧轴线，按走位状态绑定，竖屏近景允许远处人物留在画外。[平视补图规则](../skills/storyboard-director/SKILL.md) 分段规划先最小化段内跨空间次数，再比较时长和动作代价，避免跨空间的强动作衔接吞并本可拆开的长段，并保留不足 4 秒过场的合法解。显式接缝 `state_id` 须由下段首镜状态图覆盖。[规划回归](../scripts/tests/test_segment_planner.py) · [接缝回归](../scripts/tests/test_cross_segment_continuity.py)
- **画布版次审计（2026-12-02，Stage A）**。`redframe_video_task.py audit-canvas --project "<项目>"` 只读枚举已登记子画布的视频生成节点。以当前采用稿与已刷新交付回执核对正文，曾回读为当前版本的节点现已偏离时标记回退。历史成片可与原回执匹配并保留任务 ID 和输出路径。离线测试覆盖子画布隔离、尾部原生引用、回退和历史成片。[审计回归](../scripts/tests/test_redframe_video_task.py)

### 销冠睡岗真香运行审计与续跑修复（2026-12-01）

- **运行证据**。本轮制作从主日志开头统计至 step 1869，逐个解析主日志返回的 44 个子会话。160 次定时调用中 150 次设为 180 秒，17 次遇到已有 `any` 定时器冲突。按定时任务 ID 匹配到 109 条通知，其后直接出现的 108 个模型回合读取 25,966,435 个缓存 Token。先前的 391 回合按关键词归组，误用用户事件名称，且累计数包含新输入和输出。69 次命令直接 tail 子日志，主对话单个模型回合上下文峰值 511,635。[协调入口](../AGENTS.md) 现按整批任务共用一个定时器、按工种延长间隔，限制研究回执并在阶段交接时压缩上下文。
- **候选与修订**。原会话 `29ed8111` 的 step 129 已成功登记 VID-R03，首次采用被既有基线拦下；step 135 才在登记变更候选时撞 ID。[修订控制](../scripts/core/revision_control.py) 在持锁并验证变更案及清单头后允许接入原路径、同修订、同依赖、同字节的普通导演或视频候选。同一变更案重放完全相同的登记保留审核，改了字节重置审核。导演与视频共用[候选登记](../scripts/core/artifacts.py)，导演刷新不再先删清单行。编导仍走原阅读稿和确认合同，待确认的影响范围须引用实际决定。
- **红帧与取材**。两个后台页面入口在导航前共用[历史媒体过滤](../scripts/core/redframe_workspace.py)，GET 媒体预载与附件 fetch 分别处理。截图等候准确图片卡挂载、解码和可见转圈消失。只读轮询对持续未落盘状态退避，409 保留原快照，人脸认证分别报告缺摘要和实际摘要不符。[单节点视频命令](../scripts/redframe_video_task.py) 在同一画布执行已审核节点的首次授权提交或续查，先记录点击意图，按节点、任务、输出路径核对回读。入口见[红帧操作](../skills/_shared/redframe-operations.md#视频提交结果未知时续查)。非整帧率取材及 macOS MeowLoad 分装的 ffprobe 已在本机以合成素材实测。
- **验证范围**。覆盖预登记视频候选从开案到同 ID 重放、冲突或隔离候选拒绝、红帧路由顺序、摘要超时、409 单写、挂载状态以及提交中断后零重按。使用离线原生结构和模拟页面，未向定稿业务画布提交生成。当前执行环境无法监听回环端口，独立 Edge 编辑器测试启动时收到 SIGABRT；在本次修改前的 HEAD 源码归档复现相同两例失败。

### 粗线稿构图故事板切镜解耦、免人脸认证、历史视频预加载防堵与成片五项工艺门禁（2026-12-01）

- **背景与原因**。《都在看我/造物者温泉酸面膜》6 段全片红帧 `Seedance 2.5` 实测与三方 Agent 联合复盘暴露出两类工程阻塞与五类成片细节瑕疵：① 竖版 `2×2` 粗线稿故事板默认被当成写实人物补图置 `requires_face_certification=true`，在红帧触发白圆头线稿人脸认证卡死；且多轮迭代后画布累积 7+ 个历史 `.mp4` 节点，打开画布时浏览器并发 `GET` 预加载媒体流占满本地 HTTP/1.1 代理连接池，导致 `PUT /api/workspaces/files/write` 超时，缩略图懒加载转圈未结束即被截入全景验收图。② 故事板一度机械绑定“1 格 = 1 次切镜”或同镜画跳景别诱发乱切；同时成片挑刺发现写“泡沫薄膜”诱发半透明果冻贴片感、湿巾擦除镜切镜瞬间未锁起幅残余胶膜失去前后反差、跨段门扇/手提包/坐姿接缝跳切、内心 OS 写成“轻声自语”导致张嘴对口型穿帮，以及无对白默剧段被模型自动垫入拨弦配乐。
- **决定与边界**。① **粗线稿故事板与切镜解耦**：在 [storyboard-director/SKILL.md](../skills/storyboard-director/SKILL.md)、[storyboard-planner/SKILL.md](../skills/storyboard-planner/SKILL.md) 与 [voiceover-to-video-script/SKILL.md](../skills/voiceover-to-video-script/SKILL.md) 确立纯白留空粗黑外轮廓故事板规范（不画五官/衣纹/毛刷细节、过肩偷拍锁三点一线透视）及“故事板格数 ≠ 镜头切镜数”（以 `03_导演` 镜数为准，同镜多格禁跳景别并在 `[分镜正文]` 合并为单镜连续动作）。② **自动免人脸认证与画布防堵**：在 [quality_rules.py](../scripts/core/quality_rules.py) 新增 `is_featureless_layout_material` 并接入 [video_prompt_package.py](../scripts/video_prompt_package.py) 与 [redframe_creative.py](../scripts/core/redframe_creative.py)，对纯构图角色（`layout`/`storyboard_layout`）及粗线稿补图自动将 `requires_face_certification` 置 `false`；在 [redframe_draft_ui.py](../scripts/core/redframe_draft_ui.py) 的 `open_workspace` 默认拦截非工作区附件读取的 `GET` 媒体流预加载，`wait_for_images_loaded` 增加 `.ant-spin`/`.anticon-loading` 清零门禁。③ **五项写词工艺巡检（`craft_warnings`）**：在 [quality_rules.py](../scripts/core/quality_rules.py) 新增纯函数 `scan_segment_craft_warnings` 并接入 `video_prompt_package.py` 的 `put-segment` 与 `status`，自动巡检温泉酸上脸误写“泡沫薄膜/透明贴膜”、湿巾擦除镜漏锁起幅残余胶膜状态、内心独白误用开口动词、无对白默剧段漏禁器乐旋律及粗线稿漏声明不借用线稿画风。
- **验证与依据**。6 段实测成片客观 `scdet` 切镜次数与导演稿 100% 吻合（`3/3/2/2/0/1` 切）；新增单元测试覆盖粗线稿免人脸认证、历史媒体预加载路由过滤、五项 `craft_warnings` 正反例，且全仓架构边界、文档引用完整性与 `pytest` 回归通过。

### 红帧画布强制三段式命名与拆解开头定题门禁（2026-11-30）

- **背景与原因**。近期新建红帧画布在点击「创作 → 画布创作 → 确认」及运行 `redframe_image_revision.py` / `redframe_draft.py` 写入生图与视频草稿时，未给顶部「项目名称」（`input[aria-label="项目名称"]`）命名，导致红帧「我的画布」列表堆积大量 `未命名YYMMDD` 项目，归档与回溯时难以一眼区分剧情、完成状态与所属品类。
- **决定与边界**。① **命名规则**：拆解对标视频后根据**视频内容开头**（0–15s 核心台词钩子或开场情境；原创项目取剧本开场钩子）定下简短「内容概括」，统一采用 `完成状况（进行中/定稿）/内容概括/品类` 三段格式（如制作期 `进行中/都在看我/碳酸`，结案定稿 `定稿/都在看我/碳酸`；`creator-polishing-mask-2` 造物者温泉酸抛光面膜默认品类为 `碳酸`），同步写入 [PROJECT_RULES.md](../PROJECT_RULES.md)、[project-layout.md](rules/project-layout.md)、[creative-director/SKILL.md](../skills/creative-director/SKILL.md)、[redframe-operations.md](../skills/_shared/redframe-operations.md)、[redframe-canvas-usage.md](../skills/voiceover-to-video-script/references/redframe-canvas-usage.md)、[voiceover-to-video-script/SKILL.md](../skills/voiceover-to-video-script/SKILL.md) 与 [depth-guided-recreation/SKILL.md](../skills/depth-guided-recreation/SKILL.md)。② **契约与兼容**：在 [project_kickoff.py](../scripts/core/project_kickoff.py) 新增 `parse_canvas_title`、`format_canvas_title`、`require_canvas_title` 与默认品类解析；既有历史项目的 `load_kickoff` 只读加载不破坏旧账，新写入画布（`redframe_image_revision.py create`、`redframe_creative.py`、`redframe_recreation.py`）强制校验 `kickoff.canvas.canvas_title`，并在 `recreation_groups` 比对画布规格时豁免标题元数据字段，确保后续从 `进行中` 切为 `定稿` 不使已打包的 `红帧分组稿_1比1.json` 失效。③ **自动同步与 CLI**：在 [stage_context_cli.py](../scripts/stage_context_cli.py) 的 `set-canvas` 与 `doctor` 支持登记/切换三段标题及诊断缺失项；在 [redframe_image_ui.py](../scripts/core/redframe_image_ui.py) 新增 `read_canvas_title` 与幂等 `ensure_canvas_title`（保留 `title` 属性中的 `/app/data/workspaces/newProject*` 工作区校验不变，仅更新输入框显示值），并在 [redframe_draft.py](../scripts/redframe_draft.py) 新增 `rename-canvas` 子命令供定稿改名并刷新回读核实。
- **验证与依据**。新增 [test_canvas_title_contract.py](../scripts/tests/test_canvas_title_contract.py) 覆盖三段格式正反例、默认品类推导、`set-canvas`/`doctor` 流转、复刻分组稿改名兼容、`RedframeImageUI.ensure_canvas_title` 幂等与持久化异常拦截及 `rename-canvas` 回读；架构边界、文档引用完整性与相关回归测试通过。

### 对标视频时长留长（15%–25%）与导演/视频提示词语速门禁（2026-11-30）

- **背景与原因**。《贤妻归我》全片复盘发现前 3 个生成段明显“烫嘴”：对标成片经过后期约 `1.15x–1.30x` 加速，上游编导/导演按原片加速后体感估算时长（甚至把 22–28 字台词压进 2–4 秒内，局部达 `7–11 字/秒`），下游视频模型在 1.0x 原生生成下被迫超高速连珠炮朗读并丢失动作与气口。用户明确拍板：**有对标参考对标，但每段/每场生成时长须比对标对应区间更长一些，抵消对标成片的后期加速**；无对标部分按 1.0x 自然语速兜底。
- **决定与边界**。① 规范层更新 [creative-director/SKILL.md](../skills/creative-director/SKILL.md)、[story-method.md](../skills/creative-director/modules/story-method.md)、[storyboard-planner/SKILL.md](../skills/storyboard-planner/SKILL.md) 与 [voiceover-to-video-script/SKILL.md](../skills/voiceover-to-video-script/SKILL.md)：确立“有对标留长 `15%–25%`”及 1.0x 自然语速区间（常规文戏 `3.8–4.6 字/秒`）。② 规则与 Schema 层在 [quality_rules.py](../scripts/core/quality_rules.py) 新增纯函数 `scan_storyboard_pacing_issues` 与 `scan_segment_pacing_issues`（`ON_SCREEN_TEXT` 不计发声字数；按发声字数、轮次与段内切镜损耗 `0.35s/刀` 计算有效字速与建议最低秒数），在 [storyboard-package.schema.json](../schemas/storyboard-package.schema.json) 场次增加可选 `benchmark_seconds` 字段用于对标留长核验。③ CLI 门禁层接入 [director_package.py](../scripts/director_package.py)（`put-scene`/`append-shots`/`status`/`register` 输出 `pacing_warnings` 并拦截 `spoken_chars >= 16` 且 `> 6.2 字/秒` 的严重超速镜）与 [video_prompt_package.py](../scripts/video_prompt_package.py)（`segment-source` 输出 `spoken_chars`、`recommended_min_duration_seconds` 与对标留长提示；`put-segment`/`status` 拦截 `spoken_chars >= 20` 且有效字速 `> 6.5 字/秒` 的超速段）。不强行修改已归档历史项目旧稿，仅对新落盘与注册候选生效。
- **验证与依据**。新增 [test_pacing_guardrails.py](../scripts/tests/test_pacing_guardrails.py) 覆盖 10 字/秒烫嘴镜拦截、切镜密集超速段拦截、`4.2 字/秒` 自然镜放行、`ON_SCREEN_TEXT` 排除与 `benchmark_seconds` 留长提醒；架构边界与全仓 `pytest` 回归验证通过。

### 同版续写、对白升版与图像审核回执（2026-11-28）

- **背景与原因**。重复初始化会覆盖稿件，局部确认会关闭无关疑点，补图登记在校验输入前就可能取消待审变更。拼版默认原话和补图默认通过项都可能形成失实回执。
- **决定与边界**。同版 `init` 返回进度，编导升版按新路径绑定对白证据，保留句继承核验，改写句关联原文。`confirm-dialogues` 按显式范围处理。补图先验文件、观察与变更目标，同字节同用途可引用上游核验；拼版确认绑定成品展示编号与用户原话。视频写段按实际发声检查正文，兼读两代外部证据字段；补画布地址沿用已登记规格。
- **验证与依据**。回归覆盖旧版字节、局部确认、补图拒绝后的变更单与请求文件，以及操作卡 JSON 经真实 `put-segment` 落盘。[对白来源](../scripts/tests/test_dialogue_origins.py)、[图片与拼版回执](../scripts/tests/test_supplement_and_board_receipts.py)、[视频写段](../scripts/tests/test_video_prompt_package.py)、[画布交接](../scripts/tests/test_stage_context_cli.py)。架构与文档引用 21 项通过；Python 全量 2276 项通过、2 项环境跳过，另有 55 项子测试通过；Node 19 项通过。

### 仓库五层单向架构收口、红帧 JS 三层纳管与全仓 Python 循环依赖清零（2026-11-27）

- **背景与原因**。多轮实测补漏后，`scripts/core/` 累积出由 27 个核心模块互相反向导入构成的单一强连通分量（`LEGACY_CORE_SCC`）：L1 状态/提示词原语反向读取 `artifacts` 与 `revision_control`，L2 领域模块（`artifacts`、`asset_refs`、`story_sources`、`canvas_readback`）反向调用 L3 治理与交接模块（`review_publication`、`production_handoff`、`agent_acceptance`、`revision_control`），外加退役 `visual_asset_library` 残留死函数、双导入别名（`core.*` 与 `scripts.core.*`）异常/凭据类身份分裂隐患，以及 `scripts/rhtv_*.js` 跨语言边界缺少自动门禁。
- **决定与边界**。按 [architecture-cleanup-goal.md](development/architecture-cleanup-goal.md) 与 [ARCHITECTURE.md](ARCHITECTURE.md) 完成四步收口，不引入动态插件或运行时调度框架，不增加常规制作开工必读负担（`docs/ARCHITECTURE.md` 仅挂在 [AGENTS.md](../AGENTS.md) 与 [CLAUDE.md](../CLAUDE.md) 仓库维护段落，双文件字节锁死一致）：① **红帧 JS 三层纳管**：明确 `rhtv_rich_editor.js`（零依赖只读 DOM 序列化）→ `rhtv_target.js`（显式目标与结构化 CDP）→ `rhtv_canvas.js` / `rhtv_cdp.js` / `rhtv_shot.js`（独立 CLI）单向边界，禁止 `scripts/core/*.py` 暗调 `rhtv_*.js`。② **死代码清理与分支隔离**：清理 `visual_asset_choices` / `visual_asset_product_usage` / `visual_asset_source` / `review_publication` 退役无引用函数，校正共享资产模块与 Branch A（`visual_readiness`、`redframe_creative`）/ Branch B（`recreation_*`、`redframe_recreation`）零互引门禁。③ **L1/L2 职责下沉与 `LEGACY_CORE_SCC` 清零（27 → 0）**：下沉无环 L1 存储原语 [manifest_store.py](../scripts/core/manifest_store.py) 与 [revision_store.py](../scripts/core/revision_store.py)；抽离无向上依赖的 L2 规则契约模块 `asset_choice_rules`、[quality_rules.py](../scripts/core/quality_rules.py)、[boundary_rules.py](../scripts/core/boundary_rules.py)、[acceptance_rules.py](../scripts/core/acceptance_rules.py)，以及 L2 剧本确认契约 [script_approval.py](../scripts/core/script_approval.py) 与分镜视觉交接门禁 [visual_handoff.py](../scripts/core/visual_handoff.py)（含跨 `core.*` / `scripts.core.*` 双别名类身份共享 `_PEER_MODULE`，并保留原模块公开/下划线重导出与 `monkeypatch` 钩子）；抽离测试共享夹具 `_canvas_sample_fixture.py` 消除 `test_canvas_readback` 与 `test_delivery_preflight` 互引。
- **验证与依据**。[test_architecture_boundaries.py](../scripts/tests/test_architecture_boundaries.py) 已将 `LEGACY_CORE_SCC` 锁死为 `frozenset()`，强制全仓 184 个 Python 文件（90 个生产模块 + 94 个测试模块）零跨模块循环依赖，并校验 `scripts/core/` 全量模块显式归属 L0–L3 单向无环 DAG；全量 `.venv/bin/python -m pytest -q`（`2,226 passed, 21 skipped, 55 subtests passed`）、`node --test scripts/tests/test_rhtv_*.cjs`（`19/19 passed`）与 `test_doc_reference_integrity.py`（`4/4 passed`）全部一次通过。

### 全链路五关复盘补漏、红帧免逐卡刷新提速、包工头分关隔离与退役 `production_plan` 彻底删除（2026-11-27）

- **背景与原因**。《公主护肤日》全流程 959 步完整跑通并交付红帧 16 个视频草稿框后，逐关复盘抓出四处漏网耗时坑与一块退役重代码：① 红帧底层 [redframe_recreation.py](../scripts/core/redframe_recreation.py) 的 `_rename_new_node` 在每次新建素材卡/草稿框改名后立即触发浏览器整页刷新（`_reload`），39 张素材卡 + 16 个视频框触发 55 次整页重载；且 [redframe_image_ui.py](../scripts/core/redframe_image_ui.py) 的 `set_ratio` 未限定可见控件，画布多节点时误报重复控件。② 旧版 [AGENTS.md](../AGENTS.md) 与 [execution.md](../docs/rules/execution.md) 硬性规定所有界面与画布批次由主对话亲自执行，导致主对话背负 25.4 万 token 历史记录运行。③ 第 4 关 `storyboard-director` 耗时 340 步，缺少分镜核对/模型能力抓取快捷 CLI，编导原创对白审核记录亦需手写提取脚本；`io.py:write_text` 使用 Python 3.10+ 专属 `newline` 参数，误调系统 Python 3.9 时崩溃。④ 早已退役的 `production_plan`（`core/production_plan.py`、`validate-production-plan.py`、`schemas/production-plan*.json`、`test_production_preflight.py` 共约 3,430 行）仍留在仓库。
- **决定与边界**。① 红帧批量建卡改为 `reload_after_rename=False` 后台直写画布名称、全批建完再统一 `_reload` 一次（同步覆盖 [redframe_creative.py](../scripts/core/redframe_creative.py) 与 [redframe_recreation.py](../scripts/core/redframe_recreation.py)），人物认证以真实文件名是否含“无头”及 `requires_face_certification` 为准；`RedframeImageUI.set_ratio` 限定 `button:visible`；`io.py:write_text` 改为 UTF-8 字节原子写入兼容全版本 Python。② 更新 [AGENTS.md](../AGENTS.md)、[CLAUDE.md](../CLAUDE.md) 与 [execution.md](../docs/rules/execution.md)：确立“主对话轻量包工头 + 每阶段委派全新 `self` 干净上下文子代理（含 `headless_edge` 红帧命令行任务，继续禁用无终端权限的 webview `browser` 子代理）”，阶段收工即释放过程上下文。③ 新增 [visual_stage_cli.py](../scripts/visual_stage_cli.py)（`outline`、`save-check`、`capture-redframe-capability`、`init-dialogue-evidence`）并写入 [storyboard-director/SKILL.md](../skills/storyboard-director/SKILL.md) 与 [creative-director/SKILL.md](../skills/creative-director/SKILL.md)。④ 物理删除退役 `production_plan.py`、`validate-production-plan.py`、`production-plan*.schema.json` 与 `test_production_preflight.py`，同步清理 [schema_contracts.py](../scripts/core/schema_contracts.py)与蓝图说明。
- **验证与依据**。在 `/Users/liuyang/Desktop/公主护肤日_流程实测_20261126` 实测 `visual_stage_cli.py outline` 与 `stage_context_cli.py status`（16 个视频段全部 `complete`），文档引用完整性、分镜/视频/资产/红帧相关回归全绿。

### 原创视频提示词 v2.0 减重、逐段写入与红帧一键交付（2026-11-27）

- **背景与原因**。《公主护肤日》实测在完成导演包 `DIR-R07` 与第 3 关分镜核对/敷膜补图后，在最后一关 `voiceover-to-video-script` 再次连续 6 次触发 `stream reading error: unexpected EOF`：① 原创线旧 `video.prompt`（v1.0）要求手写 188 条 `director_coverage` 逐字切片锚点、对白抄录、跨场引用与素材哈希，导致 12 段提示词文件膨胀至约 47 万字节（正文仅约 1.5 万字，95% 为人工抄账）；② 复刻线已有 `redframe_draft.py write-recreation` 一键写画布，而原创线既无 `video_prompt_package.py` 渐进写入 CLI，也无 `write-creative` 交付入口，迫使执行者通读数千行画布脚本并在单轮拼装大体积输出，撞上代理约 40 秒单轮流式超时上限。
- **决定与边界**。① `video.prompt` 支持 `schema_version: "2.0"`：[generation_boundaries.py](../scripts/core/generation_boundaries.py) 对 v2.0 免除人工逐句锚点 `director_coverage` 抄录，完整保留正文纯净度（`submitted_body_issues`）、必现画面原句（`validate_required_visuals`）、对白不重不漏（`replay_source_audio`）、时长（`validate_shot_durations`）、已确认资产与分镜交接（`require_bound_asset_materials` / `require_handoff_visual_inputs`）及字节哈希依赖校验；v1.0 历史包与测试全量兼容保留。② 新增 [video_prompt_package.py](../scripts/video_prompt_package.py)，提供 `outline`、`segment-source`、`init`、`put-segment`（自动解析 `AST-*`、已采用补图 `SUP-*`、`PROD:*` 产品参考包路径/哈希/动作键、自动回填对白与同场/跨场连续性并逐段门禁校验）、`status`、`register`、`self-check-template`。③ 新增 [redframe_creative.py](../scripts/core/redframe_creative.py) 并在 [redframe_draft.py](../scripts/redframe_draft.py) 接入 `write-creative` 子命令（支持 `--preflight`），复用红帧源卡上传、人脸认证、槽位连线、视频参考直传、原生 `{{ref}}` 富文本序列化、刷新回读与防重叠布局检查，并同步接入 [draft_delivery.py](../scripts/core/draft_delivery.py) 的正式回读核验（默认只存草稿、严禁点击生成）。④ 在 [voiceover-to-video-script/SKILL.md](../skills/voiceover-to-video-script/SKILL.md) 写明渐进式分段写入与 `write-creative` 标准快速路径。
- **验证与依据**。在 `/Users/liuyang/Desktop/公主护肤日_流程实测_20261126` 实测 `video_prompt_package.py outline` 直接解析出 `DIR-R07` 全片 47 镜、35 项已确认资产、`SUP-S10-MASK-R07` 补图及 R14 产品包；实测首段与收口时补正 `cmd_put_segment` 对 `director_shot_audio`、`validate_shot_durations`、`validate_required_visuals` 的调用签名、5.0 导演包 `rhythm` 秒数解析、`cmd_status` 候选 `revision` 字段、`cmd_register` 对同路径未审 `candidate` 原地刷新 `checksum`（已采用或已验收条目仍拒绝覆盖），并在 [delivery_files.py](../scripts/core/delivery_files.py) 将编导 `asset_requirements[*].reference_paths` 及资产清单镜像拷贝的规划提示与实际确认输出区分（保留 `confirmed_outputs`/`materials`/`product_pack` 严格字节校验）；红帧 `write-creative` 实测 39 张素材卡与 16 段草稿时同步修正 [redframe_creative.py](../scripts/core/redframe_creative.py) 顺序与实测尺寸分组排布（先按人物/补图/场景/道具/产品分组以卡片实测宽高排开并 `适应视图` 再做人脸认证，避免未归位叠卡遮挡 `.labelText`），并在 [draft_delivery.py](../scripts/core/draft_delivery.py) `_matches_bundle` 对齐 `source_artifacts[].checksum`/`sha256` 使 `stage_context_cli.py handoff` 正式识别 `canvas: complete`；同画布二次修订 `VID-R08`（新增 5 张源卡 + 16 个 `R08` 草稿框，画布累计 47 张源卡）实测复现红帧 Vue Flow 最小缩放 `minZoom=0.2` 下纵向高度突破 `8,300` 画布单位导致底部节点溢出 `2480×1660` 视口（`focus: node is outside the task viewport`）及单批 47 张高清图 `digest_image_outputs` 触碰 20 秒读取预算报 `KeyError: 'sha256'`，已在 [redframe_creative.py](../scripts/core/redframe_creative.py) 增补跨版本右侧自动分栏居中排布（纵向跨度超 `7,200` 单位时以 `module_x = other_max_x + 420` 排入右侧新列并对齐既有纵向中轴，不移动历史节点）及 `_read_images_batched`（12 张/批）、`_digest_slots_batched`（6 节点/批）分批哈希校验，实测 `VID-R08` 全 16 段草稿写入与刷新回读一次通过；回归覆盖 [test_video_prompt_package.py](../scripts/tests/test_video_prompt_package.py)、[test_delivery_files.py](../scripts/tests/test_delivery_files.py) 与现有边界、文档链接完整性测试。

### 导演包逐场落盘与校验报错可读化（2026-11-26）

- **背景与原因**。《公主护肤日》流程实测导演线（`a5fc2441` 派出的 `352b4c42`、`fb46d6df`）两次在准备、阅读登记、路线比较完成后卡死：执行者试图在一次回复里输出整份 11 段 v4 导演包（参照旧稿约 16 万字节），宿主连续报 `stream reading error: unexpected EOF`，`03_导演/` 一直为空。SKILL 虽写“逐段细写、同一累计 JSON”，但没有逐段写入的工具，累计 JSON 只能整份重写；登记候选与自查报告又要执行者自行翻 `artifacts.register_workspace_artifact()` 和 `agent_acceptance.acceptance_binding()` 源码手拼。`story_sources` 对白类校验与流程授权校验只报笼统原因（如“跨镜对白片段遗漏、重复或改写”“流程授权已撤回、项目/阶段不符或依据不完整”）。
- **决定与边界**。新增 [director_package.py](../scripts/director_package.py)：`init`（从当前采用编导稿预填顶层来源，只需给 `director_rules`）、`put-scene`（按 `scene_id` 追加/替换、按段落排序、单场 v4 结构校验、跨场镜号查重）、`status`（已写/待写段落、缺失对白、给出局部或全片校验命令）、`set`（顶层创作字段）、`register`（先跑全片严格 `story_sources` 再登记候选，不采用）、`self-check-template`（写好绑定、profile 哈希和全部检查项的自查骨架）。采用仍走原 `accept-artifact`，不新增门禁或确认机制。[storyboard-planner/SKILL.md](../skills/storyboard-planner/SKILL.md#渐进式读取与逐场落盘必须用禁止一次读全片原文或输出整包) 规定必须逐场落盘、禁止一次输出整包，[stage_handoff.py](../scripts/core/stage_handoff.py) 导演交接卡同步提示。[story_sources.py](../scripts/core/story_sources.py) 对白、段落覆盖、镜号类报错写明镜号/对白/差异，命令行改为单行 `ERROR:`；[agent_acceptance.py](../scripts/core/agent_acceptance.py) 授权不符逐条列出原因。
- **验证与依据**。在实测项目副本上用旧稿 11 场跑通 `init → put-scene → status → register → self-check-template → accept-artifact`；局部校验能直接报出 `DLG-004` 新旧原句差异；授权项目路径不符会写明两条路径。相关回归 344 项通过。真实导演线由新执行者按新入口重跑，结果见下条补充。
- **同日根因复查与格式减重（用户批准《导演精简方案》）**。新执行者按“一场一写”仍在写 S01 时连续 8 次中断。统计当天 37 次 `stream reading error`：全部发生在导演执行者动笔写戏那一步，跨两种模型，均在请求后 40–75 秒、零输出时断开，断开时上下文 15–20 万 token；同期主对话一次输出约 1.1 万 token 未断。判断为“长时间无输出被网络链路掐断（本机经 FlClash 7890 代理，具体环节未确认）”叠加两项架构问题：导演动笔前读入过多资料（整份编导稿与预填来源重复、1076 行 schema 全文、后台代码），以及 v4 格式让同一刻在场次正文、运镜五步、`take` 起止、`cut` 触发里重复写三四遍（旧稿 57 镜量出约 1.4 万字重复，每镜重复竖屏规则约 2500 字）。用户否决“拆成 1–3 镜一写”的补丁（伤连贯性），改为：① 新增 [storyboard-package 5.0](../schemas/storyboard-package.schema.json)：`take` 三项合为 `action`，`cut` 只留 `exit`/`handoff`，`camera.focus` 可选，`audiovisual_flow` 只写整场走向；4.0 另存 `v4 schema` 照常读取，`story_sources`、`artifacts`、`review_publication`、`production_handoff`、`generation_boundaries`（动作/切点同时认 `action` 与旧 `take`）同步接受 5.0；[director_reading.py](../scripts/core/director_reading.py) 对 5.0 从逐镜内容生成阅读版。② [director_package.py](../scripts/director_package.py) 改为一次写完整一场，自动补齐每镜来源段落、对白说话人与原文、对白编号，撤掉拆碎写法。③ 导演文档去重：手册只留职责/流程/红线/交付，执行规范并入 [镜头规划](../skills/storyboard-planner/modules/shot-planning.md#导演包-50-字段写法) 后删除，模板改为 5.0 整场示例，审查门槛、分段方法、画面构思、运镜基础、检查清单、视频方法中的旧字段与“五步格式”要求同步改写；导演不再读 schema 全文与整份编导稿。文档总量约 4.9 万字降到约 4.46 万字（专业方法正文保留未删，低于方案估计的降幅）。知识包 `导演规划方法.md` 的 `source_paths` 仍列已删除的执行规范，属知识治理范围，未改。全量回归除改动前即失败的 12 项（本机临时目录与 ffmpeg 环境）外通过；真实两场对比试验结果见后续补充。
- **同日恢复导演渐进式读取、砍除强制教材必读**。两场试写（`aa7d80d6`）在未写一镜前上下文仍涨到 13.1 万 token 并再次断流。核出导致“渐进式读取”变成“一股脑全塞”的三处硬绑定：① `shot-planning.md` 用三个 `--required-reference` 强制开工全文预读三篇影视入门教材及《画面构思》；② `method_documents.py` 只对编导截取《造物者抛光面膜真实使用过程》，对导演原样塞入整篇（含视频参考片绑定与补图流程）；③ 执行者开工一次读入 2.6 万字节全片 `导演编导来源.json` 并在 `init` 时一次性推演全片 1.5 万字。用户指示直接砍掉冗余必读、恢复渐进式读取：去掉 `shot-planning.md` 强制 `--required-reference` 与 `--show-task-basis`，将三篇基础参考与《画面构思》恢复为按需查阅，把实战准则收进 `shot-planning.md`；在 `method_documents.py` 新增 `_director_mask_excerpt` 仅保留导演职责章节；在 [director_package.py](../scripts/director_package.py) 新增 `outline`（全片紧凑大纲）、`scene-source --paragraph`（写哪场取哪场原文）及大场分上下半场追加的 `append-shots`；同时将三篇 `foundations/01~03` 与 `visual-conception.md` 从 1.37 万字浓缩为 2250 字实战速查卡（砍除约 84% 教科书名词解释与免责套话，保留全部实战边界与锚点）。
- **同日实测跑通 `DIR-R07` 并落入“总—分—总”分组并行导演机制**。执行者 `7ec8843b` 按渐进式读取（动笔上下文由 19.6 万降至 5.8 万）完整写出《公主护肤日》11 场、47 镜 5.0 导演包 `DIR-R07`（估算总长 143.5s，紧凑体积由旧 v4 的 65,962 字降至 50,416 字），一次通过 `story_sources` 全片严格校验与 11 项真实自查，经 `accept-artifact` 正式采用（事务 `REV-TX-2db369a048d84fa6`）。按用户确认的架构，在 [director_package.py](../scripts/director_package.py) 新增 `save-plan`（校验全片段落不重不漏及每场进出交接棒）与 `group-brief`（分场导演按组只读领取规则、交接棒与本组原文），同步修复 `--scene`/`--shots`/`--header` 相对项目根路径解析，并在 [storyboard-planner/SKILL.md](../skills/storyboard-planner/SKILL.md) 规定 >4 场中长片默认走“总导演定交接棒、同空间归同组并行写、总导演统稿收口”。

### 资产对话交审卡死修复与红帧后台优先指南（2026-11-26）

- **背景与原因**。《公主护肤日》流程实测资产阶段（`a5fc2441`，83 轮）：① 用户“先把资产通过”后 `chat_asset_review.py confirm` 报 schema 错误，45 张图未落账——编导稿 `wardrobe_states[].output_id` 含中文和下划线，`confirm` 与 [character_boards.py](../scripts/core/character_boards.py) 直接拼 `GAP-{ast}-{output}`，撞上 `visual-asset-manifest.schema.json` 的 `^GAP-AST-[A-Z0-9-]+$`；同时确认 JSON 必须再抄一遍 `shown`、不支持标准输入。② 开工口头同意“缺图用红帧额度”但未登记 `image_generation`，资产交接只给盘点复用，`stage_context.py` 两条笼统报错让执行者连撞 3 次。③ 同轮换图、取消风格参考时重建批次并累积多份乱码命名交审清单；交审只给路径，用户无法直接看图。④ 红帧出图无现成整段入口，执行者现场写点击脚本、用错 Python 版本、自造下载方式，单张图耗 20 多步。
- **决定与边界**。① 新增 `character_boards.scope_gap_id()`：合法输出 ID 保持原形式（兼容历史清单），含非法字符时转大写连字符并附 8 位哈希；`confirm` 与拼版失效同用。CLI 层 `read_decision()` 省略 `shown` 时按 `--shown` 补齐、`-` 读标准输入，核心确认语义不变。② `kickoff` 未登记 `image_generation` 时返回 `image_generation_missing` 提示；`stage_context.py` 资产出图范围报错逐条列出缺授权、不在交接资产/输出、待拼版、已确认、已在批次（提示改原回执）、已拒用的具体目标。编导 SKILL 速查补开工登记 `image_generation`。③ `show-round` 自动跳过用户已取消资产的目标与旧图（`active_targets`，确认时同口径复核）；就绪时把本次展示图按序链接到 `00_项目管理/资产交审/待审图/<编号前12位>/`、写 `最新交审.md`，macOS 自动打开（`--no-open` 关闭，测试环境不打开）；交审指南写明同轮换图直接改原批次回执、不另开批次。④ 红帧是外部平台不做干预，在 [红帧操作](../skills/_shared/redframe-operations.md#后台优先的快速路线新建画布--出图--取原图) 补“后台优先”指南：固定 `.venv` 与后台 Edge，读画布/预检/等图/下载原件走 `/api/workspaces/files` 封装，新增 `RedframeImageUI.read_output_bytes()`；必须点击的建画布、上传、建卡、连线、写词、参数、生成仍走现有封装；建卡与写词改后台写入列为待在线验证。
- **验证与依据**。新增回归覆盖中文输出 ID 的缺口编号、`shown` 补齐与标准输入、已取消资产跳过；相关回归见 [对话交审回归](../scripts/tests/test_chat_asset_review.py)。`test_visual_asset_projects.py::test_ast_original_images_reach_planning_and_generation_request` 在改动前的 HEAD 上同样失败（macOS `/private` 临时目录路径差异），与本次无关。公主护肤日实测项目的 45 张确认需用户重新发起，红帧指南待下次正常出图实测。

### 本地交稿报错可读化与开工步骤精简（2026-11-26）

- **背景与原因**。《公主护肤日》流程实测（`a5fc2441`）中，[review_text_cli.py](../scripts/review_text_cli.py) 的 `prepare` 吞掉本地校验 `ValueError` 原文，导致执行者多绕 9 轮排查；`stage_context_cli.py kickoff` 把产品参考包全量 `sha256` 与历史反馈原话打入标准输出，且需再单独调一次 `authorize-workflow` 复述同一份决定依据；`stage_context_cli.py status` 在正常等待人审停点返回退出码 2，易被误判为命令故障。
- **决定与边界**。① [review_text_cli.py](../scripts/review_text_cli.py) 的纯本地 `prepare` 命令改为输出单行精简的本地校验原因（限 300 字），远端审核命令仍保留原有防泄漏笼统提示；同类问题已记入[制作优化台账](production-improvements.md)供后续阶段同步排查。② [project_kickoff.py](../scripts/core/project_kickoff.py) 保留完整 `resolve_product_pack()` 供下游核验，`kickoff` 返回的 `product_reference_pack.references` 收敛为紧凑摘要字段（`id/path/role/usages/coverage/action_key`）。③ [stage_context_cli.py](../scripts/stage_context_cli.py) 的 `kickoff` 支持可选 `--authorization-id` / `--authorize-skill` / `--authorization-ref` 同一步登记流程授权（省略 `--authorization-ref` 时复用 `kickoff.decision_ref`），保留原 `authorize-workflow` 兼容入口。④ [stage_handoff.py](../scripts/core/stage_handoff.py) 在仅有正常人审等待、无真实阻塞项时标记 `waiting_for_user: true`，`status` 命令退出码改为 `0`，`production_allowed`/`ok`/`blockers` 语义不变。
- **验证与依据**。回归覆盖 `test_review_text_cli.py` 与 `test_stage_context_cli.py`，并实测新项目 `/Users/liuyang/Desktop/公主护肤日_流程实测_20261126` 的 `status` 返回退出码 0。
- **同日补充（开工精简与对白口径）**。用户确认保持统一的对白审核记录流程，不按原创/对标拆分双轨；同时将 `production-improvements.md`、`ACTIVE_VERSION.md`、`skill-config.md` 移出常规制作开工必读路径，并在 [AGENTS.md](../AGENTS.md)、[CLAUDE.md](../CLAUDE.md)、[PROJECT_RULES.md](../PROJECT_RULES.md) 明确开工只先读总规则与当前 `SKILL.md`，其余细则走到对应步骤再读；在 [creative-director/SKILL.md](../skills/creative-director/SKILL.md) 补齐开工到交审的最小命令速查。

### 全量审计回归修复与多批死代码减重（2026-11-26）

- **背景与原因**。全量审计 `5980bae` 检出三处回归与四大块历史残留：`scripts/core/asset_refs.py` 将 `_confirmation_file` 改为 `confirmation_reference` 后漏改 `require_references()`；两份旧测试未同步候选 ID 强校验与已删除的 `visual_asset_projects.validate()`；仓库仍保留零引用死脚本、已退役的旧版 v78 网页编译适配层及 Zod 依赖、旧外部 Vault 载体审计层、`verify_workspace.py` 和旧版文件式人工分镜回执分支。
- **决定与边界**。用户明确确认全部裁剪。保留 `5980bae` 候选 ID 强校验与现行拍片链唯一用到的 `source_review_segments` / `SOURCE_SEGMENT_FIELDS`（移入 [prompt_body.py](../scripts/core/prompt_body.py)）；移除 `web_content.py`、`validate_web_content.mjs`、`scripts/review/script-template.js`、`references/web-contract-v78/`、`package.json`、`package-lock.json`、7 份 v78 网页适配测试与 4 份历史适配说明；移除 `audit-knowledge-entrypoints.py`、`knowledge-entrypoints.json`、`skills/knowledge-maintainer/references/audit-contract.md`（保留 `knowledge_blocks.py` 仍在读取的 `knowledge-policy.json`）；移除 `verify_workspace.py` 及 `asset_refs.py` / `quality_evidence.py` 的旧文件式 `confirmation_ref` 与 `white_reference` 分支（`require_references` 与偏差接受统一沿用 `agent_acceptance` / `revision-candidate`）；同时移除未入 `knowledge/manifest.json` 的经验残留、3 份 `probe_*.py`、`build-image-review-delivery.py`、`visual_context_budget.py`、`workflow_regression_loop.py`、`validate-obsidian-index.ps1` 并精简 `.gitignore`。同步更新 [check_first_run.py](../scripts/check_first_run.py)、[.github/workflows/checks.yml](../.github/workflows/checks.yml) 与相关文档。
- **验证与依据**。222 份 `.py` 编译通过；`knowledge/manifest.json` 与 `knowledge/runtime/` 57/57 一一对应且 `knowledge_runtime` 通过；`check_first_run.py` 必需项与 Node 24 通过；全量 Python 回归 `3312 passed, 3 failed（本机缺 ffmpeg）, 21 skipped, 216 subtests passed`，零代码回归；Node 离线回归 `19 passed, 0 failed`；`test_doc_reference_integrity.py` `4 passed`；改动涉及 [prompt_body.py](../scripts/core/prompt_body.py)、[asset_refs.py](../scripts/core/asset_refs.py)、[quality_evidence.py](../scripts/core/quality_evidence.py) 等文件。

### 生图隔离检查与审核阅读回执（2026-11-26）

生图提交先检查候选隔离和项目生成授权，通过后才读取正式参考图和准备生成请求。审核打包允许尚未登记阅读回执时生成审核包，按实际状态提示补读。存在的回执仍按原规则验证，打包期间依据文件发生变化时中止写入。

回归覆盖两种生图工具的候选拒绝、无阅读回执时的跨阶段打包，以及写入前依据文件被替换、删除、清空或无法读取。计量和资产审核测试分别走公开产前入口及 Skill 合同审核，资产候选仍交用户验收。

### 单图返修等待与资产网页审查（2026-11-25）

《返场首演》单图返修的 41 个主对话响应中，有 8 次只收到空终端会话号。宿主现在可以在同一次调用内承接原进程。资产 Web 批次等待原审查线程；检查 ID 由 schema 固定，证据仍由模型逐项给出，所审原文从本轮输入绑定。普通审核包在单次打包内复用已校验的阅读证据。离线验证、逐请求依据及未实施项见[批次报告](development/agent-execution-efficiency-reset.md)。

2026-11-26 第 28 轮修正了项目参考扩展名漏传、旧自由文本恢复通过及生成出队后缺少复核的问题。资产网页保留逐项观察，在实际审核命令上核对附件，旧依据无法复核即保留为历史。ImageGen 和即梦在调用前重读授权及本任务交接请求。八组临时项目测试覆盖正常提交、拒绝和换版，生成适配器使用替身。`审核合同`

### 复刻本地写词与补素材并行（2026-11-25）

- **原因**。复刻交接原先将外观素材缺失同时作为本地写词和正式画布的阻塞条件，导致素材用途已明确的镜段仍要等图。
- **决定**。普通交接列出按段待补资产，素材阶段补图，本地正文按已确定用途先写。补图后沿用正文更新素材绑定和依据，正式画布仍核实际素材和确认。[复刻方法](../skills/depth-guided-recreation/modules/recreation-method.md#接入既有制作入口)
- **验证**。普通交接及写词输入同时接受剧情镜和待补包装的展示镜。正式校验仍拦缺图展示镜，挂图后交接不再报缺项。人物缺图在普通写词路线同样标为待挂。[入口测试](../scripts/tests/test_recreation_prompt_context.py)


### 明确淘汰资产图（2026-11-25）

- **原因**。普通确认延续旧清单，工作台也可能复用旧导出或重新收集已确认项。只删图片文件时，旧清单和引用仍能保留已淘汰的输出。
- **决定**。已确认图先以准确输出登记撤回，标记受影响引用，再清理对应项目图片和画布节点。候选删除只处理指定图。同版新清单排除撤销输出，保留其他有效确认。[项目规则](rules/visual-production.md#用户明确淘汰资产图)
- **验证**。本地普通入口用例核对候选文件删除、确认撤回、指定镜头标记及再次导入旧确认被拒绝。工作台重新导出保留无关的头像和服装。`回归用例`

### 普通对话和工作台共用已确认资产（2026-11-25）

- **原因**。工作台生成服装只认工作台内部的大头照前置项。导出也只收集内部制作项，新清单会覆盖普通对话已经采用的资产。
- **决定**。从同项目、同版编导的正式清单读取已确认大头照，服装引用原件并绑定原确认。工作台导出合并仍有效的已有输出，沿用原图和原确认。按原返修规则处理撤回的工作台输出。`工作台规则`
- **验证**。隔离项目经普通对话确认大头照和水杯，经工作台服装请求与确认导出。导出后原头像和水杯仍可读取，重复提交返回同一个导出。头像字节被替换后，原服装依赖失效。`回归用例`


### 对标环境母图从角落取全景（2026-11-24）

- **背景与原因**。用户反馈按对标做出的环境资产局限于原镜头。普通母图模板没有写出角落机位，住宅和深度复刻还有“只补本次镜头所需”的口径。Web 首张 45° 图沿用旧模板的派生视角正文，仍限制仅调整相机。
- **决定与边界**。新制可复用母图从室内角落或室外边缘斜看，按对标结构和已确认动线合理补全画外空间。沿现有 `ASSET-FORMAT` 核实际生图正文和成图空间覆盖，记录不足的范围与影响。派生图沿用同一布局，实际视频机位及原片走位以对应分段为准。[场景指南](../skills/asset-image-assistant/references/03-scene-master-guide.md#可复用环境母图的取景与补全)
- **验证与依据**。在临时项目运行普通 `prepare`，核实指南及 `ASSET-SCENE-METHOD` 纳入本轮依据。用内置环境模板回归两种 Web 入口，确认首张实际正文含角落机位、空间覆盖与补全，后续视角仍沿原顺序引用。实图效果待适用项目复核。`Web 回归`

### 固定人物按实际红帧源卡认证（2026-11-24）

补图可能发生在任何阶段。固定人物的带脸输出按资产类型触发认证；同一源卡、原图地址和图片哈希均吻合才能复用。中断回到原卡查询，无头服装沿用服装流程。见[红帧生图入口](../skills/_shared/redframe-operations.md#生图)。

### 普通对话按完整资产需求一次交审（2026-11-24）

《返场首演》的 16 项源图分四次登记了用户决定。旧派工卡让每个制作批次找用户审，人物和场景指南又把内部制作参考绑在提前人审上。现在开工列全需复用、制作及待定的输出，独立图一起制作，派生图等实际参考齐备后接续。源图按整轮名单一次展示，部分通过只登记指定项，人物板沿源图确认拼版。女主 5 张原图的限定副本回放将两份执行回执汇成一次展示，原消息一次登记，5 份文件字节与历史母版一致，4 张自动拼版与原成品逐像素一致。正式项目剩余 4 张来自 3 个制作批次，已用同一编号一次展示，等待用户决定。[整轮交审与返修](../skills/asset-image-assistant/references/05-asset-manifest-handoff-guide.md#普通对话整轮交审)

《返场首演》梳妆区在压缩后曾翻历史寻找临时脚本，7 次短等待只取回后台进程号。资产派工卡现直接带有界等待参数，单图按原回执定位创建、提交或本地交付进度；整轮清单可展示时立即交审，性能复盘在展示之后。见[红帧生图入口](../skills/_shared/redframe-operations.md#生图)。

### 机械拼版沿用源图人审（2026-11-23）

- **原因**。《梦雪车上爆改》的头照与服装均已通过，成品只是等比拼接，仍要求用户再审一遍。用户明确机械拼版无需再次审图。
- **决定**。执行者核对两张确认源图、顺序、比例、裁切和目标尺寸，记录成品与来源后交接。直接复用无对应确认来源的人物板仍按原入口选图。见[人物 1×4 拼版](../PROJECT_RULES.md#人物-14-拼版)。
- **验证**。本项目已有三张人物板通过，最终图片门禁可回读。普通制作规则已更新，网页代码及其发布状态未调整。

现行状态注（2026-11-26）：源图仍保留各自的用户确认。新拼版须先展示成品，由用户本人通过该文件后交接，见[现行人物拼版规则](../PROJECT_RULES.md#人物-14-拼版)。同日在《公主护肤日》流程实测中用户补充明确：人物 1×4 拼版的大脸图必须占满左侧（左、上、下贴边，不留外圈白边）；头照源图自带外圈白框时先裁除外白框再按画布全高等比铺满左侧，超 2.5 比例适配时仅右侧服装区上下居中承接，已同步规则、`character_boards.py` 与回归测试。

### 阶段结束后按原回执计算交接（2026-11-22）

- **原因**。《摇钱树》曾在资产审核前写入草稿，续作又把画布上的候选参考报作已完成。原交接命令核对调用者提供的目标，恢复时仍要由执行者找下一步。
- **决定**。由现有 `handoff` 按采用版本、资产确认、镜号和草稿回读计算就绪动作。工作可并行，接收入口按当前依据复核；可选补图沿原视觉请求记实际依据。中断后重新运行同一命令。草稿保存结果不明时先沿原目标只读查原节点。
- **状态与事务核对**。普通交接启用后，`status` 继续读取旧的 `next_stage`，出现已能启动导演但状态报阻塞的情况。普通状态、派发和准备统一按当前证据计算就绪范围。传统人工交接继续按登记阶段办理。修订事务检查由修订模块提供，交接在写卡前核对事务，发现未完成的提交意图时等待修订恢复。隔离回归覆盖编导整稿首次及修订采用、旧阶段值残留、授权和文件变化，以及有提交意图但无结果的事务。
- **验证**。《摇钱树》正式重做的隔离副本回放编导采用前后两份实际记录。采用前停在审核，采用后稳定给出导演和资产任务。另用原导演自查报告对应的历史检查清单复现镜号判断，`S01-001` 缺确认资产时拦截，恢复原确认导出后推进到视觉检查。两个状态均用新进程复跑，显式指定视频仍不能跳过。现行检查另检出历史导演授权及自查清单漂移，现场平台未连。[交接入口](development/review-to-canvas-entry.md#阶段结束与恢复) · [自动流转实现](../scripts/core/production_handoff.py)
- **红帧实测**。用户授权的新空白测试画布先保存 T01，确认持久化后退出。新后台进程只读找回原节点。T02 创建后，时长控件超出视口，再次重开并增高后台视口，沿 T02 原 ID 补完。第三个核验进程刷新后恰有两段，T01 整节点与中断前完全一致，两段均无生成记录。覆盖确认落盘后的中断与节点部分写入后的续作。`本地实测回执`

### 视觉依赖按镜号核对后再写视频（2026-11-21）

- **背景与原因**。《熬夜急救》出现邻座和门位问题，《老板娘 AI 酸》到视频和画布初稿已完成才补查女二躺椅和两张桌的位置。现行视觉顺序已经要求先检查。原采用程序只检查交来的引用，漏检没有列入稿中的场景母图和分镜请求。两案经过临时脚本和人工交接时也没有持续使用准确采用版。
- **决定与边界**。沿原分镜选择记录核准确导演版、镜号和实际看图结论。写词前使用 `generation_boundaries --shot-id`，正式视频采用和画布预检消费同一份已有缺口和补图请求。按镜号核需要制图的场景母版及已选关系图。只阻塞受影响的镜段，已有图可复用，明确取消的请求保留决定后退役。人物、产品和动作仍沿各自的准确用途合同。程序核已登记的依赖，协调方负责识别和登记实际空间缺口。[现行入口](rules/visual-production.md#导演到视频的视觉交接)
- **验证与依据**。原《老板娘 AI 酸》R01 的正式采用校验曾通过。只读重放中，现行检查分别拦下女二躺椅与另一张桌的镜号，走廊已补齐时其镜号通过。在隔离重放中移除后来登记的两张场景母图，分别报缺走廊和办公室。对《熬夜急救》，只读检查命中 R01 退回资产请求，R02 仍是候选。回归覆盖按镜暂停、正式采用、画布资料漏挂、复用及请求退役。[回归测试](../scripts/tests/test_visual_readiness.py)
- **现行状态注（2026-11-22）**。写词前按镜号要求登记与已采用导演稿字节相符的实看结论。指定复用的关系图锁定具体图片，稿件和画布预检核实际选用图与用途。两份旧任务在本地完成 13 项只读及隔离回放。《熬夜急救》的站台、邻座缺口与《老板娘 AI 酸》的躺椅、另一张桌继续被拦下。用模拟记录验证走廊漏查和旧版结论会被拦截，合用走廊图可以复用，挂人物板或把选定图标为身份用途不能交付。历史文件和画布未改动。[视觉交接](rules/visual-production.md#导演到视频的视觉交接)
- **同日补充**。导演交给视频的现有自查增核两项。第一项对照用户原话、受影响镜号和实际采用稿正文；第二项对照素材清单、自查和未决项，分别记录稿内已列及画布实挂。沿现有记录处理，只暂停受影响镜段。按新指令只读回放《熬夜急救》，V04 找到采用稿 S06-001 仍写客厅拆刚到的礼盒，V05 找到第 13 条擦除参考已列进稿，仍同时记为已用和待定。旧件字节未变，未核本轮画布。两项由交接人实核，正式采用的结构化检查清单沿用原版。[视觉交接](rules/visual-production.md#导演到视频的视觉交接)
- **局部视频自查**。指定 `--segment-id` 时，输入文件检查覆盖所选段、实际接缝及这些段使用的共用输入。整稿检查覆盖完整稿件依赖。六种合法稿件结构均验证第 4 段缺图可放行第 2 段自查，而第 1、2 或 3 段缺图会拦截。另核相邻组的共用文件、全稿共用文件和独立范围断档。373 项相关本地回归通过。[分段自查回归](../scripts/tests/test_generation_boundaries.py)
- **写词前必查与补图计数（2026-11-22）**。用户确认视觉检查覆盖本轮全部拟写镜号。沿原请求记录四种判断和实际依据，按未覆盖的独立静态状态与用途去重，每个新制目标先从一张开始。视频阶段出现真实连续切点时回查该切点。规则和模型提交模板在[视觉交接](rules/visual-production.md#导演到视频的视觉交接)及[图片提示词模板](../skills/storyboard-director/templates/storyboard-image-template.md)。原回执字段沿用，程序核版本、范围及已登记的依赖，执行者用实际画面核判断依据。
- **历史回放**。《老板娘 AI 酸》抽查 6 镜。走廊 `S01-002/003` 补同版实看依据后通过隔离副本视觉校验，新增 0 张。办公室 `S02-001/003` 的女二睡姿和过道关系、`S02-019/026` 的东段桌位关系共计 2 个缺口，候选仍有偏差。隔离去掉任一母图时对应范围另报资产缺口。《熬夜急救》抽查 6 镜，以已采用 R01 为准。站台归还资产，邻座和群像各有一张仅可待核的共用候选，本次没有可直接启动的新分镜目标。《罗盘剧情》R04 的 `S04-004` 末态与 `S06-001` 入态为同一交握，三条历史图记录的原件字节相同，只需评估一张图，现行图仍缺正式采用依据。以上验证决策与引用范围，实际新图质量未验证。

### 资产精确查询按需读图（2026-11-22）

- **原因**。按资产编号或精确输出查询时，原来会先读取全部资产的图片。局部查图和正式素材绑定因而重复核对与请求无关的图片。
- **改法**。按原有登记和确认规则确定每项资产的当前清单行，再按请求校验图片及确认原件。查整套人物图时仍核全组已登记的最终输出。查单张拒用图时，即使同批另有可用图，该项仍明确标为拒用。旧格式、清单完整性和图片字节核对沿用原合同。新版缺图时不回捡已经被替代的旧输出。[资产查询](../scripts/core/asset_refs.py)
- **验证**。在《老板娘 AI 酸》旧项目只读查询 7 个独立资产输出，逐项只读取指定图片。办公室母图在查询与正式素材绑定入口返回同一图片，均从读 7 张、32.01 MiB 降到读 1 张、4.98 MiB。回归同时核对了同路径换图、明确拒用、旧清单兼容、新版遗漏旧图、单项与混合查询、整套人物图片的完整性。`资产查询回归` · [人物套图回归](../scripts/tests/test_character_output_integration.py)

### 红帧旧任务和成片按节点保护（2026-11-21）

- **背景与原因**。《熬夜急救》曾从含历史任务的节点复制新稿并覆盖其他镜段。本地备份显示，旧任务身份也可能在 `draft` 和 `draftHistory` 中，单看 `videoTask` 和 `outputs` 会漏掉。
- **决定与验证**。视频菜单新建草稿，以持久节点核首次使用身份。整图批量保存前比较旧任务与成片字段，允许移动和改名。两份实际备份中，12 个有历史的节点即使清空输出也被拒当新草稿，14 个空草稿通过。接手时沿准确旧节点查平台结果并写回原交付记录。用户交接附画布和登录入口。现场破坏性写入使用本地快照模拟验证。[红帧操作](../skills/_shared/redframe-operations.md#成批写入和整节点回读)

### 接手时按原生成回执核对成片（2026-11-22）

- **背景与决定**。机场版六段成片有生产回执和文件，交付记录漏记导致接手误判。现行接手入口先用项目登记的目标画布、既有交付范围及原生成回执对账，按准确段号、节点和任务列出待补成片。同段多版分别保留。已登记结果沿原引用去重，未确认、状态冲突或本机文件不可核的范围明确保留，查平台及写回交付仍沿原流程。[接手入口](../skills/_shared/redframe-operations.md#视频画布) · [离线对账](../scripts/reconcile_video_delivery.py)
- **验证**。机场版 R04 交付回执与 7 份旧回执中，V02–V07 的 9 个任务结果逐项匹配归档原件指纹。按部分已登记和重复传入场景回放，准确保留待补项。归档迁移要求给定旧根，缺少映射时原件状态保留未核。另用两份《熬夜急救》备份和一份机场版快照检查画布保护，允许整批移动与改名，拦截删除、清空结果和复制历史。三段草稿离线回归覆盖单会话、末段素材错配和中途写入中断。

### 原片定位与本地抽帧（2026-11-22）

- **背景与决定**。《老板娘 AI 酸》曾广域搜索猜挂载路径，抽帧后又猜文件名导致重抽。现行入口从已登记原片和参考开始，旧盘符沿核实的挂载和现有映射定位。指定本地原片、取证输出目录及时间点后，抽帧命令一次返回帧路径、实际取帧时间和联系表。同一输入只复用经指纹核验的完整结果，缺损保留并另存。用帧定位后沿原有方法连续核对声画。[素材定位](rules/project-layout.md#定位原片与参考素材) · [本地抽帧](../scripts/extract_video_frames.py)
- **验证**。定位测试覆盖两份真实项目的来源登记、旧盘符、重名、缺卷、缺文件、路径越界及仅有网址。两份历史原片均复测非整帧时间与倒序重跑复用，短片回归覆盖变帧率、起始偏移、片尾无帧、变更原片、缺损输出、中断及并发。

### 深度图视频复刻依附现有制作交接（2026-11-22）

- **背景与原因**。用户希望从对标原片抽深度视频，以资产参考重生成整镜，可只换人物、只换场景或人景都换。用户确认只换人物时按对标场景制作参考，配新人物资产生成，保留内容允许合理的外观差异。
- **决定与边界**。项目新增 `depth-guided-recreation` 作为开工路线。深度参考承担结构和动作，确认资产承担人景外观。原片核对结果由既有叙事包、导演包和素材登记消费，沿原审核、资产、视频及画布交付。构图、运镜、动作和切点是结构验收的依据。[Skill 入口](../skills/depth-guided-recreation/SKILL.md)
- **验证与依据**。Skill 结构、知识包、仓库链接及 335 项相关回归通过。用隔离空项目核对 `kickoff.creation.workflow` 与顶层来源登记，既有 `handoff` 正确路由至编导。FFmpeg 实测从合成视频裁出 1 秒竖屏样段，6 帧的相对时间与输入窗一致。Video Depth Anything Small 官方权重下载遇到连接与吞吐问题，临时验证尚未运行推理。真实对标素材和目标画布成片效果待用指定样片验证。
- **阶段记录（2026-11-22）**。办公室 4 秒只换人样片已经使用 Apple Core ML 深度视频、同场景锚点和确认人物图跑通，原片与深度片的 96 帧时间轴一致。用户进一步明确两条线共用编导还原，整稿采用后才选择导演重拍或复刻。当时的产品段仍由导演编排操作及接缝，后由下述分段交接替代。复刻下游沿用同一采用链与适用规范。共用视频校验拦截超过 30 秒的实际生成段，并继续检查平台的真实能力。[开工与选择](rules/project-layout.md#开工确认单) · [共用分段](../skills/voiceover-to-video-script/modules/video-method.md#分段与依据)
- **2026-11-23 导演双入口。** 局部改戏由普通交接派准确段、对白、参考与相邻状态，绑定原任务的回传通过后才解锁该段写词。导演重拍沿用全片入口，复用编导来源投影，导演决定对白落镜和实际拍法。[复刻回传](../skills/depth-guided-recreation/modules/recreation-method.md#局部导演回传)
- **导演重拍启动与协调成本（2026-11-23）。** 导演入口新增的局部回传链接被普通 prepare 递归收为必读，启动包又按文件存在输出复刻指令。改用开工路线判断，显式参考仍可单独冻结。梦雪重拍副本实际 prepare 的本地规范由 29 份降至 28 份。上次主对话第一请求已有 327,281 输入 token，44 次请求平均 351,616；协调取数按[等待与工具回传](rules/execution.md#等待与工具回传)定向读取。
- **2026-11-23 复刻分段写词。** 普通剧情已有同窗深度、固定工序已有实操时，再制作整片导演稿会重复描述参考已经表达的拍法。复刻线以采用编导和按帧分段的参考交视频写词，只有真实改戏段交导演。已有正式视频稿沿对应交付路径续作。开工明确选了深度复刻时，以登记路线为准。[分段入口](../skills/depth-guided-recreation/modules/recreation-method.md#分段交接)
- **2026-11-24 复刻局部写词取源。** 《返场首演》R03 首幕执行者先读了 Markdown 的全篇七段和 25 句，再从源 JSON 读首幕原文和三句对白。普通写词交接改为按本轮段号从当前采用 JSON 和分段计划一次取剧情、对白、外侧接缝和参考。共用剧情段按计划记录的段内事件取用，明确列出缺少独立动作依据的段。用该项目现有源稿只读复核首幕、共用剧情、邻接与产品擦除参考，首幕回包为一段、三句、一处接缝、五项参考。业务项目未写入，模型 token 节省待实际写词回合计量。[按段入口](../skills/depth-guided-recreation/modules/recreation-method.md#按段读取写词输入) · [回归](../scripts/tests/test_recreation_prompt_context.py)
- **产品窗逐镜校验（2026-11-23）。** R06 的深度覆盖旧包装，R07 纠偏时又按生成组撤掉部分无商品镜头。R08 保留产品前后的剧情深度。正式写入同时核产品窗覆盖和上传深度的实际帧界。只有确有缺口的纯剧情窗可用文字承接，并逐窗登记缺少可用深度的原因。[复刻方法](../skills/depth-guided-recreation/modules/recreation-method.md#深度参考职责与排除项)
- **红帧转换接入（2026-11-24）。** 用户把新深度的转换交给红帧画布，取消深度结果和原片的比对及看片检查。产品窗和字幕等源片处理移到转换前，草稿预检沿用输入窗和正文排除项。移除 `subtitle_check` 门禁，旧计划含该字段时也可继续读取。复测用现有项目副本的普通交接命中复刻路线。移除 7 条旧字幕记录后，8 组草稿预检通过，故意跨入产品窗时仍被拦截。线上回归画布用 4 秒测试片完成「深度动作捕捉」，将结果卡接入测试草稿并用原生引用，刷新回读到同一卡和端口。全量回归 3406 项通过，4 项跳过。[红帧转深度](../skills/depth-guided-recreation/references/depth-video.md)
- **2026-11-24 原片产品按归属和本轮决定分流。** 原片为自家产品时先确认是否延续。确认延续时按原视频复刻，包括产品使用和展示。自家产品不延续或原片为非自家产品时，原产品使用和展示退出生成用深度参考，相应镜段按本轮规则写提示词。新深度仍在红帧画布转换。普通复刻交接卡直达此规则。统一提示词约束移除旧商品字样，批量预检继续兼容既有正文。[原片产品分流](../skills/depth-guided-recreation/modules/recreation-method.md#原片产品核对与制作分流)
- **2026-11-25 连续产品段排除。** 自家产品是否延续决定产品段怎么拍。连续产品段整段退出生成用深度参考，包含断续入画之间的遮挡、离画和插镜。在现有分段字段登记整段排除窗，预检拦截覆盖该窗的深度参考。与产品段分开的完整无产品剧情使用深度。[深度参考规则](../skills/depth-guided-recreation/modules/recreation-method.md#深度参考职责与排除项)
- **2026-11-25 复刻提示词版本核对前移。** 普通交接和红帧草稿预检共用采用编导版本检查。缺少或错填 `narrative_sha256` 的提示词回到分段写词处理，校验通过后按正常交稿或局部复用流程继续。《同学聚会》R08 副本跑通缺值、错值及恢复原稿三种情况。[写词入口](../skills/voiceover-to-video-script/SKILL.md)
- **2026-11-25 商品包装按实际镜段绑定。** 普通复刻交接按镜段的 `product` 或 `product-display` 模式核准商品参考。同一编导段拆镜时，未出产品的剧情镜头按自己的深度和外观参考流转。隔离项目用普通 handoff 确认同段正常剧情可写词，实际展示镜头缺包装仍被拦截。
- **2026-11-25 同一轮候选沿用原文件。** 普通编导候选沿用原 JSON、阅读稿、产物 ID 和修订，重新交稿更新绑定字节。明确打回或已确认稿需要正式返修时才另存版本，历史文件沿既有归档位置。隔离项目通过普通交稿与 handoff 核对多次编辑及原参数重试，文件和目录集合不增长；确认拒绝旧字节，工作台发布预留保护送审原件。[稿件生命周期](../skills/_shared/draft-lifecycle.md)
- **接入验证**。508 项相关回归及 43 项子检查通过。隔离项目走完编导前、采用待选、选择两条导演路线与旧交接卡失效，导演启动包记录复刻规则的实际指纹。合成能力为 45 秒时，源稿与交付检查均拒绝 30.01 秒。双路线接入后尚未另开真实业务或提交新的生成任务。

- **选线交接补记（2026-11-23）**。《梦雪车上爆改》采用 R02 后，程序仍显示待选路线，协调方把开工时的对标目标误当成路线决定。用户要求在进入下一步前主动给出选项。现行开工和导航规则明确由协调方在路线待选时询问，收到选择后再启动导演；已明示的选择直接沿用。该项目的路线待选状态已回读，程序门禁未变。

- **首轮业务复盘补记（2026-11-22）**。《老板娘 AI 酸》R08 五段成片可回看，短参考片尾未成片。原节点绑的片尾深度片实际长 1.292 秒。女二已有米白服装人物板且两个剧情草稿回读均有该图，成片仍出现衣装跳变。持碗分镜同时带入全脸覆膜、近空碗和持续托碗姿态，分别与配制到涂抹的起幅及擦除动作冲突。
- **现行修正与核对**。剧情段按发现、离开、到达下一行动处等事件边界定位原片切点。依赖产品使用结果的收尾归入产品流程。深度参考写明保留的结构和应忽略的外观，真实产品参考分清包装、料体与手法。关系图只补固定空间和在场关系。R09 本地核实原片 8.06 秒与 34.14 秒切点，重裁三条剧情深度片并核对解码帧和时间轴。画布及新版成片效果待后续实测。[现行方法](../skills/depth-guided-recreation/modules/recreation-method.md)

- **画布审查与排版补记（2026-11-22）**。复刻方法曾允许提前上画布看提示词，导致本项目六张 R07 纯文本阅读卡与六个 R08 正式视频节点同时留在审阅区。交付只记录草稿顶行对齐和 27 个节点无重叠，现有截图仍可见阅读卡夹杂、素材分散及侧栏裁切。正式 JSON 仅核刷新后的编辑器字段，未覆盖布局。现已将复刻线接回统一入口，直接交配置完成的原生视频节点，在原有交付回执中留存同次刷新的字段核验、全景和正常审阅缩放的局部结论。证据来自本业务的生成前检查、R08 正式回读和画布截图。本轮实际画布保持原样。[画布交付入口](development/review-to-canvas-entry.md)

- **返修片段的桌面与物理状态交接（2026-11-22）**。《老板娘 AI 酸》D2 至 P3 五段连看中，P1 在揭盒前已有白管，搅拌时出现第二把刷。闭盒、碗、刷各有外观参考，缺同台面的静态摆放参考。P2 尾镜碗内有白料且刷头在碗内，P3 首镜碗接近空且刷头在碗外。正文原已交接碗刷和桌位，但遗漏了可见余料和刷的放置状态。以既有视觉补充、导演前后镜和视频起尾态交接补这两类输入。实际提交已正确表达且参考一致的成片偏差保留看片观察。本轮依据为实际串看、提交正文和素材核对，适用规则已更新，规则应用后的新出片效果待验。[桌面关系参考](../skills/storyboard-director/modules/storyboard-method.md#场景关系参考的交付约定) · [产品段状态交接](../skills/voiceover-to-video-script/modules/video-method.md#分段证据与连续性) · [复刻成片核对](../skills/depth-guided-recreation/modules/recreation-method.md#样片核对)

### 视频提示词的时长只记制作参数（2026-11-19）

- **定位**：`video-script-template.md`、`video-method.md`、`generation_boundaries.py`、`canvas_readback.py`、`prompt_body.py`、`validate_shot_durations`、`shot_durations`、`parameters.duration`。
- **背景与原因**：旧模板把逐镜时长同时写进正文和制作参数。正文解析会漏掉带镜头标题的区间，混用写法也可能误拦。样例复现了这两种情况，《罗盘剧情》抽查的 45 段正式正文未发现逐镜秒数区间。
- **决定与边界**：新稿用动作或对白交代切镜，逐镜时长和总时长只记制作参数。采用、分段和画布不解析正文秒数来决定通过与否。保留逐镜合计校验及明确要求在画面上叠加字幕或时间码的检查。恢复正文时间校验会重新维护两套时间。
- **验证与依据**：复查确认旧稿混合区间和对白里的「2–3 秒」可通过，参数加总错误和画面叠加时间码仍被拒绝。定向回归 478 项通过、另有 11 个子测试通过。全仓首轮的两条旧断言 `timeline_gap` / `timeline_end` 在工作树同步切换时仍期待正文秒数拦截，稳定后复跑通过。见[视频模板](../skills/voiceover-to-video-script/templates/video-script-template.md)、[分段检查回归](../scripts/tests/test_generation_boundaries.py)和[画布回归](../scripts/tests/test_workflow_repair_cli.py)。

### 红帧认证与单段采用续作（2026-11-19）

- **定位**：`canvas_readback.py` 的 `realistic_face_slots`、`face_certifications`，`stage_context_cli.py accept-artifact --preflight-json` 的 `candidate_acceptance`、`adoption_completed`，以及 `delivery_files.py` 的 `segment_reconciliation.baseline`。
- **背景与原因**：产品包规则曾强制直传，与真人参考要接认证源卡冲突。原回读只校验槽、连线和字节，缺认证证据也可能通过。联合采用另有两个边界问题，缺自查报告的人审修订可能被误提交，采用已完成后遇预检异常可能丢失回执。跨项目对账时，旧稿相对路径曾按引用方而非登记方解析。
- **决定与边界**：上传前核首个写实人脸槽的真实平台路径，相同画布、模型、参考模式和槽能力下复用路径判断。产品包图片和视频可走真人认证，换原件时重核字节及认证，保存后核源卡、当前输出、原件和原生认证字段。新版在采用事务内同时登记 manifest 和 `project_state`。自主采用须有原自查报告，人审沿原入口。联合入口的单段预检结果可交给纯直传的 `finalize-new`，按同一冻结哈希接续，无需重跑预检。预检失败保留已生效的采用回执。历史旧稿按清单所属项目查准确字节，其退役素材只作历史记录。
- **验证与依据**：本地复核覆盖缺失或错配认证、两种素材、不同项目的相对路径、人审入口隔离和采用完成后的预检错误。相关回归 766 项通过、另有 11 个子测试通过。实际视频认证的原生字段与端口仍以平台采集为准，本轮未运行真实画布生成。见[红帧操作手册](../skills/_shared/redframe-operations.md#既有连线草稿)、[采用文档](development/artifact-adoption.md#单段采用与写前预检)、[采用回归](../scripts/tests/test_agent_artifact_adoption.py)和[依赖回归](../scripts/tests/test_delivery_files.py)。

### 后台等待和资产回执按原任务收口（2026-11-19）

- **定位**：`docs/rules/execution.md` 的「等待与工具回传」、`library_runtime.py`、`stage_context_cli.py handoff --receive-batch`、`asset_batch_receipt.py` 的 `observation_summary` / `receipt_path`。
- **背景与原因**：宿主提前返回触发了反复短查，资产 Web 任务包还过滤掉等待规则。紧凑回执缺实看结论，协调方为了验收又读同一组图和整份结果。
- **决定与边界**：启动包、交接卡和资产 Web 任务包落到同一等待规则。优先使用完成通知或一次有界等待，仍运行时沿原 session 或 cell 续等。资产执行者实看原件并回填原回执，接收方读准确目标、路径、字节依据、问题和最多 240 字的观察摘要，有具体争议或新用途时再定向取图。保留真实异常回查和必要视觉核验。
- **验证与依据**：本地覆盖任务包、交接和 CLI 接收，回传含大文本或图片载荷时仍保持紧凑。正常生产再计无变化查询、重复取图、响应字节、模型响应和未缓存输入。见[等待规则](rules/execution.md#等待与工具回传)和[批次回执测试](../scripts/tests/test_asset_batch_receipt.py)。

### 默认交草稿，有效生成授权沿原任务使用（2026-11-19）

- **定位**：`PROJECT_RULES.md`、`seedance-delivery-package.md` 的「已授权生成的取证」、`redframe_workspace.py` 的 `read_video_submission`、`previous_task_id` / `click_intent_at`、`test_delivery_preflight.py`。
- **背景与原因**：默认草稿停点与执行入口口径冲突，已授权的生成可能被反复询问。提交回执丢失时要另起脚本查任务，容易把旧任务误认成本次结果。测试曾把「真实刷新」写成固定字样，规则换用等义措辞就误报。
- **决定与边界**：无生成授权默认交草稿。已有明确授权可对覆盖的片段各首次提交一次，重提或追加按授权范围处理。结果不明时同会话沿原任务或原节点只读续查，旧任务、无时间锚点或证据不足则保持未知。刷新测试按实际合同核查，未刷新时保留未核范围，仍需核原生引用和持久化。
- **验证与依据**：本地回归覆盖授权边界、丢回执、旧任务和证据不足。现场认证传递、首次提交和漏回执续查随正常生产复测。见[生成合同](../skills/voiceover-to-video-script/references/seedance-delivery-package.md#已授权生成的取证)和[工作区续查测试](../scripts/tests/test_redframe_workspace.py)。

### 对话整稿通过可覆盖已披露的硬字幕（2026-11-19）

- **定位**：`story_sources.py --chat-review --export-markdown`、`review_publication.py`、`review_markdown`、`confirm-script-in-chat`。
- **背景与原因**：《罗盘剧情》编导 R02 已在审阅稿披露 38 条硬字幕及说话人核对范围，旧采用只认开工字段，整稿通过后又要求确认。
- **决定与边界**：直接核准确版本的叙事稿、已披露审阅稿和真实整稿通过回执，下游沿用同版范围。漏列、来源冲突或说话人未定位的条目仍处理。字幕依据保持未听核、未核时码。
- **验证与依据**：实际 R02 的 38 条已只读对齐，本地回归覆盖漏列、正文不符和同版续用。下次整稿通过时查有无无依据的补问。见[对话采用](development/artifact-adoption.md#编导对话确认)和[确认测试](../scripts/tests/test_review_text_cli.py)。

### 编导阅读稿按原故事顺序排段（2026-11-22）

- 《老板娘 AI 酸》R01 的阅读稿在每个原文段落前自动加了 STP 标题。新读稿把原段落连续排在「故事正文」下，人物最终交付说明与结构化技术附录保留。既有网站送审稿、发布回执和对话审阅仍核对该版 JSON 与准确文件字节，兼容已编号版本及 LF、CRLF 写法。历史来源 Markdown 继续沿用原有编号解析。[导出](../scripts/core/story_sources.py) · [审核绑定](../scripts/core/review_publication.py)
- 《老板娘 AI 酸》R01 只读回放确认 11 段正文顺序与字句完全一致，人物资产说明和技术附录逐字节一致，重现的旧编号稿与历史文件逐字节一致。本地测试覆盖新旧稿、两种换行、篡改正文或附录、未披露的对白和原审阅字节变更，368 项回归及 13 项子测试通过。[审核回归](../scripts/tests/test_review_text_cli.py)

### 导演先核连续原片，补图只处理实际缺口（2026-11-19）

- **定位**：`storyboard-planner` 的「关键镜头的原片核对」、`stage_context_cli.py` 的 `_validate_redframe_supplement_targets`、`image_targets` / `supplement_request_paths`、`unchanged_director_edges`。
- **背景与原因**：《罗盘剧情》V05 的鞋画面是连续上摇的起幅，早期只核了开盒和试用附近的画面，漏核同镜运动，固定鞋镜从 R01 一直沿用。补图批次也需要区分可复用、应退回和确有缺口的状态。
- **决定与边界**：保真关键镜先连看起幅、轨迹、落幅、对白指向和下一反应，记录原片时间窗及镜号。先核共用母图的用途，确有独立缺口才补图。正式补图准备只接就绪请求，校验与冻结用同份请求字节，并匹配已采用导演版和准确镜号。真实依赖变化仍触发复核。罗盘当次失效的六张补图均有实际用途镜号改变，保留原判定。
- **验证与依据**：原片约 75.5–81 秒已复核。本地覆盖复用项、错导演版、错镜号、请求漂移和未受影响的下游复用。实际误拆镜、补图次数和同因返工待正常生产复测。见[导演自查](../skills/storyboard-planner/references/专业影视分镜审查门槛.md#关键镜头的原片核对)和[补图入口](../skills/storyboard-director/SKILL.md)。

以上整改的`来源聊天`记录了稳定工作树的全仓复跑。Python 3130 项通过，另有 233 个子测试通过、4 项跳过（可选 ASR、Windows 环境项及两个未配置的私有原片用例）。Node 19 项通过，内置知识包 57 文件校验通过。这是来源聊天的本地验证记录，实际节省和红帧现场行为随下一次正常生产取证。

### 过度防御清理：保留分层证据，减少重复仪式（2026-11-21）

- **定位**：`PROJECT_RULES.md`、`docs/rules/execution.md`、`docs/rules/project-layout.md`、`skills/_shared/knowledge-access.md`、`docs/PROJECT_BLUEPRINT.md`、`docs/production-improvements.md`、`scripts/stage_context_cli.py` 的 `ensure-prepared --mark-read`、`scripts/tests/test_stage_context_cli.py`、`.gitignore`、`skills/storyboard-planner/SKILL.md`、`skills/storyboard-director/SKILL.md`、`docs/development/artifact-adoption.md`、`docs/development/token-budget.md`、`skills/_shared/redframe-operations.md`、`skills/_shared/skill-layers.md`、`skills/asset-image-assistant/modules/asset-method.md`、`skills/asset-image-assistant/SKILL.md`、`docs/development/README.md`、`skills/storyboard-director/modules/storyboard-method.md`、`docs/development/audit-20261121-overdefense.md`。
- **背景与原因**：独立审计 F01–F14 后复核确认：F01 的人工/自主/网站权威与 state/manifest 双索引、F02 的计划/实测/回读、F04 的自主验收报告、F10 的观察 vs 判定，都是分层证据，不是重复；F07 采用后预检因来源状态变化必须重跑。可减项集中在条件化文案、重复段、按需计量、主对话批次例外、恢复输出、阅读登记往返和授权抄写。
- **决定与边界**：保留 F01/F02/F04/F10 与 F07 的现有行为。F05 增加 `ensure-prepared --mark-read --method ...`，一次完成“读后登记 + 产前门禁”，仍要求先实际阅读并保留身份/版本校验；登记先于门禁落盘，门禁失败时保留已登记事实；F06 主对话直做界面批次不另建批次目录，但保留 `image_targets` 冻结与回执（请求带 `image_targets` 时仍校验并冻结；完全省略目标的普通准备路径不由程序区分；批次不得改变已冻结目标）；F08 五项恢复核对保留、输出压到 2–3 行；F09 计量改按需；F03 授权引用 `kickoff` 定位并记录其当前值/哈希、不重复抄写；F11/F12/F14 只改文案、删重复段、清理无用源码快照（删除前已 tar 备份到本机临时目录）；F13 测试按门禁分类留待后续。
- **放弃的方案**：删除分层证据（会混淆人工/自主/网站权威或丢失计划/实测/回读核对）；复用采用前预检（来源未 current 会失败）；按数量大规模删测试。
- **验证与依据**：`test_doc_reference_integrity` 4 passed；`test_stage_context_cli.py` 123 passed（含新增 `--mark-read` 与无批次目录目标冻结用例）；全量 3077 passed、63 failed（环境缺少 Node/ffmpeg、macOS `/private/var` 别名及 3 个私有画布 fixture）、9 skipped、222 subtests passed。审计与复核见[过度防御审计](development/audit-20261121-overdefense.md)。改动在本分支 `cleanup/overdefense-20261121`。

### 准备与画布回读减少重复读取（2026-11-21）

- **背景与原因**。DSH 历史日志中，165 次打开画布和 486 处固定等待来自临时脚本的重复启动。仓库中复现了三处不同问题。`ensure-prepared --mark-read` 会在登记前后重复散列同一原片，并为多个方法逐文件重验整包。画布预检也会重复读取多段引用的同一文件。`verify_saved` 没有把自己的剩余时间传给底层请求。
- **决定与边界**。用现有 `open_workspace` 在同一个独立 Edge 会话里完成一批操作，按持久节点、槽位或真实控件状态等待，整批另开会话做最终回读。单次命令对未变文件复用 SHA-256，方法和模板按组验包，仍逐项核允许路径和冻结字节。读取登记后照常核当前来源及确认依据。画布局部引用仍各自核对修订、授权、用途和原生身份。保存轮询每次传剩余预算，到期停止读取，结果未知时沿原节点的一次只读回查仍可使用。
- **验证与依据**。本机只读同一真实画布，两轮各读三次，逐次重开中位 19.8 秒，批内复用 6.6 秒。五方法资产夹具的合并命令整包检查由 13 次降至 5 次，128 MiB 来源的交替 A/B 中位耗时由 186.3 降至 120.0 毫秒。32 MiB 双段画布夹具的本地回读由 47.4 降至 36.4 毫秒，共享来源摘要由两次降为一次，冻结快照摘要由三次降为一次。模拟每次读取需 10 秒时，设置的 15 秒轮询从 21 秒收回到 15 秒。统一临时目录和本机媒体工具后，相关回归 426 项及 16 项子测试通过。真实草稿批量写入和生成耗时待生产复测。见[阶段准备](../scripts/stage_context_cli.py)、[画布预检](../scripts/canvas_readback.py)、[红帧回读](../scripts/redframe_draft.py)。

### 自动交接异常与同次校验去重（2026-11-22）

- **原因**。资产读取失败后，程序交接继续使用未初始化的资产索引。同次自主修订提交重复核稿，资产影响清单重复扫描，动态知识逐条读取时重复校验整包。
- **决定**。资产读取失败时用空索引继续核对，保留受影响镜号的错误及等待范围。自主修订复用已完成的稿件校验结果，资产影响清单用同一次扫描落盘及输出，动态知识在同次检查里复用已核的内置清单。分别保留采用授权、逐镜范围、源文件版本和墓碑核对。旧 production_plan 链路继续保留。
- **验证**。合成输入复现资产读取失败，并确认有资产依赖的镜号等待、其他镜号可继续。定向检查确认自主修订只核稿一次、多资产扫描同一源文件只解析一次、规则与墓碑共用已验证清单。相关回归 649 项通过、44 个子测试通过、1 项 Windows 环境检查跳过。

### 首次自主采用减少同一报告的重复校验（2026-11-22）

- **原因**。`accept-artifact` 首次采用导演稿时，构建验收指针后立即重验同一报告，事务落盘后底层和命令入口又分别复核。报告正文与指纹分开读取也留下了提交前换字节的时间差。
- **决定**。解析、校验和指纹采用同一次读取的报告字节。提交前继续复核报告及绑定，提交后从磁盘重新读取清单和项目状态，核对验收和准确产物 ID。修订和续作继续执行各自的提交后回读。[报告读取](../scripts/core/agent_acceptance.py) · [首次采用](../scripts/core/artifacts.py)
- **验证**。隔离导演稿完整校验由 5 次降至 3 次，报告读取由 6 次降至 3 次。报告缺失、报告换字节及稿件或上游变更在提交前拦截；报告在落盘后缺失或变化、只落盘清单及未落盘均无法通过回读。离线相关回归 480 项通过。[采用回归](../scripts/tests/test_agent_artifact_adoption.py)

### 编导采用后直接交资产（2026-11-22）

- **原因**。制作路线待选时，程序在派发资产前返回，已采用编导及范围内的资产仍被导演路线挡住。路线切换也会改变资产交接卡和准备范围。
- **决定**。编导沿同一叙事包交人物、场景和道具需求。现有 `handoff` 先派发资产，按需复用并沿既有授权补缺。资产准备只核本阶段依据，导演选路由导演分支处理。导演和分镜读现有确认图，具体缺口按受影响镜号交接。[生产交接](../scripts/core/production_handoff.py) · [阶段准备](../scripts/stage_context_cli.py)
- **验证**。完成整稿采用后，用现有全局和指定资产入口都可在导演路线待选时准备资产。隔离切换复刻路线后，原交接和实读回执可继续用。编导仍为候选时保持阻断，无生图授权时可盘点复用，出图目标仍须授权。

- **残留排查**。同步审核导航、按镜视觉规则、叙事模板和资产清单指南。普通对话按采用的叙事包和逐图确认推进，后续只核本镜确需的图。隔离复现三处程序残留。项目资产网页的「继续项目」仍要求整批导出；无交接卡的资产盘点仍绑定导演及视频稿，同项目先走资产交接时只绑定编导稿；指定分镜交接仍会在已采用视频稿字节变化时提前退出。三处程序入口已按[按项交接与阶段前置](#按项交接与阶段前置2026-11-22)修正。[按镜核对](rules/visual-production.md#导演稿之后的生产顺序)

- **2026-11-24 用户确认与复验**。编导整稿正式采用后当轮派发全部就绪任务，资产与已定拍法并行。路线待选时启动资产，同时给出两个选项。统一采用、导航、执行细则和 Skill 配置表述。用隔离夹具从对话送审、整稿采用走到普通交接，待选、重拍、复刻分别返回 1、2、2 张交接卡，均绑定准确编导版。空白上下文 Agent 从仓库入口复跑三种交接。相关本地回归 121 项通过，平台实图不在本轮验收范围。[普通交接](development/review-to-canvas-entry.md#阶段结束与恢复) · [三种路线的交接回归](../scripts/tests/test_review_text_cli.py)

- **同日明确按镜段等图**。用户确认导演重拍与 1:1 复刻都可与资产制作并行开工。整轮交审沿资产通道处理，制作交接以本镜段实际需要的图片为准。缺图或待确认只暂停依赖它的镜段，其余就绪镜段继续。规则已同步到[项目总规则](../PROJECT_RULES.md#网站审核到画布的统一入口)、[交接导航](development/review-to-canvas-entry.md#阶段结束与恢复)和[视觉细则](rules/visual-production.md#导演稿之后的生产顺序)。

### 单阶段交接只核本步前置（2026-11-22）

- **原因**。指定资产阶段的交接也会解析当前导演稿和视频稿，并扫描历史正式回读。
- **决定**。全局交接继续计算各阶段。指定资产或导演时在自身前置完成后返回。分镜和视频写稿仍核已采用导演、实际资产与视觉证据，有明确镜号时按本轮镜号核查。正式画布交接仍检查回读。
- **验证**。同一隔离项目中，资产交接解析的业务稿件和回读 JSON 从 9 份降到 1 份，跳过导演稿、视频稿和三个历史回读目录的六个文件。隔离检查中，无资产依赖的镜号跳过资产读取，缺资产及导演稿字节变化仍会阻塞。

### 按项交接与阶段前置（2026-11-22）

- **决定**。项目资产接口按当前正式导出的输出交接，核对即时选图、用途、字节和确认依据。普通资产准备默认绑定已采用编导包和本轮声明的素材。指定分镜只核编导、导演、资产和视觉依据。统一交接遇当前视频稿失效，仍给出能继续的分镜，后续视频及画布按自身依据等待。`资产交接` · [资产准备](../scripts/stage_context_cli.py) · [分镜交接](../scripts/core/production_handoff.py)
- **验证**。同一隔离项目两张图只通过一张时，「继续项目」从等待整批变为交接一张。实际分镜交接派发已具备确认图的镜号，缺图镜号继续等待。同一人物两套服装时，只核已导出的输出。资产准备绑定稿件从三份减到一份，三份稿件的只读打开从 20 次减到 4 次。指定分镜省去一次视频稿正文读取、一次字节校验和一次生成段范围校验。已确认图缺失、换图或撤回时，受影响镜号等待。正式视频稿缺挂实际补图时，画布交接仍等待。

### 分镜问题交给原负责阶段（2026-11-22）

- **原因**。程序曾把已明确退回导演的镜号再次派给分镜。已有合用分镜图却在视频稿漏挂时，统一交接也会把它当作缺图，重复派回分镜。
- **决定**。分镜执行者把同版实看和用图结论记入现有请求，协调方按原结论核对覆盖并派发。已登记的上游问题由原上游处理，真实缺图仍派分镜，已采用图漏挂由视频阶段沿原修订入口改稿。稿件与画布保留原有实际素材核验。[视觉交接](rules/visual-production.md#导演到视频的视觉交接) · [程序交接](../scripts/core/production_handoff.py)
- **验证**。隔离项目同一状态连续运行两次，退回导演的镜号误派分镜从两次降到零次，另一镜的真实补图请求仍可派发。分镜图已采用而视频漏挂时，分镜保持完成，视频等待修订，对应画布段暂停。按准确文件和镜号重挂后放行；删除图片、换图或撤销采用后仍拦住依赖镜段。

### 视频写词前复用同次检查的素材摘要（2026-11-22）

- **原因**。同一已确认图片覆盖多个镜号时，写词前的资产就绪、实际选图、登记指纹和图像证据各自读取原图。自主采用分镜图还对同一用途重复验证验收报告。
- **决定**。同一次视觉检查共享文件摘要，按设备、文件身份、大小、修改时间和状态时间辨别变化。每个镜号仍核当前确认、验收、准确输出及用途。自主采用复用本次已验证的报告结果以读取获准镜号，报告指纹与正文来自同一次读取。另起检查重新取证。
- **验证**。同一隔离项目各用两个镜号复用一张图，沿 `generation_boundaries --shot-id` 记录完整文件读取次数。母版从 3 次降到 1 次，人审分镜图从 4 次降到 1 次，自主采用分镜图从 12 次降到 1 次。自主验收报告的完整读取从 8 次降到 2 次。删图、原路径换字节、撤销图片确认或授权、检查途中换图均拦截。人审仅确认第一镜时第二镜仍被拦截。

### 项目资产导出减少原图重复读取（2026-11-22）

- **原因**。同一原图被多个已确认输出复用时，确认依据、备份比较、技术检查和复制各自反复读取原图。
- **决定**。在一次项目导出中按文件当前版本复用流式摘要，按字节及画幅复用技术检查结果。原图、备份和交付副本分别核对，选图确认和已有交付文件仍受原来的字节约束。复制先写入同目录的临时文件并核对内容，再排他安装。重复输出可从已验证的副本取得相同内容。内存仅保存摘要及检查结果，不随整批原图体积增长。
- **验证**。本机合成夹具以两张约 9 和 11 MiB 的 PNG 交付五项输出。首次导出的原图和备份读入从 53 次降到 6 次，重复导出从 38 次降到 2 次。各测三次的中位耗时分别从约 206 降到 81 毫秒、从约 148 降到 28 毫秒。小图夹具的临时复制开销抵消了节省，计时随图片大小和存储环境变化。回归覆盖不同原图的大批量、局部导出、原图替换、目标被改及复制中断后恢复原事务。`资产导出入口` · `导出回归`

### 上传前核对本地素材和正文引用（2026-11-22）

- 《罗盘剧情》R10 V05 当时先建节点、挂产品参考，才因临时脚本比较了不同形状的原生引用而失败。历史回放用归档正文、四个引用槽和实际原生模板复核该故障，修正后的旧转换可运行。现行新草稿入口仍会把错误的素材编号、类型或原生占位符放到浏览器边界，低层图片上传入口也会把后缀正确的空文件或损坏图交给上传动作。`旧复盘`
- 正式新草稿预检按本段有序素材槽核对正文的图片、视频和音频标记，沿用刷新回读的编号方式。有媒体的计划写前也核对原生引用实体类型声明。仅上传作参考、明确不在正文引用的槽可继续使用，合法纯文字稿也可继续。图片素材卡先在本地解码再打开上传控件。实际平台分配的素材身份和连接仍由写后原生回读核对。[视频型预检](../scripts/canvas_readback.py) · [图片素材卡入口](../scripts/core/redframe_image_ui.py)
- 只读回放《熬夜急救》站台、座位区和《老板娘 AI 酸》躺椅、另一张桌的缺图，现行镜号检查已在上游拦住。隔离回放证明缺文件、同路径换图、确认失效及引用编号、类型、顺序错误在模拟浏览器入口前停止；正确素材组合仍能走到该入口。用《老板娘 AI 酸》办公室母图及其空白和截断副本验证素材卡，错误输入均未调用模拟上传，完整原图照常通过。相关离线回归 666 项及 27 个子测试通过，排除 1 项需要打开浏览器的测试。没有重跑旧脚本的页面步骤，也未写回旧任务。[视频回归](../scripts/tests/test_redframe_draft.py) · [图片回归](../scripts/tests/test_redframe_image_ui.py)

### 红帧草稿写前与刷新后分别复用本地文件读取（2026-11-22）

- **原因**。同批草稿复用一张图时，登记、逐槽证据和上游检查会分别读同一文件。源稿遍历、依赖发现、分段能力校验和写前原生模型准备也会重读本地 JSON。
- **决定**。写前共享有文件版本检查的本地 JSON 字节和素材摘要，仍核准确来源、逐槽用途、模型能力和声明指纹。切到保存后的正式比较时重新读取当前本地依据。平台刷新、持久节点检查、批次附件原件读取和逐槽比对仍按原入口执行。
- **验证**。同一离线项目三段共用一张已确认图。五个被计数文件为视频稿、导演稿、编导稿、能力证据和图片。写前完整读取总数 25→5，模拟刷新后的本地正式核验 23→5。缺图及预检后能力记录变更均在打开模拟工作区前拦截。逐槽模拟上传实际读本地字节时，上传中换图、上传后换图或改稿均无法通过正式比较。各成功回放仍执行一次模拟刷新和一次覆盖三槽的批量下载。

### 红帧草稿批量预检和交接误报（2026-11-22）

- **原因**。《老板娘 AI 酸》R05 十段草稿正式回读通过后，项目需求中的 `video_platform_selection.draft_readback` 指向回读报告。依赖检查沿报告展开其历史输入清单，交接把十段重新标成待写。接线前也连续读取同一画布两次，导演修订确认在一次提交内重复校验同一份自查报告。
- **决定**。项目需求中的回读摘要退出制作依赖扫描。交接入口读取实际冻结快照、刷新实采和正式回执核交付。接线写前使用同一份最新画布检查目标、生成记录和连线，保留保存后验证。修订确认复用一次校验所得的报告正文和准确指纹，修订提交重新核依据。首次新建草稿沿现有批量入口预检、写入和真实刷新回读。[依赖检查](../scripts/core/delivery_files.py) · [批量入口](../skills/_shared/redframe-operations.md#成批写入和整节点回读)
- **验证**。R05 原稿和回执在隔离副本离线回放，保留回读摘要时，交接从错误要求重写恢复为十段完成，正文、素材和时长比对无差异。接线写前取图 2→1，写后回读保留。修订确认的完整报告校验 2→1，改动或删除报告仍阻止提交。十段预检合批数据见[制作优化台账](production-improvements.md#复测与回填)。

### 红帧 Playwright 源卡接线和九秒草稿试跑（2026-11-21）

- **背景与原因**。《熬夜急救》的一次试跑使用无人物的测试 PNG。视频面板选中时页面同时有两个「上传」控件，先点空白退出选中状态才走画布原生上传。上传一度回读超时，随后读到原素材卡并续作，实际只上传一张图。
- **决定与边界**。用同一独立 Edge 会话执行原生建草稿、源卡上传、端口拖线、时长轨道和刷新回读。结果未知时沿准确目标找回原节点并验原件。试跑因回读超时重开会话，续作使用原节点。新入口无生成操作。正式交付仍按现有预检和整节点验收。见[红帧操作](../skills/_shared/redframe-operations.md#成批写入和整节点回读)和[草稿适配器](../scripts/redframe_draft.py)。
- **验证与依据**。草稿 `b3aae6e6-4387-42c6-9300-b01833711275` 刷新后原生 `duration` 为 9。素材卡 `ad9e097e-4457-419b-8046-b35d84dde224` 的原件哈希与上传文件一致，原生连线为 `image → in`。草稿无任务 ID 和生成输出。新轨道代码用同一草稿进行了阻断写入的 DOM 拖动验证，再刷新读回实际保存的 9 秒与原参考。
- **续跑实测**。通过阻断「适应视图」的保存请求，复现红帧重算连线绘制坐标。首次快照未落盘。后续用完整快照比对，原 65 个节点相同，原 53 条边只变了 `sourceX`、`sourceY`、`targetX`、`targetY`，ID、源、目标和端口保持一致。9 个生产草稿的 43 个正文原生引用均找到对应入线。第二张测试草稿先出现持久化查询超时，续跑沿原草稿处理。入口拖线前检查端口可命中，保存暂态错误在 35 秒视频回读窗口内继续只读查询原目标。随后复用 `Playwright TEST 02 - 9s`，单个隔离 Edge 完成上传一张新测试图、真实 `image → in` 连接、从 4 秒拖到 9 秒、同页刷新回读。参考原件哈希一致，节点无生成任务及输出。该测试草稿保留两张试验素材卡。相关回归 54 项通过。
- **用户采用与试验清理**。用户确定红帧上传、接线、调时长和刷新回读默认走 Playwright，整批使用同一个独立后台 Edge。按准确节点 ID 清理两张测试草稿、三张测试素材卡和三条试验连线。清理前整图备份，刷新后对照完整快照，保留的 63 个节点和 52 条边全部相同，9 个生产草稿的 43 个原生引用仍能找到对应入线。视频同值复测入口也在原会话内保存后刷新。[红帧批次入口](../skills/_shared/redframe-operations.md#成批写入和整节点回读)

### Three.js 只播放 Blender 同源白模（2026-10-03）

- **背景**：白模已有 Blender 调度和检查能力，但修改后逐帧渲染才能查看，反馈较慢；用户选择“AI 调度，你看预览”。
- **决定**：复用逐镜布置与拍摄准备逻辑，导出烘焙动作 GLB 和逐帧相机世界/投影矩阵，用已有资产网页中的只读 Three.js 预览显示；依赖本地固定 0.180.0（MIT）。
- **为什么**：实际坐姿、骨骼动作、道具覆盖、跟随和变焦共用 Blender 的求值结果，网页拖动时间轴仍与正式拍摄取景一致，且无需每帧渲染。
- **放弃的方案**：不在 Three.js 重建房间或重写动作求解；不加入手工拖动编辑器与第二份调度真源，避免预览与正式结果漂移及维护负担。
- **依据**：当时用户确认的实施计划及 Blender/浏览器隔离验证。原资产网页、Three.js 查看器和 Blender 项目集成均已退役。

### Web 资产资料入口与实际阅读分开（2026-09-12）

- **背景**：资产 Web 在模型读取前执行 ensure-prepared；专业方法绑定后会要求尚未发生的阅读声明，且旧资料包没有包含独立方法全文。隔离复现见第三批实施记录（原记录已佚，2026-11-09 核对）。
- **决定**：沿用现有 library_runtime 作为 Web 受限读取入口，复用项目方法解析与动态选择器，完整送达适用正文后仍以一次模型调用完成写词、自查和修正。普通对话与视觉补充保留原阅读门槛；Web 工作记录只写本次请求目录。
- **为什么**：文件组装能证明资料完整，不能证明模型已读。两类事实分开后，方法可以迁移且保持单一正文，不必为了让程序通过而伪造执行者声明。
- **放弃的方案**：Web 复制一套旧 Skill、跳过全局校验的开关、自动登记 agent 阅读、恢复额外预读模型调用；这些做法分别造成方法分叉、门槛失真或无必要的调用增加。
- **依据**：`library_runtime.py`、`modules/web-input-contract.md`、`test_visual_asset_reading.py` 及配套 Vault 图片资产方法；本轮用户授权第三批架构调整，运行中网页尚未切换。

### Skill 由子 agent 执行，主 agent 持续协调（2026-09-09）

- **当日补充纠正**：用户明确要求打回必须回原生产子 agent，复审回原审核子 agent，包括下游打回上游及确认后另存修订。删除“优先复用”和“不可用自动换空白”的退路：用原标识继续／恢复，确实无法恢复时报告并暂停，未经用户授权不换执行者。空白创建仅用于尚未执行的新阶段首次生产／审核，以及用户明确授权的替换或独立新审；自动生成的包与流程图同步区分首次和返修。

- **背景**：用户多次要求 Skill 使用子 agent；任务 `01a0816c-b625-7973-bdd3-be3fb364a26f` 仍由主 agent 处理生产，交接时又要求用户另建任务。根规则缺少执行分工，蓝图只明确审核委派，启动与交接生成器仍输出含糊的“新生产对话”。主目录未提交修改也不会自动进入其他 worktree。
- **决定**：分工唯一正文放在 `PROJECT_RULES.md`，9 个 Skill 入口引用；生产、审核、已授权维护均由子 agent 执行。主 agent 负责上下文准备、派发、核对回报与用户交付。跨阶段使用原生空白子 agent，用户无需重开侧栏任务。同步本次修改到主目录和链接任务的执行副本时只应用相关差异，保留既有改动。
- **为什么**：执行者和“空白”的含义必须在规则、Skill 与实际生成的包中一致；修了一个工作副本不等于其他任务已读到修复。
- **放弃的方案**：只作口头承诺、只给审核派子 agent、让用户反复新建任务；不添加项目调度引擎或执行回执体系。文件校验不能证明宿主实际派发，运行情况以真实工具调用和回报为准。
- **依据**：本次用户要求；上述任务记录；`docs/rules/execution.md`“Skill 执行分工”与 `scripts/stage_context_cli.py`。
- **现行状态注（2026-11-09）**：本条是 2026-09-09 当时的决定，原文保留。执行分工的现行正文以 [执行分工](rules/execution.md#skill-执行分工) 为准：新一轮创作由全新、专属的生产 agent 执行，图片生产按图片批次委派，独立审核只在用户明确要求时启动；本条"均由子 agent 执行"的概括表述不作为现行分工依据。其中"返修回原执行者、复审回原审核者、无法恢复时报告并暂停"仍与现行正文一致，继续有效。

### D-01 方向定调：个人轻量，只留拍片之路

- **背景**：项目原本叠了不少工程化 / 商业化脚手架：多个 schema、死脚本、`scene_topology` 引擎、29 个冗余测试、空 `references` 硬挂、9 篇治理文档。
- **决定**：定调为"**一个人做 AI 短剧的工具**"，只保留拍片这条路。不为了维护工具本身而加工程性重量（冗余格式合同、大型测试套件、治理审核规范、多 agent 运行时等）；默认选**更轻、更少**的路；已精简掉的东西**不重新引入**，除非它直接挡着你出片。
- **为什么**：这台工具只有你一个用户，你的手感就是标准；工具本身不值得我们投入防回归、可维护、通用这些工程投入。
- **放弃的方案**：做成通用平台 / 框架；补齐被删的 schema 与脚手架；扩成大型测试套件；加治理制度。
- **依据**：[PROJECT_RULES.md](../PROJECT_RULES.md)「方向」段、[PROJECT_BLUEPRINT.md](PROJECT_BLUEPRINT.md) §三/§五；commit `6559f18`、`768e3ca`、`a062f84`。**今后凡是想加工程 / 治理类东西，先回到这一个判断。**

### D-02 单一正文规则 + 薄指针入口

- **背景**：规则曾分散在 `AGENTS.md`、`CLAUDE.md` 正文里，蓝图也重复列过红线，几处同步极易漂移。
- **决定**：`PROJECT_RULES.md` 是**唯一规则正文**；`AGENTS.md` / `CLAUDE.md` 只做**薄指针**指向它；红线详情下沉到 `skills/_shared/`；蓝图不重复红线，只指向 `PROJECT_RULES.md`。
- **为什么**：避免同一规则多处维护导致漂移——多条文档同步是这套流程里最常出错的高频点。
- **放弃的方案**：在各入口各自维护一份规则正文。
- **依据**：commit `1f11fde`（薄指针）、`768e3ca`、`18ffbdc`。

### D-03 archive 引擎已删，历史由 Git 承担，勿引入"archived"状态

- **背景**：曾有 `core/archive.py` + `scene_topology` 引擎 + 一套"已归档 / 已确认"状态；后来把 archive 引擎删了。
- **决定**：archive 引擎删除后，**不再保留 "archived" 状态字段**；任何"历史上某个版本的产物"都交给 **git** 承担，不在运行状态里自造一个"已归档"。状态一律归 `project_state` 管。
- **为什么**：没有归档引擎时，"archived" 就是一个多余的摆设字段；历史版本 git 管得比我们自造的字段更可靠。
- **放弃的方案**：保留 `archived` 字段继续用。
- **依据**：commit `6559f18`（删引擎）、`1f11fde`（清过时 archived 状态）。**以后在旧代码里看到 "archived"，别当缺了什么把它加回来。**

### D-04 删掉的 schema / 脚手架别加回

- **背景**：曾删掉 5 个未被读取的 schema（artifact-manifest / project-state / production-plan-v3.1 / knowledge-rule / review-profile）、13 个空 `references`、`sync-log`、死模板、`visual-benchmarks` 等。
- **决定**：这些**明确不引入**。缺"格式合同"时以 `schemas/` 下现有文件为准，不凭空补新版本。
- **为什么**：它们都是维护工具的重量，不帮出片。
- **放弃的方案**：按通用工程习惯，把常见的 schema / 脚手架当成"缺了就得补"补齐。
- **依据**：[PROJECT_BLUEPRINT.md](PROJECT_BLUEPRINT.md) §五 + commit `6559f18`。
- **现行状态注（2026-11-09）**：本条对 `review-profile` 的"不引入"已被后续实践取代：它后来以"按需审核的最小清单"形式恢复使用（见 [项目蓝图](PROJECT_BLUEPRINT.md) §五，以及 D-09、D-10 中各 Skill `review-profile.json` 的检查项）。本条对其余 schema 与脚手架的"不引入"继续有效。

### D-05 阶段上下文工具只归 `stage_context_cli`

- **背景**：每个生产阶段之间靠"启动包 / 审核包 / 交接 / 校验"传递上下文，这些工具入口分散，容易被绕过。
- **决定**：阶段间只用 `scripts/stage_context_cli.py` 的 `prepare` / `review-pack` / `handoff` / `validate`；不另起炉灶、不让通用插件或通用视频能力接管。
- **为什么**：统一、确定性、可校验，避免每个 AI 各用一套传递方式导致漂移。
- **放弃的方案**：用通用聊天对话或直接拷文件来传上下文。
- **依据**：[PROJECT_RULES.md](../PROJECT_RULES.md)「工作边界」。

### D-06 当前产物增量修正，长期提炼另行维护

- **背景**：边做片子边改、边写知识库，重读大图会撑爆上下文，引发故障链（和 R-05 同一类问题）。
- **决定**：用户已授权的当前候选修正继续执行，同一候选增量复审回原审核对话；已确认产物返工另存版本。非阻塞的工具改造、长期规则提炼在收尾后另行授权维护；上下文过重时再用最小交接转入干净对话。生产 Skill 不顺带写知识库。
- **为什么**：干净上下文里复盘修正才不会污染、才不会带回旧的烂摊子；提炼放在修正之后，教训才准确。
- **放弃的方案**：边跑边修边写知识库。
- **依据**：commit `b01fe9c`、`5258d77`；与 README「三·⑤」一致。

### D-07 产物归属：桌面 = 工作区，知识库 = 只读归档

- **背景**：生产产物存在桌面项目里，拍完之后这些产品 / 文档 / 图归到哪、留几份，规则不明确。
- **决定**：**生产期产物留在桌面项目里**；整片确认后，**整体归档到知识库 `archive/定稿项目/`**，只读保留；以后要改，从知识库拷回桌面做新工作版本，并记录来源归档路径。桌面源目录归档后清掉。
- **为什么**：成品只留一份权威，避免桌面临时版和知识库版双份漂移。
- **放弃的方案**：成品一直留在桌面和知识库各留一份。
- **依据**：commit `ecc491b`、`5258d77`；memory `reference-ownership-lifecycle-rule`。
- **现行状态注（2026-11-09）**：本条"生产期产物留在桌面、成品只留一份权威"的归属方向保留，但**整片归档目前没有受支持的执行入口**：仓库没有整片归档或完整搬运合同，`knowledge-maintainer` 只负责项目知识治理，不负责把项目整体搬入 Vault、同步文件或清理桌面源目录（见 [开发说明·六、整片收尾](development/README.md#六整片收尾) 与 [Skill 配置](../skill-config.md)）。归档流程与目标未经用户另行指定前，不按本条执行搬移或删除桌面源目录；本条只作历史决定与方向记录。阶段内旧稿归档仍按其原有范围执行，不等同于整片归档。

### D-08 测试保持最小充分，使用可用的 pytest 环境

- **背景**：曾有 29 个冗余测试 + 大型套件；本机默认 `python` 是 3.12（无 pytest），pytest 只装在 3.13。
- **决定**：保留小而有效的核心测试，按当前改动风险和未决问题增减，不以历史数量 8 作为上限或验收目标；优先使用已安装 pytest 的 Python 3.13，实际以当前环境核验为准。
- **为什么**：不为防回归而加测试体积（个人工具不值得）；环境差异已经踩过坑，记住用对的解释器。
- **放弃的方案**：扩成完整测试套件；直接用默认 python 3.12 跑。
- **依据**：commit `6559f18`、[README.md](../README.md)「环境」；memory `pytest-lives-in-python313`。

### D-09 提示词语言合规 = 跨 skill 共享红线

- **背景**：给"造物者抛光面膜2.0"写资产母图提示词时混入"影视级、8K"这类**炫技含糊词**。根因两层：一是 asset 方法把"读提示词规范"标成**"涉风险才读"**（作者因此跳过、没读就写）；二是现有的空白/上下文审查里**没有"提示词语言合规"这一条**，漏了也拦不住。
- **决定**：把"凡写提示词必合规范 + 按本 Skill 方法写 + 交付前必审"设为**跨 skill 共享红线**（`skills/_shared/prompt-language.md`，第六类红线），并给会写提示词的 4 个 skill（`asset-image-assistant` / `storyboard-director` / `voiceover-to-video-script` / `blender-previs`）各接三处：**① SKILL.md 读取清单**（五项共享红线→六项，加 `../_shared/prompt-language.md`）、**② 模块方法**（把"读提示词规范"从可选变强制）、**③ review-profile.json 加 `PROMPT-LANG` 检查**；同时立即清掉当前资产提示词里的"影视级/8K"等。
- **为什么**：它天然是**跨所有写提示词步骤的通用红线**——逐 skill 补等于每次漏一个、永远追不齐；接进 review-profile 后审查自动兜底，漏洞才拦得住。这也符合项目既有分层：`_shared/`＝红线（只定不变原则）、`skill/modules/`＝执行方法、`skill/references/`＝专业规范、知识库＝专业正文；红线不规定读哪个文件、怎么写。
- **放弃的方案**：① **"逐 skill 补"**——每出一件事补一处，无法一次到位，且不同 skill 各自维护易漂移；② **"先加 hook 全局强制"**——用 hook 强制"写提示词必读库 + 必审"虽可硬保证，但触发规则难定、易误伤其他文本；当前"共享红线 + 审查兜底"已够，hook 留作**可选增强**，本次不加。
- **依据**：`skills/_shared/prompt-language.md`；2026-09-06_提示词语言合规_执行单（原记录已佚，2026-11-09 核对）；KB 复盘 `wiki/projects/Master-Storyboarding/2026-09-06_提示词语言合规治理复盘.md`；commit（本次改动，见 git status）。

- **现行状态注（2026-11-22）**。视频语言规范要求抽象词落成可观察的声画。基础方法说缺证据时可保留原概括程度，容易让风格备注进入实际提交正文。`PROMPT-LANG` 和 `VIDEO-PROMPT-NOISE` 在正式采用的自查报告里必须列出，但允许填有理由的 `not_applicable`。`submitted_body_issues` 检查非空、已知内部说明和叠字，导演的普通动作及切点仍由写稿人对照正文核实。用现有测试夹具将一段正文替换为「动作自然，画质真实。」、保留镜号并使用模拟自查，首次自主采用和红帧离线写前预检均放行。另用分段入口验证，登记 `required_visuals` 后才会拦住缺少该条具体画面的正文。本轮记录诊断，修复及真实生成效果待验证。[基础方法](../knowledge/runtime/projects/Master-Storyboarding/应用知识/视频提示词/提示词基础方法.md#细化表达不补导演决定) · [自查校验](../scripts/core/agent_acceptance.py) · [正文校验](../scripts/core/prompt_body.py) · [分段校验](../scripts/core/generation_boundaries.py)

- **修正（2026-11-22）**。导演写清拍法后交接，影响实现的未定拍法在视频段的 `blockers` 记录并退回。承接 v4 导演稿的段落用 `director_coverage` 在原稿内定位动作、反应、运镜和切点。写稿自查、正式采用和红帧正式交付核本轮范围的原文和实际提交正文，新采用的语言与去噪两项须通过。正文程序同时筛查已知独立泛词，正常对白和实物字样保持原义。来源和正文片段的语义等同仍由写稿人逐镜核实。历史读取沿原记录。[逐镜对照](../skills/voiceover-to-video-script/modules/video-method.md#导演决定与必保画面) · [正式交付](development/delivery-snapshot-checks.md#必保画面与产品动作参考)
- **离线回放与文件整理**。《熬夜急救》V01 旧正文在正文自查和离线红帧预检中均命中「动作自然连贯」「真人实拍感」。只删词仍缺逐镜对照，按已采用导演 DIR-R01 的 S01-001 至 S01-003 写出正文后 3 镜定位通过，单独删去门边反应或「阿姨」落字切近景均失败。核对历史稿、导演稿及采用文件的前后字节一致。此次验证覆盖文字和本地预检。三层入口恢复了条件产品案例，明确历史 CLI 能力与当前核验的关系，并修正两份必读方法的失效导航。相关 Python 回归 517 项通过，内置知识包 57 个文件校验通过。[三层入口](../skills/voiceover-to-video-script/SKILL.md#三层入口) · [红帧预检回归](../scripts/tests/test_workflow_repair_cli.py)
- **出镜顺序补验（2026-11-22）**。《熬夜急救》V01 的 S01-003 曾把结束近景写在收回目光之前。现有逐镜正文校验在标定实际切走位置时，核本镜动作和反应的正文落点是否在出镜前。入镜、纯触发描述和后期切点分别按导演意图自查。用导演 R01 字节一致的离线样本重跑作者 CLI，修订稿 3 镜通过。上轮原样和沿用相同落点的倒序稿均在 S01-003 拦截。包括红帧预检在内的相关回归 468 项通过。[出镜时序自查](../skills/voiceover-to-video-script/modules/video-method.md#导演决定与必保画面)

- **上游预防补充（2026-11-22）**。旧稿预审发现用户改动、采用稿和候选稿的场景、对白及动作顺序发生漂移，且 R01 的 S06-003、S06-004、S06-009 各登记了多个最低时长。导演采用时复用下游的必保画面校验，视频开写前按所选镜号再核一次。导演交接对照最新用户决定、视听流程、逐镜字段和对白，冲突退回受影响镜段。旧稿只迁移字段时保留历史身份，转入生产须对准确采用稿重新核实际正文。合成回归验证多项必保动作共用一个最低时长能采用，重复时长会在采用前被拦，历史采用稿的冲突只阻塞所选问题镜。定向回归 200 项通过。[导演交接](rules/visual-production.md#导演到视频的视觉交接) · [正文自查](../skills/voiceover-to-video-script/modules/video-method.md#提示词内容合规审查)

### D-10 知识驱动产出设为强制门禁：先 prepare + 命中规范，缺规格即停

- **背景**：给"造物者"系列出资产图时，`asset-image-assistant` 阶段**没先 `prepare`**（当时的 `stage_startup` 还是上一个 skill 的），该阶段没有自己的知识包；而 `knowledge-access.md` 又规定"不扫整个 Vault"，于是**没包可读又不许自己扫 → 无回退 → 只能自由发挥**。加上有些 skill 把"读规范"标成条件性/可选（"涉风险才读"），且各类产出的"必须命中规范"没有写死、可查 → 有的环节查知识库、有的环节自己写。
- **决定**：把"**每阶段必须先 `prepare` 拿到知识包 → 产出前核对命中的规范 → 按适用性核对动态规则与本地规范，缺包自行准备，真实阻塞才暂停**"设为**跨所有生产 skill 的强制流程**：
  1. `stage_context_cli.py` 新增 `ensure-prepared` 产前门禁子命令：校验 `stage_startup.md` 存在、`# 阶段启动包`、`Skill 匹配`、知识包完整；未 prepare / Skill 不符 / 包不完整 → 报错并提示先 prepare。
  2. `skills/_shared/knowledge-access.md` + `PROJECT_RULES.md` 写入共享红线："任何生产 stage 必须先 prepare；未通过 `ensure-prepared` 不得产出。输入齐全时自行准备并重检，重复失败、真实输入缺失或 confirmed 冲突时才暂停。本地规范直接读取，不重复嵌入知识包；程序通过不等于 Agent 已阅读或完成合规审查。"
  3. 每个生产 skill 的 `modules/<方法>.md` 开头加"**本 Skill 产出须命中的规范（缺即停）**"清单，点名该 skill 必须命中的知识库/repo 规范，并把"涉风险才读"换成强制必读。
  4. 会产出图/提示词/分镜的 6 个生产 skill 的 `review-profile.json` 加 `KB-COMPLIANCE` 检查（审查兜底）。
  5. 补上知识可达性缺口：asset-image-assistant 的"色卡统一风格"原是**完全没接线**（无 wiki 规则块、无 repo 载体），下沉为 `references/01-style-master-guide.md` 的"整片色彩统一（色卡工作流）"执行规则并强制读；"图片连续性"由 `MSB-KB-SCIANIM-002`（角色/图片连续性）、`MSB-KB-CONT-002`（空间地图前提）进 stage_startup 知识包，配合强制直读 repo 载体 `../storyboard-director/references/image-continuity-hard-rules.md`（背景母版/多角度规则所在）。
- **为什么**：机制本身存在（`prepare`→`knowledge_selector`→知识包），坏的是"**没把'先 prepare+命中规范'变成强制的、可查的门禁**"。共享红线 + 审查兜底能一次到位，逐 skill 补永远追不齐（同 D-09 教训）；`ensure-prepared` 是确定性校验（不靠 Agent 自觉）；接进 review-profile 后审查自动兜底，漏了也拦得住。
- **放弃的方案**：① "逐 skill 补 + 靠自觉"——每出一件事补一处，无法一次到位、易漂移；② "只靠 hook 全局强制"——触发规则难定、易误伤（同 D-09，hook 留作可选增强，本次不加）；③ "把色卡做成动态 wiki 规则块进 stage_startup 知识包"——需改 Vault + 登记非规则基线哈希，重且易破审计；选择做成 **repo 载体**（`01-style-master-guide.md`）+ 强制读，与图片连续性既有处理一致，够轻、审计绿。
- **依据**：`scripts/stage_context_cli.py`（`ensure-prepared`）、`skills/_shared/knowledge-access.md`、`PROJECT_RULES.md`、各 skill `modules/` + `review-profile.json`、`skills/asset-image-assistant/references/01-style-master-guide.md`；执行单 2026-09-07_知识驱动产出防遗漏_执行单（原记录已佚，2026-11-09 核对）；KB 复盘 `wiki/projects/Master-Storyboarding/2026-09-07_知识驱动产出防遗漏_复盘.md`；commit（本次改动，见 git status）。

### 2026-09-10 提示词候选选择性整合

- 用户确认按实际问题整合遗留 Terra 候选，不整支覆盖现行实现。
- Seedance 提交传入已确认 UTF-8 提示词正文；请求必须提供完整 prompt_brief，整理器不再自动加入内部导演文件回指或无素材依据的白模动作。
- model_voice / model_voice_required 使用显式说话者与逐字对白，不要求声音母版；voice_reference 继续检查声音绑定；post_dub_requested 保持后期配音策略。
- production plan 3.2 增加可选 dialogue_action_overlap_seconds，缺省为 0；各项保留完整时长，仅扣除有导演依据且不超过对白/动作较短时长的重叠。旧计划兼容；时长问题仍沿用 WARN，不宣称机器验证了导演语义。
- 未采用旧候选的随机 preparation_id 阅读机制、强制后期配音段先生成角色语音，以及重新复制知识库写作方法正文等改动。
- 验证：相关 pytest 72 项测试及 2 个子测试通过；两份 JSON schema 有效，旧分解及合法重叠兼容，负重叠被拒绝。提交测试模拟 subprocess，未触发实际生成或扣费。
- 旧候选完整备份及清理记录：C:/Users/LIUYANG/Documents/Master-Storyboarding-worktree-audit-20260910/。

### 隔离运行依赖只能由当前解释器持有（2026-09-21）

- **背景**：仓库同时被两个解释器使用——项目 Python 3.13（测试与确定性工具）和 Codex 内置 Python 3.12（视觉资产库服务）。
  `visual_asset_library.py` 只要发现 `.master-storyboarding/visual-library-deps` 就无条件把它插到 `sys.path` 最前面，
  而这个目录是 3.12 装的（`rpds.cp312-win_amd64.pyd`）。3.13 下 `import jsonschema` 因此被抢到坏副本上：
  一次全量测试从 363 通过变成 97 失败/258 通过，资产 schema 校验统一报"运行结构化合同校验需要 jsonschema"。
  根因不是"目录脏了"，而是**装的人没留痕、用的人不校验**。
- **决定**：新增 `scripts/core/runtime_deps.py` 作为第三方依赖的唯一解析出口：目录带 `stamp.json`（解释器版本、平台、
  依赖清单哈希）且全部匹配才使用；带 stamp 但不匹配一律弃用（绝不试探性加载）；没有 stamp 时才用当前解释器起隔离子进程
  逐个 import 目录里的顶层包，要求解析结果确实落在该目录内。新增 `scripts/install_runtime_deps.py` 作为唯一安装/登记入口：
  一目录只属于一个解释器，已有他人 stamp 时拒绝安装，`--force` 才清空重建；未登记但当前解释器可用的旧目录只补写 stamp、不重装。
  `visual_asset_library` 改为调用 `ensure_runtime_deps()`，不再自己插路径。
- **为什么**：两个解释器共用一个绝对路径时，"可用性"是运行时的属性而不是目录的属性；只有让每次使用都按当前解释器验证，
  才能同时保证 web 服务（3.12 需要隔离依赖）和测试/工具（3.13 不该被 3.12 的二进制污染）。stamp 让常见路径零开销，
  隔离探测兜住未登记的老安装，fail-closed 让错配安静地回落到宿主环境而不是炸在某个无关的 import 上。
- **放弃的方案**：① 直接删掉隔离目录——会让 3.12 的资产库失去依赖；② 只删 rpds 的旧 pyd——下次换解释器再犯；
  ③ 把目录按解释器分开放（`deps/py312`、`deps/py313`）——要迁移已有安装与文档路径，收益小于 stamp 方案；
  ④ 运行时永远优先宿主 site-packages——宿主的 jsonschema 版本不受 `config/requirements.txt` 约束。
- **依据**：`scripts/core/runtime_deps.py`、`scripts/install_runtime_deps.py`、`scripts/visual_asset_library.py`、
  `scripts/tests/test_runtime_deps.py`（含"陈旧副本不得遮蔽宿主包"回归用例与"只有 runtime_deps 能插路径"边界用例）；
  提交见 git log。

### 用户确认范围只有一个判定权威（2026-09-21）

- **背景**：`PROJECT_RULES.md`「逐场创作与确认」规定了机器确认记录的 `scope`/`scope_description` 字段，但代码里
  只在 `artifacts._whole_artifact_receipt()` 内联了六个 id 字段的黑名单，既没有产出入口也没有校验入口；规则和实现各写一套，
  逐段确认只能靠手写 JSON，写错（例如把 `shot_ids` 写成字符串）不会被拦下，反而可能被当成整稿确认。（注：该节现对应 docs/rules/execution.md「逐场创作与全片复核」。）
- **决定**：新增 `scripts/core/confirmation_scope.py` 作为唯一权威：分类（artifact/segment/dialogue/unscoped/legacy-text）、
  写出前严格校验、只读审计三合一；`artifacts` 只做转发；`revision_control.record_scoped_confirmation()` 是逐段/对白确认的
  机器入口，只写记录、不推进变更案状态；`commit_change()` 增加"只有整稿范围确认才能提交"的防线。判定 fail-closed：
  出现任何局部编号字段（哪怕值写错）、非整稿 kind、无法识别的 scope 文本都不算整稿；没有 `scope` 的老记录要按整稿兼容，
  但必须至少带一条确认凭据（`artifact_ids`/`artifact_id`/`approval_ref`/`confirmation_ref`），空对象与事务回执不再被误认可。
- **为什么**：范围是"这次确认覆盖到哪里"的唯一事实，必须一个出口说了算；把产出、校验、审计放在同一模块，规则文本只需指向它，
  再不会出现"规则写了字段、代码不认"的漂移。fail-closed 保证不确定时不会把局部确认升级成整稿凭据。
- **放弃的方案**：① 继续在 `artifacts` 内联黑名单——每加一种范围就要改一处、规则仍无对应实现；② 在 `confirm_candidate` 上
  加 scope 参数——那会把局部确认混进"整稿采用"的提交链，语义错误；③ 增加独立的 scope schema 文件——现有确认记录是项目内
  JSON，没有进入 schema 校验链，多一个文件只会多一处要同步的地方。
- **依据**：`scripts/core/confirmation_scope.py`、`scripts/core/artifacts.py`、`scripts/core/revision_control.py`、
  `scripts/tests/test_confirmation_scope.py`；两个真实项目只读审计：王总饭局 25 条记录 0 结构问题、当前产物 4/4 仍确认；
  顶级财阀 7 条记录 0 结构问题、当前产物 5/5 仍确认。

### 子 Agent 的委派边界写进规则（2026-09-21）

- **背景**：本项目先试过"主 agent 编排 + 生产子 agent + 空白审查子 agent"的多 agent 形态，实际 token 消耗极大且难以优化，改成单 agent 直接执行。审查一份外部架构说明书（单一主 Agent 与确定性执行引擎）后确认：那份文档同样把多 Agent 列为可选扩展，并把"用多个 Agent 代替任务调度器"写成反模式——真正省下成本的是"确定性步骤不再过一遍语言模型"，不是"agent 变少"。
- **决定**：`PROJECT_RULES.md` 的 Skill 执行分工补两条边界：① 只有只读检索整理、隔离组件开发、独立检查三类可派；目标解释、整体创意方向、同一份核心稿并发改写、费用与账户授权、最终验收不得派，子 agent 产物由当前执行者审阅后写入项目真源；② 确定性步骤优先脚本或现有 CLI，不把子 agent 当调度器，出现真实瓶颈才加。（注：该节后已迁至 docs/rules/execution.md「Skill 执行分工」。）
- **为什么**：把"该不该派"变成可核对的清单，以后不必每次重新讨论"要不要派个 agent 审查"；同时把"确定性步骤不套模型"写成规则，保住单 agent 架构已省下的成本。
- **放弃的方案**：① 只保留原来"默认不新建空白审核 agent"一句——没说清哪几类不能派，遇到分叉仍要反复判断；② 照搬外部说明书的 Brief/Treatment/Source/Run 目录结构——职责我们已有对应物（叙事包、产物清单、确认记录、素材清单），搬过来只多一层要同步的文件。
- **依据**：`docs/rules/execution.md`（Skill 执行分工）；外部架构说明书《单一主 Agent 与确定性执行引擎架构》。本次只改规则文本，未改任何执行脚本。
- **现行状态注（2026-11-09）**：背景中"改成单 agent 直接执行"是当时的阶段表述，其后执行分工又有演进（创作轮改由全新、专属的生产 agent 执行、图片生产按批次委派），现行正文以 [执行分工](rules/execution.md#skill-执行分工) 为准。本条决定的委派边界（可派范围与不得委派项、确定性步骤优先脚本/CLI）仍被现行正文继承，继续有效。

### 资产图生成不设额度门禁（2026-09-21）

- **背景**：审查发现 `record_paid_approval`、`paid_action_id` 与 `guard_action(paid_action_id=...)` 全仓没有生产调用方（只剩测试），"授权额度 remaining"写好了没人查。接上它需要把每次资产图生成挂进变更案，而资产网页按现行规则与导演规划并行。
- **决定**：不接。资产图生成的费用门槛继续由"用户在资产网页点授权生成"承担，每步仍落 `authorization` 回执；变更案的 paid_approvals 机制保留不删，只服务将来确实需要预算门禁的项目。代码里就近写明原因，避免下次审查又当成缺陷。
- **为什么**：把并行流程卡成串行，代价大于收益；现行的"人工点授权 + 逐步回执"已经覆盖实际风险。
- **放弃的方案**：① 强制资产生成挂变更案并核对 remaining——打断资产与导演规划的并行；② 删掉 paid_approvals 相关代码——删一个已有测试的机制，日后真要做预算门禁还得重写。
- **依据**：用户 2026-09-21 裁定“不用拦”。
- **现行状态（2026-11-17）**：清理未接入生产的变更案付费额度接口。保留已有记录、变更案冻结检查及各生成入口的实际授权检查。

### 跨入口的状态与来源在共用边界收口（2026-09-22）

- **背景**：架构审查复现了重复确认覆盖、重做回填旧图、候选叙事包冒充当前来源、修订提交与交接格式不一致，以及独立校验入口漏加载依赖。已有局部兼容无法保证不同入口判断一致。
- **决定**：生成结果绑定具体批次；确认入口保护既有采用并复用返工；已确认叙事包、状态 ID 和依赖均走现有共用模块。产品类别只依据明确标记与已确认资产，不根据道具名称猜测。删除已不可达的辅助代码，不为保留死代码重新接线。
- **为什么**：修正事实的来源和写入边界后，下游不必继续补同类分支；保持个人工具的现有结构即可解决问题。
- **放弃的方案**：仅在网页隐藏按钮、查询前删除共享下载目录、逐消费者增加状态类型判断、重装依赖救场、建立新调度框架。
- **依据**：本次用户授权“执行，先不要合并”；范围与验证说明见修复记录（原记录已佚，2026-11-09 核对）。变更保留在独立分支，尚未合并。

### 运行链路使用同一版本、确认与输出依据（2026-10-03）

- **背景**：完整故障序列复现了历史依赖混入当前版本、交付数量清掉制作依赖、上传首次备份先于最终元数据、跨项目请求缺少归属，以及预演只数文件导致错误验收。
- **决定**：复用现有模块收口依赖图、当前选择和原子持久化；确认绑定具体前置版本，归属在操作前核对，渲染与验收共享准确文件计划。已有修复经验证后复用，缺失的历史依据不得按当前状态补造。
- **依据**：用户要求“从底层溯源然后修复，不要打补丁”。具体链路、测试与历史数据边界见运行链路修复记录（原记录已佚，2026-11-09 核对）。
- **声音参考边界**：用户补充“声音的参考是可选项，用户不提，你可以不出现”。声音参考只在用户明确选用时进入读取、核对与交付；默认省略该项，也不要求声音目录。已有换声与范围校验只服务已启用的声音参考。

### JSON 唯一业务源（2026-10-17 历史恢复审计分支）

用户本轮明确取消阶段同义 MD 强制产出。沿现有 JSON 合同保存完整业务内容，阅读文件按需导出，不再串行维护两份同义稿。历史双文件只读兼容、操作说明与用户确认边界保留；不删除历史路径绕过差异，迁移另建修订。

### 编导交稿登记与原片分批取证（2026-11-22）

《梦雪车上爆改》出现稿件可读但交接仍派编导，以及整稿通过后重复确认对白。交稿命令绑定候选、阅读稿字节和对白披露，采用仍核同版真实决定。对话送审允许披露绑定对白证据中记录的原声问题，其他开放问题继续处理。共享盘的连续取材使用分批画面、音轨与可选字幕输出，主协调沿用编导取证。副本结果及时间见[制作优化台账](production-improvements.md#复测与回填)。

### 产品包集中入库与开工选品（2026-11-23）

《梦雪车上爆改》第 4 段漏带包装参考。开工时由用户明确选品或确认无产品。项目锁定准确版本和清单哈希，资产交接直接取已核的包内原件。温泉酸抛光面膜集中到 R13，按视频、图片、使用参考、历史管理，搅拌起泡归产品展示。礼盒覆盖手持和桌面各自的开、闭状态，电商图归历史。已有锁定继续读取原清单。[开工与产品包](rules/project-layout.md#使用已选产品参考包)

### 复刻红帧首次写入与局部返修（2026-11-23）

《梦雪车上爆改》首次交付曾先上传共用深度母片，再分段裁切、放大重传。分段帧窗与尺寸现在于上传前导出和实测。局部改稿从最新图只合并本批草稿字段，原产品卡缺失或变动即停。一次刷新完成目标节点与连线回读，按段有序附件一起算哈希。独立画布副本实测首交 19 个直传槽和 3 张人物卡，返修成功上传 7 槽、原 11 张产品卡均保留，35 个原生引用已核。两轮均未提交视频生成。[操作入口](../skills/_shared/redframe-operations.md#新建直传计划和回读)

### 1:1 复刻打包、人工删留与生成后返修（2026-11-29）

人工删留与旧回执可能冲突，已生成节点原地改词会进入视频编辑模式。交付入口按画布实况对齐节点 ID 与素材字节，按选段从原生引用还原手改正文，新草稿回读成功后切换活跃节点。打包与写入共用因果动作链、目标商品动作、素材职责与对白检查；上脸膜态卡绑定已确认角色大头照和独立源卡认证。离线回归覆盖从打包到写前预检、已生成节点手改正文、素材连线及中断续作。生产画布与生成效果待实测。[复刻一页卡](../skills/depth-guided-recreation/SKILL.md) · [打包回归](../scripts/tests/test_recreation_package.py) · [画布回归](../scripts/tests/test_recreation_canvas_sync.py)

### 人工资产回执与重复动作匹配（2026-11-26）

用户退回的展示需要在下次读取正式素材时立即生效，即使工作台在导出中途退出。交付按原候选和逐项回执排除退回项，保留原图和决定记录。产品动作核对仅在剧情、参考清单和已落盘的匹配结果均吻合时复用，缺失结果仍走原核对入口。

旧回执用同一资产输出、候选 ID 和图片字节识别退回项，有修订或来源时一并核对。撤销引用只作用于这次退回的输出，历史空指针按原退回记录补判。匹配缓存复用前逐项核对已匹配动作和配套图片，项目副本缺失时从登记原件复制并校验，原件无法恢复时记录错误。两处回归均经过实际读取或工作台动作入口。[退回回归](../scripts/tests/test_chat_asset_review.py) · `缓存恢复回归`

#### 正式交付与缓存恢复复核（2026-11-26）

独立复现了旧版逐输出清单丢失回执外层候选 ID、同一回执改用等价路径后退回失效，以及工作台把缓存缺字段误判为上游变更。历史确认统一从同一资产和输出的回执项提取原候选，保留导出候选编号。新退回按目标保存规范化前的原回执引用，读取时解析实际文件及片段，历史空列表沿准确候选、字节及已有修订和来源补判。工作台缓存导出、重新导出及视频现存绑定同样复核，历史原图与意见保留。

上游一致性只比较实际叙事输入。匹配时在现有结果 JSON 记录必要配套素材 ID，保留只用于配套图、未出现在动作引用列表的选择。恢复使用签名对应的项目产品、锁定包及库登记核对原件和副本。一部分旧缓存可由上次落盘的匹配清单和现有登记补齐。依据不足或文件冲突时保留匹配内容，在现有工作台记录和结果 JSON 标记 `error`，下游读不到未就绪的参考。已记录完成但结果文件丢失时同样报错。真正的新匹配仍沿原核对入口。

25 项业务矩阵和 256 项定向主测试通过，另有 31 个内嵌子测试通过。下表的模型适配器与匹配调用均为 0 次，恢复后的有效匹配及配套清单与原结果逐字节一致。测试仅使用隔离项目。`矩阵与计数断言` · `锁定产品包回归`

| 矩阵项 | 最终状态 | 复制次数 | 必要副本核对 |
| --- | --- | --- | --- |
| 14 完整命中 | `done` | 0 | 全部一致 |
| 15 清单缺失、意外为空、确实无需配套 | `done` | 0 | 有依赖时清单恢复齐全，无依赖时为空 |
| 16 清单和包装副本缺失 | `done` | 1 | 仅恢复包装图 |
| 17 清单和原件缺失、补回重试 | `error` → `done` | 0 → 1 | 原件补回后副本齐全 |
| 18 缺一个动作副本 | `done` | 1 | 仅恢复该动作副本 |
| 19 缺一个包装副本 | `done` | 1 | 仅恢复包装图 |
| 20 恢复中途失败、补回重试 | `error` → `done` | 1 → 1 | 首个恢复保留，重试只恢复后来缺失的一份 |
| 21 副本和原件冲突 | `error` | 0 | 冲突两边保留，下游无可用结果 |
| 22 JSON 无效、旧缓存缺依据、产品登记缺失 | `error`，有效依据补回后可 `done` | 0 | 即使副本尚在，缺依据时仍停止下游交接 |
| 23 真实上游变更 | 拒绝复用，读取得到 `stale` | 0 | 原副本保持，旧匹配不交付 |
| 24 恢复后再次命中 | `done` → `done` | 1 → 0 | 全部一致 |
| 25 清单行和副本路径字段缺失 | `done` | 0 | 用权威登记补齐，原匹配稳定 |


#### 编导画面感边界澄清与美妆投放防卡审护栏（2026-11-29）

《贤妻归我》R01 实测暴露两项问题：① 开场 0–15s 抽帧过粗且执行者将编导禁工程参数误读为禁一切空镜、OS 与镜头动势，把原片 5 镜冷暖反差与移焦推近压缩成平铺直叙的心理概括；② 产品植入段出现靶向功效与效果保证措辞，存在短视频投放卡审风险。经多代理核验收敛并由用户确认，保持 `narrative.package` v2.0 零 Schema 改动：在 [编导 Skill](../skills/creative-director/SKILL.md) 与 [story-method](../skills/creative-director/modules/story-method.md) 明确编导须在 `story_paragraphs.text` 写出可见动作链、声画对位（OS/同期声）、空镜意象/冷暖落差、注意力转移及原片关键镜头动势（注明意图，9:16 拍法交导演），固化 0–15s 黄金开场与无台词转场节拍核图要求；在 [导演 Skill](../skills/storyboard-planner/SKILL.md) 与 [复刻方法](../skills/depth-guided-recreation/modules/recreation-method.md) 明确 9:16 工程化承接与复刻帧证据优先边界。

同步在 [产品使用契约](../skills/_shared/product-usage-contract.md)、编导与导演入口建立去强功效靶点、去绝对化效果保证及禁夸张“前黑后白”打光对比的三层防卡审红线（保持已锁哈希的 R15 `PRODUCT_BRIEF.md` 零字节改动），并在 `scripts/core/quality_rules.py` 与 `narrative_package.py submit-chat-review` 增加非阻断 `compliance_warnings` 提醒（自动豁免真实商品品名与已确认 `promotion_copy`）。架构边界、契约往返及全仓 2,308 项测试通过。[编导契约回归](../scripts/tests/test_creative_director_contract.py) · [架构边界回归](../scripts/tests/test_architecture_boundaries.py)

### 《贤妻归我》成片复盘：多景别快切、克制表演与护肤品三段式美肤留白校准（2026-12-01）

- **背景**：《贤妻归我》17 段成片实看暴露四类视听问题：① 长句单镜站桩超过 6.5–15 秒且缺少手部特写、吃瓜反应镜与空镜蒙太奇；② 剧场表演出现「青筋暴起/暴怒咆哮/O型嘴」等夸张词诱发模型五官扭曲；③ 对标场次留长过大且语速过慢导致句间干站拖沓；④ 护肤品 `real_use` 全流程挤在单段 20 秒走马灯且缺少用后好皮肤特写停留。
- **决定**：
  1. 在 [导演 Skill](../skills/storyboard-planner/SKILL.md) 与 [视频 Skill](../skills/voiceover-to-video-script/SKILL.md) 明确 `audio.dialogue` 原生按 `text` 子句跨镜切分规则（`>22` 字拆分 `2～5` 个 `1.8～5.0s` 不同景别短镜，单段 `14–22s` 含 `4～6` 次景别切换），禁用脸谱化咆哮词改用克制手部/眼神微动作支点；对标场次总长校准为 **`+8%～+15%`**、戏剧对白 **`4.7–5.3 字/秒`**。
  2. 在 [产品使用契约](../skills/_shared/product-usage-contract.md) 与 [导演 Skill](../skills/storyboard-planner/SKILL.md) 增补护肤品 `real_use` 三段式高光预算（合计 `48–58s`，每关键质地动作 `3.5–5s` 微距停留，用后好皮肤多角度近景/微距特写 **`≥ 8s`**）。
  3. 在 `scripts/core/quality_rules.py`（L2 纯规则层，零向上导入）升级 `scan_storyboard_pacing_issues` 与 `scan_segment_craft_warnings`：新增单镜 `>6.5s` 单调警告、场次 `≥40` 字无实操 `<3.5 字/秒` 或对标 `>1.25x` 拖沓警告、更新 `<= bm` 建议区间为 `+8%～+15%`，并新增夸张咆哮词检测；扩充 [节奏与工艺门禁测试](../scripts/tests/test_pacing_guardrails.py)。

### 定稿项目派生与同项目画布登记（2026-12-02）

#### 背景与原因

《都在看我》的换角和换景需要保留已采用的源稿、人脸图、线稿及画布，并识别局部返修会影响哪些生成段。

#### 决定与边界

先只读预览，经确认后复制项目并登记来源、版本和影响。用户在同一红帧项目复制画布后，登记新 URL 与独立 JSON 文件名。生成授权和线上清理范围另行确认。

#### 验证与依据

本地通过源树哈希、画布请求替身和真实项目只读预览核对复制边界与补图分类。复制后的人脸认证、URL 定位、文件名及历史节点由首次红帧实测核对。[定稿变体](../skills/finalized-variant/SKILL.md)

红帧实测无复制画布按钮，改用「+」新建空白画布并用 `redframe_variant_canvas.py seed` 剔除历史 MP4 和视频生成节点后写入，已验证 `faceCertification` 保留且新 URL 可按 canvasId 定位。

### 2026-12-02　增量返修与红帧批处理

局部稿件按已采用版本原子升版；跨修订回写按段比较正文、时长、槽位及生成状态，保留七框排版与历史成片。复刻写稿和变体备种暂停 DOM 图片预加载，截图前恢复并刷新。多目标生图在同一会话按原件摘要复用源卡，先提交全部目标，再统一读取结果；独立回执用于续查及下游验收。已有拼板走 `upload-sources` 直传。验证范围为架构门禁、受影响模块单测及 mock 画布。
