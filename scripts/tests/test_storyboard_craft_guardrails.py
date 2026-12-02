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


def test_five_zone_video_rows_reserve_generated_portrait_height_and_skip_empty_image_wait() -> None:
    from scripts.core import redframe_creative as rc
    from scripts.core.redframe_workspace import _image_output_path

    graph = {
        "nodes": [
            {"id": f"d{i}", "type": "remote-videoGenerationNode", "data": {"label": f"SEG-0{i}", "ratio": "9:16"}}
            for i in range(1, 7)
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
        draft_ids=[f"d{i}" for i in range(1, 7)],
    )
    # 6 drafts -> 3 columns x 2 rows; Row 2 must clear generated 9:16 height (466px) with positive gap
    assert pos["d4"][1] - pos["d1"][1] >= 480.0 + 78.0
    obs = {n["id"]: n for n in graph["nodes"]}
    wait_ids = {
        nid for nid in managed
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
