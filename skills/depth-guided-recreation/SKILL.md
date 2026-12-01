---
name: depth-guided-recreation
description: 在对标编导稿采用并选择复刻线后，先核原片商品归属与是否延续的决定，再按原片处理镜段，到红帧画布转深度并直接引用，需改戏时局部交导演。
---

# 深度图视频复刻（一页实操卡 · 首轮拆段与写词用创作档，核验与上画布用轻量快速档）

> **零跳转极速阅读边界**：常规 1:1 复刻只读 `PROJECT_RULES.md`、本页快速路径与产品 `PRODUCT_BRIEF.md`！**严禁预读 `modules/recreation-method.md`（17KB）、`../_shared/redframe-operations.md`（47KB）、`schemas/*.json` 或 `scripts/*.py` 源码**；仅在新建深度图转换或复杂分流排障时按锚点查阅。

对标项目先由编导还原原片剧情、对白与动作。编导整稿采用且本轮选定复刻线后进入此入口。1:1 指尽量对齐原镜头顺序、切点、构图、运镜、走位与动作节拍。

## 三层读取

1. **第 1 层直做（必读）**：[项目规则](../../PROJECT_RULES.md) + 本页标准 CLI 快速路径 + `recreation_package.py outline` 返回的 `PRODUCT_BRIEF.md` 及本轮原片/目标资产。
2. **第 2 层按需备查（正常流程不预读）**：涉及特殊产品分流或报错时才按锚点查[复刻执行方法](modules/recreation-method.md)与[共用三层规范](../_shared/skill-layers.md)；需要新做红帧转深度时才查[红帧转深度](references/depth-video.md)；严禁在主对话直接读取超过 2 张截帧/画布截图（看图一律派独立子代理且单次 ≤6 张）。
3. **第 3 层逐镜依据**：本轮原片与截帧；输入变化时只重做受影响镜段。

## 执行

1. **全链路体检与资产核对**：
   - 接手项目先跑：`.venv/bin/python scripts/stage_context_cli.py doctor --project "<项目>"`（一眼看清复刻分段、提示词、分组稿、画布回执与缺口，不扫历史目录、不翻源码）。
   - 盘点已确认资产与磁盘现图：`PYTHONPATH=scripts .venv/bin/python scripts/asset_stage_cli.py outline --project "<项目>"`。
2. **连续剧情拆段与深度/产品分流**：
   - 从已采用编导稿划连续剧情段（`01_原始资料/复刻分段.json`），超 30 秒优先选换场、收句或动作结束处；需核复杂产品分流时按需查[原片产品核对与制作分流](modules/recreation-method.md#原片产品核对与制作分流)与[参考职责与排除项](modules/recreation-method.md#深度参考职责与排除项)。
   - 每段先登记原片因果动作链 `causal_action_chain`，如 `[{"action":"她举起喷瓶","observer":"同桌","dialogue_ids":["DLG-03"]}]`。无对白填 `[]`。产品使用段把目标商品的真实动作写入 `target_product_action` 和正文，`motion` 绑定所选产品的实操；换品类时重写操作，保留目击和对白的因果关系。
   - 产品使用、展示段标明 `face_application`。上脸时将角色大头照生成的专属膜态卡列入 `appearance` 并用 `face_state_ref` 指向它。该卡绑定已确认输出及 `headshot_output_id/headshot_sha256`（独立 AST 另填 `headshot_asset_id`），先建独立素材卡、完成本图人脸认证再接线。场景母图登记 `scene_review` 中的 `framing: 广角全景`、具体生活痕迹 `living_detail` 和符合生活常识的台面摆放 `product_placement`（无产品写明）。
3. **逐段写词并打包**（以下子命令均传 `--project "<项目>"`）：
   - `.venv/bin/python scripts/recreation_package.py outline` 取必读与当前进度，`sync-plan` 对齐分段的编导与素材指纹。用 `stage_context_cli.py recreation-prompt-input --project "<项目>" --segment-id SEG-01` 取本段原文、对白及接缝。
   - 每回合写 1–2 段 `{"id":"SEG-01","prompt":"…"}`，正文首行固定为 `### 素材职责`，逐项用 `@参考名` 交代用途。用 `recreation_package.py put-prompt --input <JSON>` 落盘；齐稿后 `build-groups` 校验并输出 `06_视频/红帧分组稿_1比1.json`。已绑定画布的分组稿换版时用 `--output <新版路径>`。
4. **画布交付（自动校验并同步 `完成状况/内容概括/品类` 画布标题，如 `进行中/都在看我/碳酸`）**：`.venv/bin/python scripts/redframe_draft.py write-recreation --project "<项目>" --groups 06_视频/红帧分组稿_1比1.json`。加 `--preflight` 仅查本地（未登记 `canvas.canvas_title` 时先跑 `stage_context_cli.py set-canvas --canvas-title` 补齐；结案定稿跑 `redframe_draft.py rename-canvas --project "<项目>" --completion-status 定稿`），正式写入后刷新核对与截图；`--verify-only` 可单独复验。普通分组换版用 `--append-revision --changed-only`。
   - 网页人工删留后用 `write-recreation --project "<项目>" --sync-canvas` 对齐活跃回执。唯一对应节点自动认领；有多个同名候选时按提示明确删留。同步后如需补建缺段，再执行普通写入。
   - 已生成节点返修用 `write-recreation --project "<项目>" --rebuild-segment SEG-01,SEG-03 --use-canvas-prompt`。先回读手改正文和原生引用，再于旁侧新建、重接并回读，旧视频保留。合组内段号重建所在整张草稿。严禁原地重跑、手写浏览器脚本、把真人实拍图直传视频节点绕过认证；未经授权不点视频生成。
