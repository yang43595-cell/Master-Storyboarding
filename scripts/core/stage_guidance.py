"""Minimal stage & product cheat-sheet emitted by progressive stage CLIs (zero doc-chain bloat)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .character_layout import character_layout_references
from .product_reference_pack import resolve_product_pack
from .project_kickoff import load_kickoff

ROOT = Path(__file__).resolve().parents[2]

_STAGE_CORE_DOCS: dict[str, list[str]] = {
    "creative-director": ["PROJECT_RULES.md", "skills/creative-director/SKILL.md"],
    "asset-image-assistant": ["PROJECT_RULES.md", "skills/asset-image-assistant/SKILL.md"],
    "storyboard-planner": ["PROJECT_RULES.md", "skills/storyboard-planner/SKILL.md"],
    "storyboard-director": ["PROJECT_RULES.md", "skills/storyboard-director/SKILL.md"],
    "voiceover-to-video-script": ["PROJECT_RULES.md", "skills/voiceover-to-video-script/SKILL.md"],
}

_STAGE_REMINDERS: dict[str, list[str]] = {
    "creative-director": [
        "零跳转直做：读完 core_docs 与 product_docs 即刻动笔，严禁预读底部备查链接、schemas/*.json 或 scripts/*.py",
        "多图带题核图：01_原始资料截图 >6 张时禁在写稿主上下文连读大图，先读纯文字列《定向核图考卷》派只读子代理（每批 ≤6 张）回文字结论，仅抽检 1～2 张疑点原图",
        "防断连硬红线：每回合只写 1–2 个段落 JSON（≤100 行）并立即调用 narrative_package.py put-paragraph 落盘",
    ],
    "asset-image-assistant": [
        "零跳转直做：纯复用与本地 1×4 拼版只读 core_docs + product_docs，严禁预读 redframe-operations.md、分类长指南或源码",
        "实看候选原图（单批 ≤6 张，核五官服饰与商品包装）后，直接用 asset_stage_cli.py stage-and-show 与 confirm-round 收口",
    ],
    "storyboard-planner": [
        "零跳转直做：SKILL.md 已内嵌完整 5.0 字段模板，读完 core_docs + product_docs 即刻拆镜，严禁预读 shot-planning.md 或产品媒体原件",
        "防断连硬红线：每回合最多写 1 场 ≤3 镜（>3 镜用 append-shots）；升级旧稿只用 show-scene 按场读取旧镜",
    ],
    "storyboard-director": [
        "看图减负：上游已确认通过且用途未变的常规 AST 母版直接登记 reuse_existing，不重复全量重看；仅对新补图或存疑状态图 read_file 原尺寸实看（单代理 ≤6 张）",
        "秒级落盘：统一用 visual_stage_cli.py batch-save-checks 与 batch-register-supplements --auto-accept，严禁预读其他长文档或源码",
    ],
    "voiceover-to-video-script": [
        "按 recommended_segments 或 plan-acts 跨顺承短场合段：4–30 秒，文戏约 25 秒、密集实操约 16 秒；时间省略或互斥状态须切开",
        "零跳转直做：原创 v2.0 线只按 SKILL.md 顶部五步快速路径 + product_docs 执行，严禁预读 video-method.md（46KB）等旧版长手册",
        "每回合最多写 1–2 个生成段；按 SKILL.md 无时间戳 Seedance 2.5 五段式模板（[格式与风格]/[素材分工]/[分镜正文]/[声音]/[约束]）精简直出：所有 @图片k/@视频k 只在 [素材分工] 唯一出现一次，[分镜正文] 严禁重复 @ 防白底污染，必保句单次直出不双写；write-creative 自动完成等缩略图、查重叠与三张验收截图",
    ],
}


def build_stage_guidance(project: Path, skill: str) -> dict[str, Any]:
    project = Path(project).resolve()
    core_docs = list(_STAGE_CORE_DOCS.get(skill, ["PROJECT_RULES.md", f"skills/{skill}/SKILL.md"]))
    reminders = list(_STAGE_REMINDERS.get(skill, []))
    product_docs: list[str] = []
    on_demand_docs: dict[str, str] = {}

    kickoff = load_kickoff(project) or {}
    product_cfg = kickoff.get("product") if isinstance(kickoff.get("product"), dict) else {}
    pack = resolve_product_pack(product_cfg) if product_cfg else None

    if skill in {"asset-image-assistant", "storyboard-director"}:
        on_demand_docs["only_when_generating_new_images_on_redframe"] = "skills/_shared/redframe-operations.md"

    if pack:
        pname = str(pack.get("product_name") or "")
        pusage = str(pack.get("usage") or product_cfg.get("product_usage") or "")
        for ref in pack.get("references") or []:
            p = Path(str(ref.get("path") or ""))
            if ref.get("role") == "brief" and p.is_file():
                rel_str = (
                    p.resolve().relative_to(ROOT.resolve()).as_posix()
                    if p.resolve().is_relative_to(ROOT.resolve())
                    else str(p)
                )
                if rel_str not in product_docs:
                    product_docs.append(rel_str)
        brand_prefix = pname[:3] if len(pname) >= 3 else pname
        entities_root = ROOT / "knowledge/runtime/wiki/entities/products"
        if brand_prefix and entities_root.is_dir() and skill in {"asset-image-assistant", "storyboard-director"}:
            for folder in sorted(entities_root.iterdir()):
                if folder.is_dir() and (brand_prefix in folder.name or folder.name in pname):
                    for md in sorted(folder.rglob("*生图模板*.md")):
                        on_demand_docs["only_when_generating_product_face_effect_image"] = md.relative_to(ROOT).as_posix()
        action_count = sum(1 for r in (pack.get("references") or []) if r.get("role") in {"action", "technique"})
        reminders.append(
            f"已绑定产品《{pname}》（模式：{pusage or 'default'}，可用动作参考 {action_count} 条）：只读 product_docs 中的 PRODUCT_BRIEF.md，on_demand_docs 没触发对应生图动作时一律不读！"
        )

    out: dict[str, Any] = {
        "stage_skill": skill,
        "core_docs": core_docs,
        "method_docs": [],
        "product_docs": product_docs,
        "on_demand_docs": on_demand_docs,
        "key_reminders": reminders,
    }
    if skill == "asset-image-assistant":
        layouts = character_layout_references()
        if layouts:
            out["character_layout_templates"] = layouts
    return out
