---
name: depth-guided-recreation
description: 在对标编导稿采用并选择复刻线后，先核原片商品归属与是否延续的决定，再按原片处理镜段，到红帧画布转深度并直接引用，需改戏时局部交导演。
---

# 深度图视频复刻（一页实操卡 · 首轮拆段与写词用创作档，核验与上画布用轻量快速档）

> **零跳转极速阅读边界**：常规 1:1 复刻只读 `PROJECT_RULES.md`、本页快速路径与产品 `PRODUCT_BRIEF.md`！**严禁预读 `modules/recreation-method.md`（17KB）、`../_shared/redframe-operations.md`（47KB）、`schemas/*.json` 或 `scripts/*.py` 源码**；仅在新建深度图转换或复杂分流排障时按锚点查阅。

对标项目先由编导还原原片剧情、对白与动作。编导整稿采用且本轮选定复刻线后进入此入口。1:1 指尽量对齐原镜头顺序、切点、构图、运镜、走位与动作节拍。

## 三层读取

1. **第 1 层直做（必读）**：[项目规则](../../PROJECT_RULES.md) + 本页标准 CLI 快速路径 + `asset_stage_cli.py outline` 返回的 `PRODUCT_BRIEF.md` 及本轮原片/目标资产。
2. **第 2 层按需备查（正常流程不预读）**：涉及特殊产品分流或报错时才按锚点查[复刻执行方法](modules/recreation-method.md)与[共用三层规范](../_shared/skill-layers.md)；需要新做红帧转深度时才查[红帧转深度](references/depth-video.md)；严禁在主对话直接读取超过 2 张截帧/画布截图（看图一律派独立子代理且单次 ≤6 张）。
3. **第 3 层逐镜依据**：本轮原片与截帧；输入变化时只重做受影响镜段。

## 执行

1. **全链路体检与资产核对**：
   - 接手项目先跑：`.venv/bin/python scripts/stage_context_cli.py doctor --project "<项目>"`（一眼看清复刻分段、提示词、分组稿、画布回执与缺口，不扫历史目录、不翻源码）。
   - 盘点已确认资产与磁盘现图：`PYTHONPATH=scripts .venv/bin/python scripts/asset_stage_cli.py outline --project "<项目>"`。
2. **连续剧情拆段与深度/产品分流**：
   - 从已采用编导稿划连续剧情段（`01_原始资料/复刻分段.json`），超 30 秒优先选换场、收句或动作结束处；需核复杂产品分流时按需查[原片产品核对与制作分流](modules/recreation-method.md#原片产品核对与制作分流)与[参考职责与排除项](modules/recreation-method.md#深度参考职责与排除项)。
3. **提取分段写词输入并生成分组稿**：
   - 按段提取源文、对白、接缝与参考：`.venv/bin/python scripts/stage_context_cli.py recreation-prompt-input --project "<项目>" --segment-id SEG-01`（多段可重复传 `--segment-id`；复杂交接排障才查[分段交接](modules/recreation-method.md#分段交接)）。
   - 汇总落盘 `06_视频/复刻视频提示词.json` 与 `06_视频/红帧分组稿_1比1.json`（每回合最多写 1–2 段；确实改变人物互动才局部交导演）。
4. **一键写入红帧复刻草稿、等缩略图查重叠并自动拍三张验收图**（严禁手写临时 Playwright 脚本，未经明确授权绝不点击付费生成视频）：
   - 写前干跑预检：`.venv/bin/python scripts/redframe_draft.py write-recreation --project "<项目>" --groups 06_视频/红帧分组稿_1比1.json --preflight`
   - 正式写入草稿并出三张验收截图：`.venv/bin/python scripts/redframe_draft.py write-recreation --project "<项目>" --groups 06_视频/红帧分组稿_1比1.json`（局部返修加 `--append-revision --changed-only`）
   - 对已写入画布只读复验零重叠并补拍三张图：`.venv/bin/python scripts/redframe_draft.py write-recreation --project "<项目>" --verify-only`
