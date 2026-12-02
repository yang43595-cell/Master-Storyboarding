"""Tests for rough-line storyboard face-cert exemption, media preload guard, and craft warnings."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from scripts import video_prompt_package as vpp
from scripts.core.quality_rules import is_featureless_layout_material, scan_segment_craft_warnings
from scripts.core.redframe_draft_ui import open_workspace


def test_featureless_layout_material_detection_and_resolution(tmp_path: Path) -> None:
    sb_img = tmp_path / "05_分镜" / "SUP-SB01_粗线稿故事板.jpg"
    face_img = tmp_path / "05_分镜" / "SUP-01_女三_上脸膜态.png"
    sb_img.parent.mkdir(parents=True, exist_ok=True)
    sb_img.write_bytes(b"rough-line-bytes")
    face_img.write_bytes(b"photoreal-face-bytes")

    assert is_featureless_layout_material({"role": "layout", "roles": ["layout"], "path": "05_分镜/x.png"})
    assert is_featureless_layout_material({"role": "state_reference", "artifact_id": "SUP-SB04-R02", "path": "05_分镜/a.jpg"})
    assert is_featureless_layout_material({"role": "state_reference", "path": "05_分镜/SB01_粗线稿.png"})
    assert not is_featureless_layout_material({"role": "state_reference", "artifact_id": "SUP-01-R03", "path": "05_分镜/SUP-01_女三_上脸膜态.png"})

    ctx = {
        "project": tmp_path,
        "ready_assets": {},
        "supplements": {
            "SUP-SB01": {
                "artifact_id": "SUP-SB01",
                "revision": "R01",
                "path_or_url": "05_分镜/SUP-SB01_粗线稿故事板.jpg",
                "quality_evidence": {
                    "source_shot_ids": ["S01-001"],
                    "uses": [{"source_shot_ids": ["S01-001"], "roles": ["layout"], "entity_ids": ["AST-01"]}],
                },
            },
            "SUP-01": {
                "artifact_id": "SUP-01",
                "revision": "R01",
                "path_or_url": "05_分镜/SUP-01_女三_上脸膜态.png",
                "quality_evidence": {
                    "source_shot_ids": ["S01-001"],
                    "uses": [{"source_shot_ids": ["S01-001"], "roles": ["state_reference"], "entity_ids": ["AST-04"]}],
                },
            },
        },
        "product_pack": None,
        "real_product_asset_id": "AST-09",
    }
    mats, _ = vpp._resolve_materials(ctx, [{"ref": "SUP-SB01"}, {"ref": "SUP-01"}], ["S01-001"])
    assert mats[0]["requires_face_certification"] is False
    assert mats[1]["requires_face_certification"] is True


def test_open_workspace_aborts_only_historical_get_media_preload() -> None:
    handlers = []

    class FakePage:
        def route(self, pattern, handler):
            handlers.append((pattern, handler))

        def goto(self, url, **kwargs):
            self.url = url

    @contextmanager
    def fake_browser(**kwargs):
        yield SimpleNamespace(new_page=lambda: FakePage())

    url = "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=1"
    with open_workspace(fake_browser, url, "newProject123") as ws:
        # Calling block_media_preloads again on the same page is idempotent
        from scripts.core.redframe_workspace import block_media_preloads
        block_media_preloads(ws.page)

    assert len(handlers) == 1
    _, handler = handlers[0]

    def run_route(method: str, resource_type: str, url: str) -> str:
        outcome = []
        req = SimpleNamespace(method=method, resource_type=resource_type, url=url)
        route = SimpleNamespace(
            request=req,
            abort=lambda: outcome.append("aborted"),
            continue_=lambda: outcome.append("continued"),
        )
        handler(route)
        return outcome[0]

    assert run_route("GET", "media", "https://example.test/assets/node1/video.mp4") == "aborted"
    assert run_route("GET", "fetch", "https://example.test/api/workspaces/files/read?path=a.mp4") == "continued"
    assert run_route("PUT", "fetch", "https://example.test/api/workspaces/files/write?path=a.mp4") == "continued"
    assert run_route("GET", "image", "https://example.test/assets/node1/card.png") == "continued"


def test_template_video_rows_reserve_generated_portrait_height_and_skip_empty_image_wait() -> None:
    from scripts.core import redframe_creative as rc
    from scripts.core.redframe_workspace import _image_output_path

    graph = {
        "nodes": [
            {"id": f"d{i}", "type": "remote-videoGenerationNode", "data": {"label": f"SEG-0{i}", "ratio": "9:16"}}
            for i in range(1, 9)
        ] + [
            {"id": "img_ready", "type": "remote-imageGenerationNode", "data": {
                "label": "HEAD-OK",
                "outputs": {"image": {"value": {"url": "assets/img_ready/out.png"}}},
            }},
            {"id": "img_empty", "type": "remote-imageGenerationNode", "data": {"label": "HEAD-EMPTY", "outputs": {}}},
        ],
        "edges": [],
    }
    pos, managed = rc._layout_five_zones(
        graph,
        char_ids=[],
        scene_ids=[],
        prop_image_ids=[],
        action_video_ids=[],
        storyboard_ids=[],
        draft_ids=[f"d{i}" for i in range(1, 9)],
    )
    # 8 drafts -> 4 columns x 2 rows; Row 2 must clear generated 9:16 height (466px) with positive gap
    assert pos["d5"][1] - pos["d1"][1] >= 480.0 + 78.0
    obs = {n["id"]: n for n in graph["nodes"]}
    wait_ids = {
        nid for nid in obs
        if obs[nid]["type"] in {"remote-imageNode", "remote-imageGenerationNode"} and _image_output_path(obs[nid])
    }
    assert wait_ids == {"img_ready"}


def test_scan_segment_craft_warnings_catches_five_postmortem_traps() -> None:
    flawed_prompt = (
        "[格式与风格]\n9:16 竖屏，9秒，无 BGM。\n\n"
        "[素材分工]\n@图片1 为故事板。\n\n"
        "[分镜正文]\n女一将珍珠白云朵泡沫薄膜薄涂上脸。右手拿起白色湿洁面巾贴合单侧脸颊向外轻柔擦净。"
        "女一内心独白轻声自语：“不枉费早起化妆。”\n\n"
        "[声音]\n<擦拭轻响>，无 BGM。\n"
    )
    warnings = scan_segment_craft_warnings(
        flawed_prompt,
        product_id="creator-polishing-mask-2",
        source_audio=[{"shot_id": "S04-001", "dialogue": []}],
        materials=[{"role": "layout", "path": "05_分镜/SB-04_粗线稿.jpg"}],
        segment_id="SEG-04",
    )
    joined = "\n".join(warnings)
    assert "泡沫薄膜" in joined
    assert "湿巾擦除验效动作" in joined
    assert "内心独白（OS）" in joined
    assert "无对白默剧段" in joined
    assert "粗线稿/构图故事板" in joined

    clean_prompt = (
        "[格式与风格]\n9:16 竖屏，9秒，无 BGM。\n\n"
        "[素材分工]\n@图片1 为同机位构图故事板（仅取构图与动作顺序，不借用黑白粗线画风与分格黑框）。\n\n"
        "[分镜正文]\n女一将半透明乳白色胶体乳膜均匀薄涂上脸。起幅左脸颊仍覆有明显半透明乳白水润胶膜，"
        "右手执白色湿洁面巾轻擦脸颊，擦过之处露出清爽裸肌。女一双唇轻抿微笑不开口（闭唇无口型），画外内心独白音：“真润。”\n\n"
        "[声音]\n<纯环境底声与擦拭拟音，严禁任何拨弦、钢琴等器乐旋律配乐>。\n"
    )
    clean_warnings = scan_segment_craft_warnings(
        clean_prompt,
        product_id="creator-polishing-mask-2",
        source_audio=[{"shot_id": "S04-001", "dialogue": []}],
        materials=[{"role": "layout", "path": "05_分镜/SB-04_粗线稿.jpg"}],
        segment_id="SEG-04",
    )
    assert clean_warnings == []


def test_multi_wardrobe_profiles_resolution_and_material_baseline_guard(tmp_path: Path, monkeypatch) -> None:
    import pytest

    narrative = {
        "asset_requirements": [
            {
                "asset_id": "AST-CH-01",
                "category": "CHARACTER",
                "name": "苏晚",
                "wardrobe_states": [
                    {"output_id": "CH01_1x4", "name": "米白西装外套配同色长裤", "evidence": "职场主造型"},
                ],
            },
            {
                "asset_id": "AST-CH-02",
                "category": "CHARACTER",
                "name": "林母",
                "wardrobe_states": [
                    {"output_id": "CH02_W01_1x4", "name": "浅米色针织开衫搭白衬衫长裤", "evidence": "客餐厅日常造型"},
                    {"output_id": "CH02_W02_1x4", "name": "深灰居家围裙套装", "evidence": "下厨备餐造型"},
                ],
            },
        ]
    }
    monkeypatch.setattr(
        vpp,
        "resolve_final_images",
        lambda project, bindings: {
            b: {"path": f"04_资产/{b.replace('@', '_')}.png", "sha256": "a" * 64}
            for b in bindings
        },
    )
    ctx = {
        "project": tmp_path,
        "narrative": narrative,
        "ready_assets": {
            "AST-CH-01": ["AST-CH-01@CH01_头图", "AST-CH-01@CH01_1x4"],
            "AST-CH-02": ["AST-CH-02@CH02_W01_1x4", "AST-CH-02@CH02_W02_1x4"],
        },
        "supplements": {},
        "product_pack": None,
        "real_product_asset_id": "AST-PR-01",
        "shot_by_id": {
            "S01-001": {"shot_id": "S01-001", "source_asset_requirement_ids": ["AST-CH-01", "AST-CH-02"]}
        },
    }
    profiles = vpp._build_asset_profiles(ctx, ["S01-001"])
    by_ref = {p["ref"]: p for p in profiles}
    assert by_ref["AST-CH-01"]["binding"] == "AST-CH-01@CH01_1x4"
    assert by_ref["AST-CH-01"]["wardrobe_name"] == "米白西装外套配同色长裤"
    assert "binding" not in by_ref["AST-CH-02"]
    assert by_ref["AST-CH-02"]["selection_required"] is True
    assert by_ref["AST-CH-02"]["layout"] == "1x4_board"
    assert [c["output_id"] for c in by_ref["AST-CH-02"]["wardrobe_candidates"]] == ["CH02_W01_1x4", "CH02_W02_1x4"]

    # Single-board character keeps backward-compatible auto selection; multi-wardrobe rejects bare AST-CH-*
    m_single, _ = vpp._resolve_materials(ctx, [{"ref": "AST-CH-01"}], ["S01-001"])
    assert m_single[0]["output_id"] == "CH01_1x4"
    with pytest.raises(SystemExit, match="存在多套已确认造型"):
        vpp._resolve_materials(ctx, [{"ref": "AST-CH-02"}], ["S01-001"])
    m_explicit, _ = vpp._resolve_materials(ctx, [{"ref": "AST-CH-02@CH02_W01_1x4"}], ["S01-001"])
    assert m_explicit[0]["output_id"] == "CH02_W01_1x4"

    # [素材分工] baseline check: mismatch W02 / apron, garment rewrite omitting outer cardigan, face-only exemption, and bare prompt 0 warning
    mats = [{"reference": "@图片1", "kind": "image", "asset_id": "AST-CH-02", "output_id": "CH02_W01_1x4"}]
    w_apron = scan_segment_craft_warnings(
        "[素材分工]\n@图片1 为林母（系围裙居家装），仅取五官与衣着。\n[分镜正文]\n林母坐定。",
        materials=mats,
        narrative=narrative,
        segment_id="SEG-02",
    )
    assert any("不一致造型" in w and "围裙" in w for w in w_apron)

    w_other = scan_segment_craft_warnings(
        "[素材分工]\n@图片1 为林母（深灰居家围裙套装），仅取五官与衣着。\n[分镜正文]\n林母坐定。",
        materials=mats,
        narrative=narrative,
    )
    assert any("深灰居家围裙套装" in w for w in w_other)

    w_rewrite = scan_segment_craft_warnings(
        "[素材分工]\n@图片1 为林母（白衬衫配长裤），仅取五官与衣着。\n[分镜正文]\n林母坐定。",
        materials=mats,
        narrative=narrative,
    )
    assert any("浅米色针织开衫搭白衬衫长裤" in w for w in w_rewrite)

    assert scan_segment_craft_warnings(
        "[素材分工]\n@图片1 为林母1x4拼板，仅取面部五官，不参考服装。\n[分镜正文]\n林母坐定。",
        materials=mats,
        narrative=narrative,
    ) == []
    assert scan_segment_craft_warnings(
        "[素材分工]\n@图片1 为林母（浅米色针织开衫搭白衬衫长裤），仅取五官与衣着。\n[分镜正文]\n林母坐定。",
        materials=mats,
        narrative=narrative,
    ) == []
    assert scan_segment_craft_warnings("@图片1 主角在桌边坐定。", materials=mats, narrative=narrative) == []


def test_split_screen_rhetoric_and_dense_screen_text_guardrails() -> None:
    # Item C: rhetorical split warns; self-written "左右分屏" in 06 does NOT self-exempt; explicit 03 split-screen exempts
    w_rhetoric = scan_segment_craft_warnings("[分镜正文]\n前景门框将画面一分为二，男女主隔门站立。\n[约束]\n无字幕。")
    assert any("同一连续实景空间内，透过前景门框/隔断竖梃纵深遮挡局部" in w for w in w_rhetoric)

    w_self_split = scan_segment_craft_warnings(
        "[分镜正文]\n左右分屏展示两人各自沉默。\n[约束]\n无字幕。",
        director_shots=[{"shot_id": "S02-001", "camera": {"framing": "中景"}, "action": "透过门框纵深遮挡看向屋内"}],
    )
    assert any("一分为二" in w or "左右分屏" in w for w in w_self_split)

    assert scan_segment_craft_warnings(
        "[分镜正文]\n左右分屏展示两人各自接电话。\n[约束]\n无字幕。",
        director_shots=[{"shot_id": "S02-001", "camera": {"framing": "同屏双画面分屏构图"}, "action": "两人异地通话"}],
    ) == []

    # Item D: 480p unreferenced dense chat screen warns; bound screen reference exempts
    dense_prompt = "[素材分工]\n@图片1 为女主。\n[分镜正文]\n手机特写：拇指滑动屏幕翻看多条聊天记录界面。\n[约束]\n无水印。"
    w_screen = scan_segment_craft_warnings(
        dense_prompt,
        materials=[{
            "reference": "@图片1",
            "kind": "image",
            "asset_id": "AST-CH-01",
            "path": "04_资产/母版/visual-assets-chat-403b85bf/c3998f_人物1x4.png",
        }],
    )
    assert any("观众是否必须读懂原文" in w and "≤2 行大字短句" in w for w in w_screen)

    assert scan_segment_craft_warnings(
        "[素材分工]\n@图片1 为女主；@图片2 为手机聊天界面资产图。\n[分镜正文]\n手机特写：展示聊天记录界面。\n[约束]\n无水印。",
        materials=[
            {"reference": "@图片1", "kind": "image", "asset_id": "AST-CH-01", "path": "04_资产/女主.png"},
            {"reference": "@图片2", "kind": "image", "artifact_id": "SUP-02", "path": "05_分镜/SUP-02_手机聊天界面.png"},
        ],
    ) == []
