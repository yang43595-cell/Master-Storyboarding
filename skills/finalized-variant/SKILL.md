---
name: finalized-variant
description: 从已定稿项目派生换角色、服装、场景、道具或微调台词与景别的副本，在同一红帧项目登记独立画布文件。
---

# 定稿变体

按[共用三层规范](../_shared/skill-layers.md)执行。输入为源项目、变更清单及目标画布文件名，输出为影响报告、项目副本和副本内的变体登记。

## 执行顺序

1. 在源项目以外按 [mapping 模板](templates/variant-mapping.json) 写明替换方向、台词 ID 和调整景别的镜头 ID。
2. 运行只读预览，按[影响核对方法](modules/variant-method.md)汇报需重做、需复核和可复用的范围。
3. 请用户确认本次变体名称、范围与副本位置。
4. 移除下例中的 `--preview` 创建副本。将后续阶段的项目路径指向副本。
5. 在红帧同一项目的画布下拉框点「+」新增空白画布，记录文件名、新 URL 和 canvasId。
6. 在副本运行 `set-canvas` 登记新 URL 和实际文件名，再运行 `seed` 写入裁剪图，可先加 `--dry-run` 核对统计。
7. 协调方按 `impact_at_fork.ordered_stage_hints` 安排现有制作阶段，完成后写入目标画布。

```sh
.venv/bin/python scripts/stage_context_cli.py fork-variant --source "$source" --mapping "$mapping" --dest "$dest" --preview
.venv/bin/python scripts/stage_context_cli.py fork-variant --source "$source" --mapping "$mapping" --dest "$dest"
.venv/bin/python scripts/stage_context_cli.py set-canvas --project "$dest" --target-url "$new_url" --canvas-file "画布2.json"
.venv/bin/python scripts/redframe_variant_canvas.py seed --project "$dest"
```

严禁修改源项目或源画布（通常为画布1）。生成图片、视频须另有覆盖本批内容的用户授权。

备种、补图、局部改段、上画布与截图验收均属流程执行档；支持指定模型的宿主必须显式传 `Model="flash"`。局部改段优先用对应稿件 CLI 的 `patch-revision` 升版，再运行 `redframe_draft.py write-creative --segments <段号>`。多张图用 `python -m scripts.redframe_image_revision batch-create --project "<项目>" --requests 请求1.json 请求2.json --apply`，同一会话先提交全部目标再统一回收。每项目标指定 `output_path`，可用 `receipt` 指定独立回执。已有本地图用同一入口的 `upload-sources --project "<项目>" --requests 请求.json --apply`，每项以 `target`、`output_path` 指定本地原图，可声明 `requires_face_certification`。严禁手写临时 Playwright 脚本。
