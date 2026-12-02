from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LIVE_PROJECT = Path(os.environ.get("MSB_TEST_EXAMPLE_PROJECT", "/Users/liuyang/Desktop/公主护肤日_流程实测_20261126"))


def test_video_prompt_cli_help_and_redframe_write_creative_help() -> None:
    r1 = subprocess.run(
        [sys.executable, str(REPO / "scripts/video_prompt_package.py"), "--help"],
        cwd=REPO, capture_output=True, text=True, check=True,
    )
    assert "put-segment" in r1.stdout
    assert "self-check-template" in r1.stdout

    r2 = subprocess.run(
        [sys.executable, str(REPO / "scripts/redframe_draft.py"), "write-creative", "--help"],
        cwd=REPO, capture_output=True, text=True, check=True,
    )
    assert "--preflight" in r2.stdout


def test_v2_video_prompt_skips_director_coverage_requirement(tmp_path: Path) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    from core.generation_boundaries import validate_generation_boundaries

    import hashlib
    import pytest

    cap_rel = "06_视频/cap.json"
    cap_file = tmp_path / cap_rel
    cap_file.parent.mkdir(parents=True, exist_ok=True)
    cap_bytes = json.dumps({
        "captured_at": "2026-11-27T00:00:00+08:00",
        "model": {
            "type": "video",
            "providerId": "volcengineArkVideo",
            "modelId": "doubao-seedance-2-5-260628",
            "label": "Doubao Seedance 2.5",
            "mode": [["imageReference:30", "videoReference:10"]],
            "durationResolutionMap": [{"duration": list(range(4, 31)), "resolution": ["480p"]}],
        },
    }).encode("utf-8")
    cap_file.write_bytes(cap_bytes)

    storyboard = {
        "schema_version": "5.0",
        "project_id": "test-proj",
        "revision": "R01",
        "scenes": [{
            "scene_id": "S01",
            "shots": [{
                "shot_id": "S01-001",
                "duration_seconds": 5,
                "action": "公主转身看向梳妆镜。",
                "cut": {"exit": "动作落定", "handoff": "切下一镜"},
                "audio": {"dialogue": []},
            }],
        }],
    }
    payload_v2 = {
        "schema_version": "2.0",
        "kind": "video.prompt",
        "project_id": "test-proj",
        "revision": "R01",
        "source_storyboard": {"artifact_id": "DIR-R01", "revision": "R01", "path": "03_导演/storyboard-package.json"},
        "selected_video_model": {
            "id": "Seedance 2.5", "platform": "redframe", "entry_point": "redframe_canvas",
            "reference_mode": "reference", "confirmed_by_user": True,
            "min_duration_seconds": 4, "max_duration_seconds": 30,
            "capability_evidence": {
                "path": cap_rel,
                "sha256": hashlib.sha256(cap_bytes).hexdigest(),
                "locator": "model.durationResolutionMap",
                "checked_at": "2026-11-27T00:00:00+08:00",
            },
        },
        "scope": {
            "type": "full_local_authored",
            "authored_segment_count": 1,
            "authored_shot_count": 1,
            "scope_seconds": 5,
            "unwritten_shot_ids": [],
        },
        "generation_segments": [{
            "segment_id": "SEG-01",
            "title": "开场",
            "source_shots": ["S01-001"],
            "duration_seconds": 5,
            "shot_durations": [5],
            "target_edit_duration_seconds": 5,
            "edit_in_seconds": 0,
            "edit_out_seconds": 5,
            "parameters": {"model": "Seedance 2.5", "aspect_ratio": "9:16", "resolution": "480p", "duration_seconds": 5, "reference_mode": "reference"},
            "source_audio": [{"shot_id": "S01-001", "dialogue": []}],
            "materials": [],
            "prompt": "竖屏近景，王室梳妆室内公主转身看向镜面，晨光柔和洒在浅粉睡袍肩头。",
        }],
    }
    res_v2 = validate_generation_boundaries(payload_v2, storyboard, tmp_path, prompt_content_segment_ids=["SEG-01"])
    assert isinstance(res_v2, dict)

    payload_v1 = {**payload_v2, "schema_version": "1.0"}
    with pytest.raises(ValueError, match="director_coverage"):
        validate_generation_boundaries(payload_v1, storyboard, tmp_path, prompt_content_segment_ids=["SEG-01"])


def test_live_project_outline_if_present() -> None:
    if not LIVE_PROJECT.is_dir():
        return
    env = {"PYTHONPATH": str(REPO / "scripts")}
    res = subprocess.run(
        [sys.executable, str(REPO / "scripts/video_prompt_package.py"), "outline", "--project", str(LIVE_PROJECT)],
        cwd=REPO, env={**dict(__import__("os").environ), **env}, capture_output=True, text=True, check=True,
    )
    data = json.loads(res.stdout)
    assert data["storyboard_revision"].startswith("R")
    assert data["total_shots"] == 47
    assert "AST-CH-01" in data["ready_assets"]
    assert data["scenes"][0]["total_seconds"] > 0


def test_put_segment_validates_audio_durations_and_required_visuals(tmp_path: Path, monkeypatch, capsys) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    import argparse
    import video_prompt_package as vpp

    proj = tmp_path / "proj"
    cap_rel = "06_视频/cap.json"
    cap_file = proj / cap_rel
    cap_file.parent.mkdir(parents=True, exist_ok=True)
    cap_file.write_text(json.dumps({
        "captured_at": "2026-11-27T00:00:00+08:00",
        "model": {
            "type": "video",
            "providerId": "volcengineArkVideo",
            "modelId": "doubao-seedance-2-5-260628",
            "label": "Doubao Seedance 2.5",
            "mode": [["imageReference:30", "videoReference:10"]],
            "durationResolutionMap": [{"duration": list(range(4, 31)), "resolution": ["480p"]}],
        },
    }), encoding="utf-8")
    shot = {
        "shot_id": "S01-001",
        "rhythm": "约6秒｜开场平稳",
        "action": "公主接过手镜看向镜面。",
        "cut": {"exit": "镜面落稳", "handoff": "切下一镜"},
        "audio": {"dialogue": [{"dialogue_id": "DLG-001", "speaker_id": "PRINCESS", "text": "早上好呀。"}]},
        "required_visuals": [{"prompt_clause": "粉金手镜镜面清晰映出公主正脸"}],
    }
    scene = {"scene_id": "S01", "shots": [shot]}
    storyboard = {"schema_version": "5.0", "project_id": "test-proj", "revision": "R07", "scenes": [scene]}
    fake_ctx = {
        "project": proj,
        "manifest": {"project_id": "test-proj", "artifacts": []},
        "kickoff": {"canvas": {"model": "Seedance 2.5", "platform": "redframe", "aspect_ratio": "9:16", "resolution": "480p"}},
        "dir_entry": {"artifact_id": "DIR-R07", "revision": "R07", "path_or_url": "03_导演/R07.json", "checksum": "a" * 64},
        "storyboard": storyboard,
        "narrative": {"asset_requirements": []},
        "ready_assets": {},
        "supplements": {},
        "product_pack": None,
        "real_product_asset_id": "AST-RP-01",
        "shots_ordered": [shot],
        "shot_by_id": {"S01-001": shot},
        "shot_scene": {"S01-001": scene},
    }
    monkeypatch.setattr(vpp, "_context", lambda _p: fake_ctx)
    vpp.cmd_init(argparse.Namespace(
        project=str(proj), revision="R07", output="06_视频/R07.json",
        capability_evidence=cap_rel, capability_locator="model.durationResolutionMap",
        min_duration=4, max_duration=30,
    ))
    seg_in = proj / "seg01.json"
    card = (REPO / "skills/voiceover-to-video-script/SKILL.md").read_text()
    sample = json.loads(re.search(r"```json\s*(\{.*?\})\s*```", card, re.S)[1])
    assert "早上好呀。" in sample["prompt"]
    seg_in.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    assert vpp.cmd_put_segment(argparse.Namespace(
        project=str(proj), package="06_视频/R07.json", input=str(seg_in),
    )) == 0
    saved = json.loads((proj / "06_视频/R07.json").read_text(encoding="utf-8"))
    assert saved["scope"]["type"] == "full_local_authored"
    assert saved["generation_segments"][0]["source_audio"][0]["dialogue"][0]["text"] == "早上好呀。"

    path = proj / "06_视频/R07.json"
    original = path.read_bytes()
    capsys.readouterr()
    assert vpp.main(["init", "--project", str(proj), "--revision", "R07", "--output", "06_视频/R07.json",
                     "--capability-evidence", "missing.json", "--from-package", "missing.json"]) == 0
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["already_exists"] and resumed["segment_count"] == 1 and resumed["unwritten_shot_ids"] == []
    assert "status" in resumed["next_command"]
    assert path.read_bytes() == original
    for replacement in ("她挥手。", "手镜包装上印着“早上好呀。”"):
        wrong = {**sample, "prompt": sample["prompt"].replace('轻声说：“早上好呀。”', replacement)}
        seg_in.write_text(json.dumps(wrong))
        with pytest.raises(SystemExit, match="正文缺少.*早上好呀"):
            vpp.cmd_put_segment(argparse.Namespace(project=str(proj), package="06_视频/R07.json", input=str(seg_in)))
        assert path.read_bytes() == original
    part = {**shot["audio"]["dialogue"][0], "text": "好呀。", "source_shot_id": "S01-001"}
    seg_in.write_text(json.dumps({**sample, "prompt": sample["prompt"].replace("早上好呀。", "好 呀!"),
                                  "source_audio": [part]}))
    assert vpp.cmd_put_segment(argparse.Namespace(project=str(proj), package="06_视频/R07.json", input=str(seg_in))) == 0
    assert json.loads(path.read_text())["generation_segments"][0]["source_audio"] == [part]


def test_creative_linked_v2_preserves_original_node_for_new_readback(tmp_path: Path) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    from core.draft_delivery import _binding, read_draft_delivery
    from core.io import sha256_json, write_json

    canvas = {
        "target_url": "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=6047af24-d2d1-4640-95cb-cd3ba2e0aaf3",
        "target_project_id": "newProjectb5f36d91fa2c493c87164bfc935b9a33",
    }
    entry = {"artifact_id": "VID-R07", "revision": "R07", "checksum": "4" * 64}
    rows = [{"source_segment_id": "SEG-01", "node_id": "67e7d057-13ec-493a-8f8e-b6f6d5108f02"}]
    frozen = {
        "mode": "creative_linked_v2",
        "revision": "R07",
        **canvas,
        "source_artifacts": [{"artifact_id": "VID-R07", "logical_id": "video.prompt", "revision": "R07", "checksum": "4" * 64}],
        "drafts": rows,
    }
    frozen_sha = sha256_json(frozen)
    observed = {"mode": "creative_linked_v2", "phase": "after_refresh", "revision": "R07", **canvas, "frozen_sha256": frozen_sha, "drafts": rows}
    observed_sha = sha256_json(observed)
    report = {"ok": True, "mode": "creative_linked_v2", "native_refresh_binding": "selected_fields_match", "revision": "R07", "draft_count": 1, "frozen_sha256": frozen_sha, "observed_sha256": observed_sha}
    rb_rel = "06_视频/草稿回读/creative-test"
    for name, doc in (("frozen", frozen), ("observed", observed), ("formal_readback", report)):
        write_json(tmp_path / rb_rel / f"{name}.json", doc)
    binding = _binding(canvas, entry, "SEG-01")
    legacy_binding = {key: value for key, value in binding.items() if key != "canvas_file"}
    write_json(tmp_path / "06_视频/画布交付回执.json", {
        **canvas,
        "draft_receipts": {
            sha256_json(legacy_binding): {
                "binding": legacy_binding,
                "node_id": rows[0]["node_id"],
                "phase": "readback_complete",
                "plan_sha256": frozen_sha,
                "readback_path": rb_rel,
            }
        },
    })
    res = read_draft_delivery(tmp_path, canvas, entry, ["SEG-01"])
    assert res["SEG-01"]["status"] == "resume"
    assert res["SEG-01"]["node_id"] == rows[0]["node_id"]
    assert read_draft_delivery(tmp_path, {**canvas, "canvas_file": "alternate.json"}, entry, ["SEG-01"]) == {}


def test_fixed_face_and_product_mask_do_not_lose_required_certification(tmp_path, monkeypatch):
    from scripts import video_prompt_package as package

    monkeypatch.setattr(package, "resolve_final_images", lambda project, bindings: {
        binding: {"path": "角色_粗线稿.png" if binding.endswith("LAYOUT") else "headshot.png", "sha256": "a" * 64}
        for binding in bindings
    })
    context = {
        "project": tmp_path,
        "ready_assets": {},
        "supplements": {},
        "real_product_asset_id": "PRODUCT",
        "product_pack": {"manifest_path": str(tmp_path / "manifest.json"), "references": [
            {"id": "FILM", "role": "state", "path": str(tmp_path / "上脸膜态" / "face.png"), "sha256": "b" * 64},
            {"id": "OTHER", "role": "state", "path": str(tmp_path / "photo.png"), "sha256": "c" * 64,
             "requires_face_certification": True},
        ]},
    }
    materials, _ = package._resolve_materials(context, [
        {"ref": "AST-CH-01@FACE", "role": "layout", "requires_face_certification": False},
        {"ref": "AST-CH-01@LAYOUT", "role": "layout"},
        {"ref": "PROD:FILM", "requires_face_certification": False},
        {"ref": "PROD:OTHER"},
    ], ["S01"])
    assert [m["requires_face_certification"] for m in materials] == [True, False, True, True]


def test_creative_readback_compares_adopted_intent_against_observed_native_graph():
    from scripts.core import redframe_creative as creative
    from scripts.core.canvas_readback import compare_creative_readback
    from scripts.core.io import sha256_json

    canvas = {"target_url": "https://example.test/canvas", "target_project_id": "project",
              "model": "Seedance 2.5", "aspect_ratio": "9:16", "resolution": "480p"}
    entry = {"artifact_id": "VID-R01", "revision": "R01", "path_or_url": "prompt.json", "checksum": "a" * 64}
    parameters = creative._creative_parameters({"segment_id": "S", "duration_seconds": 6}, {}, canvas)
    fixture_sha = "b" * 64
    asset_path = "assets/portrait/face.png"
    group = {"id": "S", "node_name": "Segment", "parameters": parameters, "reference_keys": ["portrait"],
             "prompt": "@portrait turns.",
             "materials": [{"reference": "@portrait", "path": "face.png", "sha256": fixture_sha,
                            "requires_face_certification": True}]}
    plan = creative.creative_creation_plan({"groups": [group]}, canvas, entry)
    intent, = plan["drafts"]
    identities = [("portrait", "image")]
    chip = {"type": "Custom", "html": """<span class="imageReference" data-reference-id='["portrait","image"]' data-value="{{ref 1}}"></span>"""}
    output = {"status": 200, "path": asset_path, "sha256": fixture_sha}
    model = {"reference": ("Seedance 2.5", {"providerId": creative._SEEDANCE_MODEL[0],
             "modelId": creative._SEEDANCE_MODEL[1], "mode": creative._SEEDANCE_REFERENCE_MODES})}
    graph = {"nodes": [
        {"id": "portrait", "type": "remote-imageNode", "data": {
            "outputs": {"image": {"value": {"url": output["path"]}}},
            "faceCertification": {"sourceUrl": output["path"], "assetId": "verified", "imageDigest": fixture_sha}}},
        {"id": "draft", "type": "remote-videoGenerationNode", "position": {"x": 0, "y": 0}, "data": {
            "label": "Segment", "outputs": {}, "videoMode": "reference", "ratio": "9:16",
            "resolution": "480P", "duration": 6, "model": json.dumps(creative._SEEDANCE_MODEL),
            "mode": json.dumps(creative._SEEDANCE_REFERENCE_MODES[0]),
            "prompt": "{{ref 1}} turns.", "promptModel": [[chip, {"type": "Write", "text": " turns."}]]}},
    ], "edges": [{"source": "portrait", "sourceHandle": "image", "target": "draft", "targetHandle": "in"}]}
    frozen_row = creative._freeze_creative_row(intent, graph, "draft", identities, [])
    frozen = {**plan, "drafts": [frozen_row]}

    def report(snapshot, image=output):
        row = creative._observed_creative_row(intent, frozen_row, snapshot, [], {"portrait": image},
                                              {"assets": {"portrait": "portrait"}}, group, model)
        observed = {"mode": plan["mode"], "phase": "after_refresh", "revision": plan["revision"],
                    **{key: plan[key] for key in ("target_url", "target_project_id", "canvas_file")},
                    "frozen_sha256": sha256_json(frozen), "drafts": [row]}
        return compare_creative_readback(frozen, observed)

    assert report(graph)["ok"]
    assert report(graph, {**output, "sha256": "c" * 64})["differences"] == [
        {"node_id": "draft", "field": "ordered_media"}]
    graph["nodes"][0]["data"]["faceCertification"]["imageDigest"] = "c" * 64
    assert report(graph)["differences"] == [{"node_id": "draft", "field": "face_certification", "slot": 1}]
    graph["nodes"][1]["data"]["promptModel"][0][1]["text"] = " runs."
    with pytest.raises(ValueError, match="正文与富文本"):
        report(graph)
    graph["nodes"][1]["data"]["prompt"] = "{{ref 1}} runs."
    assert {"node_id": "draft", "field": "prompt"} in report(graph)["differences"]
    with pytest.raises(ValueError, match="已采用参数"):
        creative._creative_parameters({"segment_id": group["id"], "duration_seconds": 6,
                                       "parameters": {"resolution": "720p"}}, {}, canvas)




def test_visual_stage_cli_help_and_live_outline() -> None:
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts/visual_stage_cli.py"), "--help"],
        cwd=REPO, capture_output=True, text=True, check=True,
    )
    assert "init-dialogue-evidence" in r.stdout
    assert "capture-redframe-capability" in r.stdout
    if LIVE_PROJECT.is_dir():
        env = {**dict(__import__("os").environ), "PYTHONPATH": str(REPO / "scripts")}
        res = subprocess.run(
            [sys.executable, str(REPO / "scripts/visual_stage_cli.py"), "outline", "--project", str(LIVE_PROJECT)],
            cwd=REPO, env=env, capture_output=True, text=True, check=True,
        )
        data = json.loads(res.stdout)
        assert data["storyboard"].startswith("DIR-R")
        assert len(data["scenes"]) == 11


def test_video_prompt_reconciliation_and_offer_typo_gate(tmp_path: Path, monkeypatch) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    import argparse
    import hashlib
    import pytest
    import video_prompt_package as vpp
    from core import revision_control as rc

    proj = tmp_path / "proj"
    (proj / "06_视频").mkdir(parents=True)
    old_pkg = {
        "schema_version": "2.0", "kind": "video.prompt", "revision": "R01",
        "generation_segments": [{
            "segment_id": "SEG-01", "source_shots": ["S01-001"], "duration_seconds": 5,
            "prompt": "竖屏近景，公主端详手镜。",
        }],
    }
    old_raw = (json.dumps(old_pkg, ensure_ascii=False) + "\n").encode("utf-8")
    (proj / "06_视频/R01.json").write_bytes(old_raw)
    old_sha = hashlib.sha256(old_raw).hexdigest()
    manifest = {"artifacts": [{
        "artifact_id": "VID-R01", "logical_id": "video.prompt", "type": "video.prompt",
        "status": "stale", "path_or_url": "06_视频/R01.json", "checksum": old_sha,
    }]}
    new_pkg = {
        "schema_version": "2.0", "kind": "video.prompt", "revision": "R02",
        "generation_segments": [{
            "segment_id": "SEG-01", "source_shots": ["S01-001"], "duration_seconds": 5,
            "prompt": "竖屏近景，公主昂首下达皇家抛光护理指令。",
        }],
    }
    vpp._sync_reconciliation(proj, manifest, new_pkg, "R02 台词微调")
    assert new_pkg["segment_reconciliation"]["baseline"] == {"artifact_id": "VID-R01", "sha256": old_sha}
    rc._validate_segment_reconciliation(proj, manifest["artifacts"][0], new_pkg)

    shot = {"shot_id": "S01-001", "duration_seconds": 5, "action": "收口。", "cut": {"exit": "收", "handoff": "完"}, "audio": {"dialogue": []}}
    monkeypatch.setattr(vpp, "_context", lambda _p: {
        "project": proj, "manifest": manifest,
        "kickoff": {"product": {"product_id": "creator-polishing-mask-2"}, "canvas": {"model": "Seedance 2.5", "platform": "redframe"}},
        "dir_entry": {"artifact_id": "DIR-R02", "revision": "R02", "path_or_url": "03_导演/R02.json", "checksum": "b" * 64},
        "storyboard": {"scenes": [{"scene_id": "S01", "shots": [shot]}]}, "narrative": {"asset_requirements": []},
        "ready_assets": {}, "supplements": {}, "product_pack": None, "real_product_asset_id": "AST-RP-01",
        "shots_ordered": [shot], "shot_by_id": {"S01-001": shot}, "shot_scene": {"S01-001": {"scene_id": "S01"}},
    })
    (proj / "06_视频/R02.json").write_text(json.dumps(new_pkg, ensure_ascii=False), encoding="utf-8")
    bad_in = proj / "bad_seg.json"
    bad_in.write_text(json.dumps({"segment_id": "SEG-01", "source_shots": ["S01-001"], "duration_seconds": 5, "materials": [], "prompt": "贴身女仆说：“还送高定调膜碗刷！”"}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit, match="还送高定条膜碗刷"):
        vpp.cmd_put_segment(argparse.Namespace(project=str(proj), package="06_视频/R02.json", input=str(bad_in)))


def test_resolve_materials_preserves_supplement_state_and_entities(tmp_path: Path, monkeypatch) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    import hashlib
    import video_prompt_package as vpp

    sup_rel = "05_分镜/sup.png"
    sup_file = tmp_path / sup_rel
    sup_file.parent.mkdir(parents=True, exist_ok=True)
    sup_bytes = b"png-bytes"
    sup_file.write_bytes(sup_bytes)
    sup_sha = hashlib.sha256(sup_bytes).hexdigest()

    base_rel = "04_资产/chair.png"
    base_sha = hashlib.sha256(b"chair-bytes").hexdigest()
    monkeypatch.setattr(
        vpp,
        "resolve_final_images",
        lambda _p, _b: {"AST-006@MASTER": {"path": base_rel, "sha256": base_sha}},
    )

    ctx = {
        "project": tmp_path,
        "ready_assets": {"AST-006": ["AST-006@MASTER"]},
        "supplements": {
            "VS-OPEN-D01": {
                "artifact_id": "VS-OPEN-D01",
                "revision": "D01",
                "path_or_url": sup_rel,
                "checksum": sup_sha,
                "quality_evidence": {
                    "source_shot_ids": ["S02-017"],
                    "uses": [{
                        "source_shot_ids": ["S02-017"],
                        "roles": ["layout", "state_reference"],
                        "entity_ids": ["AST-006"],
                        "state_id": "S02-BOX-OPEN",
                    }],
                },
            }
        },
        "product_pack": None,
        "real_product_asset_id": "AST-009",
    }
    mats, _ = vpp._resolve_materials(
        ctx,
        [
            {"ref": "VS-OPEN-D01", "role": "state_reference", "roles": ["layout", "state_reference"], "source_shot_ids": ["S02-017"], "requires_face_certification": False},
            {"ref": "AST-006@MASTER", "role": "layout", "source_shot_ids": ["S02-001"], "requires_face_certification": False},
        ],
        ["S02-001", "S02-017"],
    )
    assert mats[0]["state_id"] == "S02-BOX-OPEN"
    assert mats[0]["entity_ids"] == ["AST-006"]
    assert mats[0]["roles"] == ["layout", "state_reference"]
    assert mats[1]["entity_ids"] == ["AST-006"]


def test_creative_asset_grouping_and_aspect_width_layout(tmp_path: Path) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    from PIL import Image
    from core import redframe_creative as rc

    wide = tmp_path / "wide.png"
    tall = tmp_path / "tall.png"
    Image.new("RGB", (1472, 736), "white").save(wide)
    Image.new("RGB", (896, 1200), "white").save(tall)

    images = {
        "F1-FACE": {"role": "identity", "roles": ["identity"], "abs_path": str(tall)},
        "AST-003@F2": {"role": "identity", "roles": ["identity"], "abs_path": str(wide)},
        "VS-OPEN": {"role": "state_reference", "roles": ["state_reference"], "abs_path": str(tall)},
        "PROD-BOX": {"role": "packaging", "roles": ["packaging"], "abs_path": str(wide)},
    }
    asset_map = {"F1-FACE": "n1", "AST-003@F2": "n2", "VS-OPEN": "n3", "PROD-BOX": "n4"}
    rows = rc._group_asset_rows(images, asset_map)
    assert rows == [["n1", "n2"], ["n4"], ["n3"]]
    hints = rc._image_card_sizes(images, asset_map)
    assert hints["n2"][0] > 480.0
    pos, _ = rc._layout_module_rows({}, [["n2", "n1"]], start_x=100.0, start_y=50.0, gap_x=90.0, size_hints=hints)
    assert pos["n1"][0] >= pos["n2"][0] + hints["n2"][0] + 90.0

    # Template groups 4–6 run left to right; video drafts sit above the asset band.
    graph = {
        "nodes": [
            {"id": "n1", "type": "remote-imageNode", "data": {"label": "人物·F1-FACE"}},
            {"id": "n2", "type": "remote-imageNode", "data": {"label": "人物·F2"}},
            {"id": "s1", "type": "remote-imageNode", "data": {"label": "场景·餐客厅"}},
            {"id": "n4", "type": "remote-imageNode", "data": {"label": "产品·BOX"}},
            {"id": "v1", "type": "remote-videoNode", "data": {"label": "动作·01"}},
            {"id": "n3", "type": "remote-imageGenerationNode", "data": {"label": "分镜·VS-OPEN", "ratio": "9:16"}},
            {"id": "d1", "type": "remote-videoGenerationNode", "data": {"label": "SEG-01"}},
            {"id": "old1", "type": "remote-imageGenerationNode", "data": {"label": "OLD-CANDIDATE"}},
        ],
        "edges": [],
    }
    z_pos, managed = rc._layout_five_zones(
        graph,
        char_ids=["n1", "n2"],
        scene_ids=["s1"],
        prop_image_ids=["n4"],
        action_video_ids=["v1"],
        storyboard_ids=["n3"],
        draft_ids=["d1"],
        size_hints=hints,
    )
    # Wide 1x4 boards (n2) sort ahead of single portraits (n1) inside Character group
    assert z_pos["n2"][0] < z_pos["n1"][0] < z_pos["s1"][0] < z_pos["n4"][0]
    assert z_pos["n4"][1] < z_pos["v1"][1] < z_pos["n3"][1]
    assert z_pos["d1"][1] < z_pos["n1"][1]
    assert {z_pos.parent_by_node[n] for n in ("n4", "v1", "n3")} == {"group-06-props-storyboards"}
    assert z_pos["old1"][1] > z_pos["n1"][1] + 300.0
    assert set(managed) == {"n1", "n2", "s1", "n4", "v1", "n3"}
    assert rc._card_display_name("PROD-BOX", images["PROD-BOX"], "image") == "产品·BOX"
    assert rc._card_display_name("ACT-01", {}, "video") == "动作·ACT-01"
    assert rc._draft_columns(9) == 5


def test_supplement_shot_scope_gate_and_director_show_scene_and_verify_only_flag(tmp_path: Path) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    import pytest
    import director_package as dp
    import video_prompt_package as vpp

    # 1. write-creative exposes --verify-only and --capture-dir
    help_res = subprocess.run(
        [sys.executable, str(REPO / "scripts/redframe_draft.py"), "write-creative", "--help"],
        cwd=REPO, capture_output=True, text=True, check=True,
    )
    assert "--verify-only" in help_res.stdout
    assert "--capture-dir" in help_res.stdout

    # 2. _resolve_materials rejects supplement whose quality_evidence does not cover segment shots
    sup_img = tmp_path / "sup.png"
    sup_img.write_bytes(b"fake-img")
    fake_ctx = {
        "project": tmp_path,
        "product_pack": None,
        "real_product_asset_id": "AST-RP-01",
        "ready_assets": {},
        "supplements": {
            "SUP-S01-ONLY": {
                "artifact_id": "SUP-S01-ONLY",
                "revision": "R01",
                "path_or_url": "sup.png",
                "checksum": "abc",
                "quality_evidence": {
                    "source_shot_ids": ["S01-001"],
                    "uses": [{"source_shot_ids": ["S01-001"], "roles": ["state_reference"], "entity_ids": ["AST-001"]}],
                },
            }
        },
    }
    with pytest.raises(SystemExit, match="无交集"):
        vpp._resolve_materials(fake_ctx, [{"ref": "SUP-S01-ONLY"}], ["S02-001"])
    with pytest.raises(SystemExit, match="未覆盖显式请求的镜号"):
        vpp._resolve_materials(fake_ctx, [{"ref": "SUP-S01-ONLY", "source_shot_ids": ["S01-001", "S01-002"]}], ["S01-001", "S01-002"])

    # 3. director_package show-scene slices only requested scene
    pkg_dir = tmp_path / "03_导演"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "R01.json").write_text(json.dumps({
        "revision": "R01",
        "director_rules": {"tone": "warm"},
        "scenes": [
            {"scene_id": "S01", "source_paragraph_ids": ["STP-01"], "shots": [{"shot_id": "S01-001"}]},
            {"scene_id": "S02", "source_paragraph_ids": ["STP-02"], "shots": [{"shot_id": "S02-001"}, {"shot_id": "S02-002"}]},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    sliced = dp.show_scene(tmp_path, "03_导演/R01.json", ["S02"], include_rules=True)
    assert len(sliced["scenes"]) == 1
    assert sliced["scenes"][0]["scene_id"] == "S02"
    assert len(sliced["available_scenes"]) == 2
    assert sliced["director_rules"] == {"tone": "warm"}

@pytest.mark.parametrize("modern_binding", [True, False])
@pytest.mark.parametrize("modern_source", [True, False])
def test_video_init_collects_only_existing_external_source_directories(tmp_path, monkeypatch, modern_binding, modern_source):
    from scripts import video_prompt_package as cli
    from scripts.core.io import write_json

    project = tmp_path / "project"
    outside = tmp_path / "external" / "source.json"
    write_json(outside, {})
    write_json(project / "cap.json", {})
    key, field = ("sources", "evidence_path") if modern_source else ("source_files", "path")
    write_json(project / "review.json", {key: [{field: str(outside)}, {field: "../external/source.json"},
                                               {field: "cap.json"}, {field: "../missing/raw.json"}]})
    narrative = {"dialogue_evidence": {"path": "review.json"}}
    if modern_binding:
        narrative.update(dialogue_evidence_path=str(project / "review.json"), dialogue_evidence={"path": "unused.json"})
    monkeypatch.setattr(cli, "_context", lambda p: {"dir_entry": {"revision": "R01", "artifact_id": "dir",
        "path": "board.json", "checksum": "abc"}, "narrative": narrative, "kickoff": {}, "manifest": {},
        "shot_by_id": {}, "shot_scene": {}, "shots_ordered": []})
    assert cli.main(["init", "--project", str(project), "--revision", "R01", "--output", "video.json",
                     "--capability-evidence", "cap.json"]) == 0
    assert json.loads((project / "video.json").read_text())["input_roots"] == [str(outside.parent)]


def test_dialogue_body_coverage_preserves_order_and_excludes_silent_text():
    from scripts.core.prompt_body import dialogue_body_issues
    audio = [{"shot_id": "A", "dialogue": [{"text": "“早上，好呀！”"}, {"text": "仅显示", "presentation": "ON_SCREEN_TEXT"}]},
             {"shot_id": "B", "dialogue": [{"text": "Hello!"}]}]
    assert not dialogue_body_issues("她说：“早上。”切近景，她接着说：“好呀！”画外音：Hello.", audio, ["A", "B"])
    assert dialogue_body_issues("旁白：Hello. 她说：“早上好呀。”", audio, ["A", "B"])
    assert dialogue_body_issues("她说：“早上好呀。”手机屏幕上显示“Hello!”", audio, ["A", "B"])
    assert dialogue_body_issues("瓶身印着台词：早上好呀。旁白：Hello.", audio, ["A", "B"])
    assert not dialogue_body_issues("她轻声说早上好呀。旁白（公主）：Hello.", audio, ["A", "B"])
    price = [{"shot_id": "A", "dialogue": [{"text": "19.9元"}]}]
    assert dialogue_body_issues("她说：“199元。”", price, ["A"])
    greeting = [{"shot_id": "A", "dialogue": [{"text": "早上好呀。"}]}]
    for silent in ("她全程沉默，拿起一本《早上好呀》。", "她低声说：“没有早上好呀这句话。”"):
        assert dialogue_body_issues(silent, greeting, ["A"])


def test_register_then_open_change_reuses_identical_video_without_losing_review(tmp_path):
    from scripts import video_prompt_package as cli
    from scripts.core import artifacts, revision_control as rc
    from scripts.core.io import write_json
    from test_formal_package_submission import video_project

    pkg = video_project(tmp_path)
    pkg.update(revision="R02", scope={"type": "full_local_authored"})
    write_json(tmp_path / "candidate.json", pkg)
    args = ["register", "--project", str(tmp_path), "--package", "candidate.json", "--artifact-id", "VID-R03"]
    assert cli.main(args) == 0
    rc.open_change(tmp_path, change_id="CHG", tier="T1", logical_ids=["video.prompt"], reason="fixture")
    rc.confirm_impact(tmp_path, change_id="CHG", approval_ref="fixture")
    assert cli.main(args) == 0
    rc.record_review(tmp_path, change_id="CHG", verdict="approved", report_ref="fixture-review")
    before = rc.show_change(tmp_path)["active_change"]
    assert cli.main(args) == 0
    assert rc.show_change(tmp_path)["active_change"] == before
    assert sum(row["artifact_id"] == "VID-R03" for row in artifacts.load_manifest(tmp_path)["artifacts"]) == 1
