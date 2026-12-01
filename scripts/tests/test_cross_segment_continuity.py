import argparse
import json

import pytest

from scripts import video_prompt_package as cli
from scripts.core.quality_rules import scan_cross_segment_seam_issues, scan_segment_craft_warnings
from scripts.core.segment_planner import classify_framing_tier, evaluate_same_scene_seam, plan_segments


def shot(number, duration=5, framing="中景"):
    return {"shot_id": f"SH-{number}", "duration_seconds": duration, "camera": {"framing": framing}}


def scene(shots):
    return {"scenes": [{"scene_id": "S01", "shots": shots}]}


@pytest.mark.parametrize(("framing", "tier"), [
    ("大远景", (0, "远景")), ("大全景", (1, "全景")), ("中全景", (2, "中景")),
    ("中景", (2, "中景")), ("中近景", (3, "近景")), ("过肩近景", (3, "近景")),
    ("面部特写", (4, "特写")), ("微距俯拍特写", (5, "微距")), ("固定机位", None),
])
def test_framing_tiers(framing, tier):
    assert classify_framing_tier(framing) == tier


@pytest.mark.parametrize("cut_type", ["framing", "axis"])
def test_long_dialogue_prefers_safe_cut(cut_type):
    shots = [shot(i, seconds) for i, seconds in enumerate([5, 5, 5, 5, 4, 1, 5, 5, 5, 5, 5])]
    if cut_type == "axis":
        shots[4]["cut"] = {"cut_hints": ["axis_change"]}
    else:
        shots[4]["camera"]["framing"] = "手部微距特写"
    segments = plan_segments(scene(shots))["segments"]
    assert [s["suggested_duration_seconds"] for s in segments] == [24, 26]
    assert segments[0]["source_shots"][-1] == shots[4]["shot_id"]
    assert all(not s["soft_warnings"] for s in segments)


def test_forced_jump_warns_only_on_real_seam():
    segs = plan_segments(scene([shot(1, 25), shot(2, 25)]))["segments"]
    assert "Jump Cut" in segs[0]["soft_warnings"][0]
    assert segs[1]["soft_warnings"] == []


@pytest.mark.parametrize(("framing", "expected"), [("近景", 8), ("中景", 24), ("特写", -1.5),
                                                  ("反打中景", -1.5), ("固定镜头", 0)])
def test_seam_cost(framing, expected):
    assert evaluate_same_scene_seam(shot(1), shot(2, framing=framing))[0] == expected


def pair():
    materials = [{"asset_id": "AST-CH-A"}, {"id": "B", "role": "character"},
                 {"asset_id": "AST-LOC-A", "role": "scene_background"}]
    return [{"segment_id": "SEG-01", "source_shots": ["SH-1"], "materials": list(materials)},
            {"segment_id": "SEG-02", "source_shots": ["SH-2"], "candidate_upload_order": list(materials)}]


@pytest.mark.parametrize("anchor", [{"artifact_id": "SUP-01"}, {"id": "reference", "roles": ["start_frame"]}])
def test_shared_space_anchor(anchor):
    storyboard, segs = scene([shot(1), shot(2)]), pair()
    segs[0]["materials"].append(anchor)
    warning, = scan_cross_segment_seam_issues(storyboard, segs)
    assert "SEG-01→SEG-02（SH-1→SH-2）" in warning
    assert "Jump Cut" in warning and "双人站位" in warning
    segs[1]["candidate_upload_order"].append(anchor)
    warning, = scan_cross_segment_seam_issues(storyboard, segs)
    assert "Jump Cut" in warning and "双人站位" not in warning


@pytest.mark.parametrize("case", ["axis_change", "time_ellipsis", "state_change", "跨场", "围观", "空镜", "特写"])
def test_safe_boundaries(case):
    left, right = shot(1), shot(2)
    board = scene([left, right])
    if case == "跨场":
        board["scenes"][0]["shots"].pop()
        board["scenes"].append({"scene_id": "S02", "shots": [right]})
    elif case == "特写":
        right["camera"]["framing"] = case
    elif case in {"围观", "空镜"}:
        right["purpose"] = case
    else:
        left["cut_hints"] = [case]
    assert scan_cross_segment_seam_issues(board, pair()) == []


def test_mask_film_constraint_vs_positive_description():
    kwargs = {"product_id": "creator-polishing-mask-2"}
    assert not scan_segment_craft_warnings("[分镜正文] 薄涂上脸。[约束] 严禁写泡沫薄膜或透明贴膜", **kwargs)
    assert scan_segment_craft_warnings("[分镜正文] 脸上敷着透明贴膜", **kwargs)


def test_status_reports_package_seams(tmp_path, monkeypatch, capsys):
    (tmp_path / "director.json").write_text(json.dumps(scene([shot(1), shot(2)])))
    pkg = {"source_storyboard": {"path": "director.json"}, "generation_segments": pair()}
    (tmp_path / "video.json").write_text(json.dumps(pkg))
    monkeypatch.setattr(cli, "validate_candidate_submission", lambda *args: None)
    monkeypatch.setattr(cli, "load_kickoff", lambda project: {})
    assert cli.cmd_status(argparse.Namespace(project=tmp_path, package="video.json")) == 0
    assert "Jump Cut" in json.loads(capsys.readouterr().out)["seam_warnings"][0]


def office_project(root):
    from copy import deepcopy
    from PIL import Image
    from scripts.core import agent_acceptance, artifacts
    from scripts.core.io import write_json
    from scripts.core.project_kickoff import kickoff_project
    from scripts.core.project_state import load_project_state, write_project_state
    from test_formal_package_submission import confirmed_narrative, board_candidate

    story, nar = confirmed_narrative(root)
    assets = ["AST-CH-01", "AST-CH-02", "AST-LOC-01"]
    base = story["asset_requirements"][0]
    story["asset_requirements"] = []
    masters = []
    for i, (aid, category, name, kind) in enumerate(zip(assets, ["CHARACTER", "CHARACTER", "LOCATION"],
                                                       ["主角", "同事", "办公区"], ["大头照", "大头照", "场景"])):
        story["asset_requirements"].append({**base, "asset_id": aid, "category": category, "name": name,
                                            "entity_id": ["CHR-A", "CHR-B", "LOC-A"][i]})
        if category == "LOCATION":
            story["asset_requirements"][-1].pop("entity_id")
            story["asset_requirements"][-1]["spatial_scope"] = "SINGLE_CONTIGUOUS_SPACE"
        path = f"{aid}.png"
        Image.new("RGB", (12, 16), (i * 40, 100, 0)).save(root / path)
        receipt = f"{aid}-confirmation.json"
        write_json(root / receipt, {"frame_path": path, "image_sha256": artifacts.digest(root / path)})
        masters.append({"asset_id": aid, "status": "confirmed", "confirmed_outputs": [
            {"output_id": kind, "output_kind": kind, "path": path, "user_confirmation_ref": receipt}]})
    write_json(root / "N.json", story)
    nar["checksum"] = artifacts.digest(root / "N.json")
    board = board_candidate(root, story, revision="R01", source_asset_requirement_ids=assets)
    scene = board["scenes"][0]
    scene["space_rules"]["key_objects"] = "办公区桌面保持不动"
    template = scene["shots"].pop()
    for i in range(8):
        row = deepcopy(template)
        row.update(shot_id=f"S01-{i+1:03}", rhythm=f"约{6 if i < 2 else 5}秒", source_asset_requirement_ids=assets)
        row["camera"]["framing"] = "中景" if i < 4 else "特写"
        if i:
            row.update(source_dialogue_ids=[], audio={"dialogue": [], "sfx": []}, action="同事抬眼，主角仍坐在桌边。")
        scene["shots"].append(row)

    entries = [nar]
    for aid, lid, kind, path, payload in [
        ("DIR-R01", "storyboard.package", "storyboard.package", "03_导演/R01.json", board),
        ("ASSETS", "visual.asset.manifest", "visual-asset-manifest", "04_资产/母版/R01/visual-asset-manifest.json",
         {"assets": masters}),
    ]:
        write_json(root / path, payload)
        entries.append({"artifact_id": aid, "logical_id": lid, "type": kind, "revision": "R01", "status": "current",
                        "user_approved": True, "path_or_url": path, "checksum": artifacts.digest(root / path),
                        "depends_on": ["narrative.package"]})
    write_json(root / artifacts.MANIFEST_PATH, {"artifacts": entries, "project_id": "MSB-TEST"})
    state = load_project_state(root)
    state["current_artifacts"].extend(["DIR-R01", "ASSETS"])
    state["user_confirmations"].append({"artifact_ids": ["DIR-R01", "ASSETS"]})
    write_project_state(root, state)
    agent_acceptance.register_workflow_authorization(root, authorization_id="TEST-FLOW",
        authorization_ref="synthetic fixture only", skills=["storyboard-director"])
    result = kickoff_project(root, {"decision_ref": "synthetic fixture", "product": {"mode": "none"},
        "canvas": {"platform": "redframe", "target_url": "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=test",
                   "target_project_id": "project", "canvas_title": "进行中/办公区/无产品"},
        "image_generation": {"provider": "redframe", "model": "Seedream 5.0 Pro", "fee_scope": "existing_quota",
                             "reference_upload_authorized": True, "authorization_ref": "synthetic fixture"}})
    assert result["kickoff"]["image_generation"]["scope"] == "required_assets_and_supplements"
    return assets, [r["shot_id"] for r in scene["shots"]]


def test_office_supplement_full_workflow(tmp_path, capsys):
    from PIL import Image
    from scripts import redframe_image_revision, visual_stage_cli as visual
    from scripts.core.io import read_json, sha256_file, write_json
    from scripts.core.quality_rules import IMAGE_ASPECTS

    assets, shots = office_project(tmp_path)
    def run(module, command, *args):
        code = module.main([command, "--project", str(tmp_path), *args])
        result = json.loads(capsys.readouterr().out)
        assert code == 0, result
        return result

    plan = run(visual, "outline")
    assert plan["supplement_generation_readiness"]["ready"]
    left, right = plan["planned_segments"]
    seam, = plan["recommended_seam_supplements"]
    assert seam["boundary_shots"] == [left["shot_ids"][-1], right["shot_ids"][0]]
    assert seam["required_source_shot_ids"] == left["shot_ids"] + right["shot_ids"] == shots

    request = "05_分镜/补图/请求/SUP-01.json"
    image = "05_分镜/补图/SUP-01.png"
    digest = sha256_file(tmp_path / "AST-CH-01.png")
    write_json(tmp_path / "a-other-receipt.json", {"canvas_id": "other", "uploaded_sources": {digest: "wrong"}})
    write_json(tmp_path / "b-source-receipt.json", {"canvas_id": "test", "uploaded_sources": {digest: "node1"}})
    run(visual, "build-create-request", "--target", "SUP-01@办公区", "--output-image", image,
        "--sources", "AST-CH-01@大头照,AST-CH-02.png,AST-LOC-01", "--source-roles", "正侧脸||背影||背景",
        "--prompt", "主角正侧脸，同事过肩背影，办公桌保持在画面左侧。", "--out", request)
    spec = read_json(tmp_path / request)
    assert spec["source_node_ids"] == {"AST-CH-01.png": "node1"}
    assert spec["source_assets"] == [[assets[0], "大头照"], [assets[1], "大头照"], None]
    assert spec["settings"]["model"] == "Doubao Seedream 5.0 Pro"
    args = ["--project", str(tmp_path), "--request", request, "--receipt", "test-receipt.json"]
    result = redframe_image_revision.create_cli(args)
    assert result["ok"] and result["mode"] == "preflight"
    del spec["settings"]["model"]
    write_json(tmp_path / "default-model.json", spec)
    assert redframe_image_revision.create_cli([*args[:3], "default-model.json", *args[4:]])["settings"] == result["settings"]

    Image.new("RGB", (24, 32), "tan").save(tmp_path / image)
    check = {"request_id": "VS-01", "source_shot_ids": shots, "decision": "request_supplement", "assets": assets,
             "target_state": "办公室双人站坐关系", "observation": "合成测试，两张头像与空景缺少双人站位。"}
    batch_file = tmp_path / "checks.json"
    write_json(batch_file, [check])
    run(visual, "batch-save-checks", "--input", str(batch_file))
    reg_file = tmp_path / "register.json"
    write_json(reg_file, {"artifact_id": "SUP-01", "image_path": image, "source_shot_ids": shots,
                          "request_path": "05_分镜/VS-01_视觉补充请求.json", "entity_ids": assets,
                          "roles": ["state_reference"], "state_id": "OFFICE",
                          "observation": "Synthetic image observation only",
                          "checks": {k: {"result": "pass", "observation": "Synthetic assertion only",
                                         "locator": image} for k in IMAGE_ASPECTS}})
    assert run(visual, "register-supplement", "--input", str(reg_file), "--auto-accept")["accepted"]
    package = "06_视频/R01.json"
    write_json(tmp_path / "cap.json", {"captured_at": "2026-11-27T00:00:00Z", "model": {
        "type": "video", "modelId": "doubao-seedance-2-5-260628", "label": "Doubao Seedance 2.5",
        "providerId": "volcengineArkVideo", "mode": [["imageReference:30", "videoReference:10"]],
        "durationResolutionMap": [{"duration": list(range(4, 31)), "resolution": ["480p"]}]}})
    run(cli, "init", "--revision", "R01", "--output", package, "--capability-evidence", "cap.json")
    for segment in (left, right):
        src = run(cli, "segment-source", "--shots", ",".join(segment["shot_ids"]))
        sup, = src["available_supplements"]
        assert sup["artifact_id"] == "SUP-01" and sup["covers_all_requested_shots"]
        prompt = "@图片1 主角在桌边坐定，@图片2 同事站在对面。沿用@图片3的双人站位与窗光。"
        if segment == left:
            prompt += "主角看向同事，说：“不。”"
        data = {"segment_id": segment["segment_id"], "source_shots": segment["shot_ids"],
                "duration_seconds": src["suggested_duration_seconds"], "prompt": prompt,
                "materials": [{"ref": assets[0]}, {"ref": assets[1]}, {"ref": "SUP-01"}]}
        write_json(tmp_path / "segment.json", data)
        run(cli, "put-segment", "--package", package, "--input", str(tmp_path / "segment.json"))
    status = run(cli, "status", "--package", package)
    assert status["validation_ok"] and not status["seam_warnings"]
    assert run(visual, "outline")["recommended_seam_supplements"] == []
    assert all(s["materials"][-1]["requires_face_certification"] for s in read_json(tmp_path / package)["generation_segments"])


@pytest.mark.parametrize("roles,entities,expected", [
    (["scene_background"], ["AST-LOC-01"], False),
    (["prop", "state_reference"], ["AST-LOC-01", "AST-PR-01"], False),
    (["layout", "state_reference"], ["AST-CH-01"], False),
    (["state_reference"], ["AST-CH-01"], True),
    (["state_reference"], ["AST-001"], True),
    (["character_appearance"], ["AST-LOC-01"], True),
])
def test_supplement_face_defaults(tmp_path, roles, entities, expected):
    use = {"source_shot_ids": ["S01-001"], "roles": roles, "entity_ids": entities}
    sup = {"artifact_id": "SUP-01", "revision": "R01", "path_or_url": "fixture.png", "checksum": "a"*64,
           "quality_evidence": {"source_shot_ids": use["source_shot_ids"], "uses": [use]}}
    ctx = {"project": tmp_path, "ready_assets": {}, "supplements": {"SUP-01": sup}, "product_pack": None,
           "real_product_asset_id": "AST-PR-01"}
    for options, wanted in [({}, expected), ({"requires_face_certification": not expected}, not expected)]:
        materials, _ = cli._resolve_materials(ctx, [{"ref": "SUP-01", **options}], use["source_shot_ids"])
        assert materials[0]["requires_face_certification"] is wanted


@pytest.mark.parametrize("alias,canonical,version", [
    ("Seedream 5.0", "Doubao Seedream 5.0 Pro", "5-0-pro-260428"),
    ("Seedream 5.0 Pro", "Doubao Seedream 5.0 Pro", "5-0-pro-260428"),
    ("Seedream 5.5", "Doubao Seedream 5.5", "5-5-261028"),
])
def test_image_model_aliases(alias, canonical, version):
    from scripts.core.project_kickoff import normalize_redframe_image_model
    code = f'["volcengineArkVideo","doubao-seedream-{version}"]'
    for value in (alias, canonical, code):
        assert normalize_redframe_image_model(value) == (canonical, code)
    with pytest.raises(ValueError, match="不支持的生图模型"):
        normalize_redframe_image_model('["volcengineArkVideo","other"]')


@pytest.mark.parametrize("restricted", [
    {"scope": "required_asset_outputs"}, {"outputs": {"AST-CH-01": ["大头照"]}},
])
def test_supplement_readiness_preserves_explicit_restrictions(restricted):
    from scripts.core.project_kickoff import check_supplement_generation_readiness, validate_kickoff
    kickoff = validate_kickoff({"decision_ref": "synthetic", "product": {"mode": "none"},
        "canvas": {"platform": "redframe", "target_url": "https://example.org/",
                   "target_project_id": "invalid id", "canvas_title": "进行中/双人对话/无产品"},
        "image_generation": {"provider": "redframe", "model": "Seedream 5.5", "fee_scope": "existing_quota",
                             "reference_upload_authorized": True, "authorization_ref": "synthetic", **restricted}},
        for_registration=True)
    readiness = check_supplement_generation_readiness(kickoff)
    assert not readiness["ready"] and readiness["fix_hint"]
    assert set(readiness["missing_or_blocked"]) == {"canvas.target_url", "canvas.target_project_id", "image_generation.scope"}
    assert readiness["scope"] == restricted.get("scope")
