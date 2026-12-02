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
    ("全身", (1, "全景")), ("腰上", (2, "中景")), ("膝上", (2, "中景")),
    ("大半身", (2, "中景")), ("半身", (3, "近景")), ("胸上", (3, "近景")),
    ("肩上", (3, "近景")), ("半身特写", (4, "特写")), ("高低差反打构图", None),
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
    assert "Jump Cut" in warning and "场次位置关系约束图" in warning
    segs[1]["candidate_upload_order"].append(anchor)
    warning, = scan_cross_segment_seam_issues(storyboard, segs)
    assert "Jump Cut" in warning and "场次位置关系约束图" not in warning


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
    segments = pair()
    if case not in {"time_ellipsis", "state_change", "跨场"}:
        warning, = scan_cross_segment_seam_issues(board, segments)
        assert "场次位置关系约束图" in warning and "Jump Cut" not in warning
        anchor = {"artifact_id": "SUP-01", "entity_ids": ["AST-CH-A", "B"]}
        segments[0]["materials"].append(anchor)
        segments[1]["candidate_upload_order"].append(anchor)
    assert scan_cross_segment_seam_issues(board, segments) == []


def test_xiaoguan_v1_cross_scene_same_office_and_single_mask_sup(tmp_path):
    from scripts.visual_stage_cli import _preview_segments

    chars = ["AST-01", "AST-02", "AST-04"]
    loc, bowl = "AST-06", "AST-09"
    categories = {**dict.fromkeys(chars, "CHARACTER"), loc: "LOCATION", bowl: "PRODUCT"}
    shots = [dict(shot(i, duration), source_asset_requirement_ids=[*chars, loc, bowl])
             for i, duration in enumerate([25, 12, 12, 25])]
    board = {"scenes": [{"scene_id": sc, "shots": rows} for sc, rows in
                        zip(["S02", "S03", "S04"], [shots[:2], shots[2:3], shots[3:]])]}
    ctx = dict(storyboard=board, asset_categories=categories, product_pack=None, confirmed_outputs={}, project=tmp_path)
    ids = [s["shot_id"] for s in shots]

    def registered(aid, entities):
        return {"artifact_id": aid, "quality_evidence": {"source_shot_ids": ids,
                "uses": [{"entity_ids": entities, "roles": ["state_reference"]}]}}

    mask = registered("SUP-01-R02", [chars[-1], bowl])
    preview = _preview_segments(ctx, [mask])
    assert preview["planned_segments"][1]["scene_ids"] == ["S02", "S03"]
    first, second = preview["recommended_seam_supplements"]
    for rec in (first, second):
        assert rec["room_chain_shot_ids"] == ids and rec["character_assets"] == chars
    assert second["required_source_shot_ids"] == ids[1:]
    anchor_id = "SUP-OFFICE-ANCHOR"
    assert not _preview_segments(ctx, [registered(anchor_id, [*chars, loc])])["recommended_seam_supplements"]

    segments = []
    for i, part in enumerate(preview["planned_segments"]):
        materials = [{"asset_id": c} for c in chars]
        materials.extend([{"asset_id": bowl, "role": "character", "output_id": "BOWL-FOAM-HAND"},
                          {"artifact_id": "SUP-01-R02", "entity_ids": [chars[-1], bowl]},
                          {"artifact_id": f"SUP-SB{i+2:02}", "roles": ["layout"]}])
        segments.append(dict(segment_id=part["segment_id"], source_shots=part["shot_ids"], materials=materials))

    def warnings():
        return scan_cross_segment_seam_issues(board, segments, asset_categories=categories)

    alerts = warnings()
    assert len(alerts) == 2 and all("场次位置关系约束图" in w and bowl not in w for w in alerts)
    for seg in segments:
        seg["materials"].append({"artifact_id": anchor_id, "entity_ids": [*chars, loc]})
    assert all("场次位置关系约束图" not in w for w in warnings())
    segments[1]["materials"] = [m for m in segments[1]["materials"]
                                if m.get("asset_id") != chars[-1] and chars[-1] not in m.get("entity_ids", [])]
    assert any("漏挂" in w and chars[-1] in w for w in warnings())
    for s in shots[1:3]:
        s["camera"]["framing"] = "中近景"
        s["source_asset_requirement_ids"].remove(chars[-1])
    assert all("漏挂" not in w for w in warnings())
    segments[1]["parameters"] = {"aspect_ratio": "16:9"}
    assert any("漏挂" in w for w in warnings())
    segments[1]["departed_character_ids"] = [chars[-1]]
    assert all("漏挂" not in w for w in warnings())


def test_xianqi_v1_axis_change_without_anchor_still_warns():
    assets = ["AST-CH-02", "AST-CH-03", "AST-LOC-03"]
    left, right = [dict(shot(i, framing=frame), shot_id=sid, source_asset_requirement_ids=assets)
                   for i, (sid, frame) in enumerate([("S02-003", "双人中景"), ("S02-004", "高低差反打构图")])]
    board = scene([left, right])
    segments = [{"segment_id": str(i), "source_shots": [s["shot_id"]],
                 "materials": [{"artifact_id": "SUP-01", "entity_ids": ["AST-LOC-01"]}]}
                for i, s in enumerate([left, right])]
    assert evaluate_same_scene_seam(left, right)[1] is None
    warning, = scan_cross_segment_seam_issues(board, segments)
    assert "场次位置关系约束图" in warning and "Jump Cut" not in warning
    right["source_asset_requirement_ids"] = [*assets[:2], "AST-LOC-04"]
    assert scan_cross_segment_seam_issues(board, segments) == []


def test_mask_film_constraint_vs_positive_description():
    kwargs = {"product_id": "creator-polishing-mask-2"}
    assert not scan_segment_craft_warnings("[分镜正文] 薄涂上脸。[约束] 严禁写泡沫薄膜或透明贴膜", **kwargs)
    assert scan_segment_craft_warnings("[分镜正文] 脸上敷着透明贴膜", **kwargs)


def test_status_reports_package_seams(tmp_path, monkeypatch, capsys):
    (tmp_path / "director.json").write_text(json.dumps(scene([shot(1), shot(2)])))
    pkg = {"source_storyboard": {"path": "director.json"}, "generation_segments": pair()}
    (tmp_path / "video.json").write_text(json.dumps(pkg))
    monkeypatch.setattr(cli, "validate_candidate_submission", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "load_kickoff", lambda project: {})
    assert cli.cmd_status(argparse.Namespace(project=tmp_path, package="video.json")) == 0
    assert "Jump Cut" in json.loads(capsys.readouterr().out)["seam_warnings"][0]


@pytest.mark.parametrize("material,passes", [
    (None, False),
    ({"kind": "video", "role": "state_reference", "state_id": "film"}, False),
    ({"kind": "image", "role": "layout", "state_id": "film"}, False),
    ({"kind": "image", "role": "state_reference", "state_id": "other"}, False),
    ({"kind": "image", "role": "state_reference", "state_id": "film", "source_shot_ids": ["SH-3"]}, False),
    ({"kind": "image", "role": "state_reference", "state_id": "film", "source_shot_ids": ["SH-2"]}, True),
])
def test_explicit_seam_state_needs_matching_opening_image(tmp_path, material, passes):
    from scripts.core.boundary_rules import validate_generation_boundaries

    left = {**shot(1), "cut": {"exit": "动作完成"}}
    board = scene([left, shot(2, framing="特写"), shot(3)])
    segments = [
        {"segment_id": "A", "source_shots": ["SH-1"]},
        {"segment_id": "B", "source_shots": ["SH-2", "SH-3"],
         "same_scene_split": {"from_segment_id": "A", "reason": "event_complete", "state_id": "film",
                              "evidence": "动作完成", "source_boundary": {
                                  "shot_id": "SH-1", "field": "cut.exit", "quote": "动作完成"}},
         "materials": [material] if material else []},
    ]
    issues = scan_cross_segment_seam_issues(board, segments)
    assert any("state_reference" in issue for issue in issues) is not passes
    pkg = {"schema_version": "2.0", "generation_segments": segments}
    if passes:
        assert validate_generation_boundaries(pkg, board, tmp_path)["same_scene_boundaries_checked"] == 1
    else:
        with pytest.raises(ValueError, match="state_reference"):
            validate_generation_boundaries(pkg, board, tmp_path)


@pytest.mark.parametrize("source", ["source_narrative", "manifest", "current_manifest", "unavailable"])
def test_package_seams_load_historical_asset_categories(tmp_path, source):
    shots = [dict(shot(i), source_asset_requirement_ids=["AST-01", "AST-02", "AST-06"]) for i in (1, 2)]
    board = {"scenes": [{"scene_id": str(i), "shots": [s]} for i, s in enumerate(shots)]}
    (tmp_path / "director.json").write_text(json.dumps(board))
    pkg = {"source_storyboard": {"path": "director.json"}, "generation_segments": [
        {"source_shots": [s["shot_id"]], "segment_id": str(i)} for i, s in enumerate(shots)]}
    narrative = {"asset_requirements": [
        {"asset_id": aid, "category": cat} for aid, cat in zip(shots[0]["source_asset_requirement_ids"],
                                                              ["PERSON", "CHARACTER", "ENVIRONMENT"])]}
    (tmp_path / "story.json").write_text(json.dumps(narrative))
    if source == "source_narrative":
        pkg[source] = {"path": "story.json"}
    else:
        pkg["source_narrative"] = {"path": "missing.json"}
        manifest = tmp_path / "00_管理" / "artifact-manifest.json"
        if source == "current_manifest":
            manifest = tmp_path / "00_项目管理" / "artifact_manifest.json"
        manifest.parent.mkdir()
        manifest.write_text(json.dumps({"artifacts": [{"logical_id": "narrative.package", "status": "current",
                                                        "path_or_url": "story.json"}]})
                            if source != "unavailable" else "{")
    warnings = cli._package_seam_warnings(tmp_path, pkg)
    if source == "unavailable":
        assert not warnings
    else:
        warning, = warnings
        assert "场次位置关系约束图" in warning and "Jump Cut" in warning


@pytest.mark.parametrize("roles,valid", [(["spatial_anchor"], True), (["product_face_effect"], False),
                                         (["scene_background", "prop"], False)])
def test_shared_sha_with_different_supplement_ids(roles, valid):
    segments = pair()
    for i, key in enumerate(["materials", "candidate_upload_order"]):
        segments[i][key].append({"artifact_id": f"SUP-{i}", "sha256": "a"*64, "roles": roles,
                                 "entity_ids": ["AST-CH-A", "B"]})
    warning, = scan_cross_segment_seam_issues(scene([shot(1), shot(2)]), segments)
    assert ("场次位置关系约束图" not in warning) == valid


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
        if i == 3:
            row["cut"]["cut_hints"] = ["event_complete"]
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
    assert [(m["mode"], m["roles"]) for m in seam["recommended_modes"]] == [
        ("scene_position_map", ["layout", "spatial_anchor"]), ("featureless_layout_anchor", ["layout", "state_reference"])]
    assert all("平视主导机位" in m["composition"] and "scene_states" in m["composition"]
               for m in seam["recommended_modes"])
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

    for inputs, expected_files in [([], []), (["--sources", ""], []),
            (["--sources", "AST-LOC-01"], ["AST-LOC-01.png"]),
            (["--sources", "AST-LOC-01", "--source-roles", "家具方位"], ["AST-LOC-01.png"])]:
        reply = run(visual, "build-create-request", "--target", "SUP-01@位置图", "--output-image", image,
                    "--prompt", "俯斜视全屋位置关系图", "--out", request, *inputs)
        spec = read_json(tmp_path / request)
        assert spec["source_files"] == expected_files and spec["source_assets"] == [None] * len(expected_files)
        expected_roles = ["家具方位" if "--source-roles" in inputs else "全屋空间与家具方位"] if expected_files else []
        assert spec["source_roles"] == expected_roles
        assert "--apply" in reply["next_command"] and redframe_image_revision.create_cli(args)["ok"]

    Image.new("RGB", (24, 32), "tan").save(tmp_path / image)
    check = {"request_id": "VS-01", "source_shot_ids": shots, "decision": "request_supplement", "assets": assets,
             "roles": ["layout", "spatial_anchor"], "target_state": "办公室双人站坐关系", "observation": "合成测试，两张头像与空景缺少双人站位。"}
    batch_file = tmp_path / "checks.json"
    write_json(batch_file, [check])
    run(visual, "batch-save-checks", "--input", str(batch_file))
    reg_file = tmp_path / "register.json"
    write_json(reg_file, {"artifact_id": "SUP-01", "image_path": image, "source_shot_ids": shots,
                          "request_path": "05_分镜/VS-01_视觉补充请求.json", "entity_ids": assets,
                          "state_id": "OFFICE",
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
        prompt = "@图片1 主角在桌边坐定，@图片2 同事站在对面。@图片3 仅约束人物与家具方位，禁止将俯视示意图或素体人偶拍进成片镜头。"
        if segment == left:
            prompt += "主角看向同事，说：“不。”"
        data = {"segment_id": segment["segment_id"], "source_shots": segment["shot_ids"],
                "duration_seconds": src["suggested_duration_seconds"], "prompt": prompt,
                "materials": [{"ref": assets[0]}, {"ref": assets[1]}, {"ref": "SUP-01"}]}
        if segment == right:
            data["physical_continuity"] = {
                "from_segment_id": left["segment_id"], "permitted_change": "同事由中景切入特写",
                "props": {"status": "no_visual_needed", "previous_state": "物品留在桌面",
                          "current_state": "物品仍在桌面", "basis": "两镜同一张桌，桌上的物品位置不变"},
            }
        write_json(tmp_path / "segment.json", data)
        run(cli, "put-segment", "--package", package, "--input", str(tmp_path / "segment.json"))
    status = run(cli, "status", "--package", package)
    assert status["validation_ok"] and not status["seam_warnings"] and not status["craft_warnings"]
    assert run(visual, "outline")["recommended_seam_supplements"] == []
    assert all(not s["materials"][-1]["requires_face_certification"] for s in read_json(tmp_path / package)["generation_segments"])


def test_selected_video_registers_and_adopts_ready_ranges_with_exact_voice(tmp_path, capsys):
    from scripts import visual_stage_cli as visual
    from scripts.core import artifacts
    from scripts.core.io import read_json, write_json
    from scripts.core.manifest_store import voice_reference_manifest_path
    from scripts.core.project_state import load_project_state, write_project_state

    _, shots = office_project(tmp_path)
    project = ["--project", str(tmp_path)]
    selected = [shots[0], shots[2]]
    checks = tmp_path / "checks.json"
    write_json(checks, [{"request_id": f"VS-0{i}", "source_shot_ids": [shot],
                         "decision": "no_supplement", "observation": "合成测试，当前镜已有足够参考。"}
                        for i, shot in enumerate(selected, 1)])
    assert visual.main(["batch-save-checks", *project, "--input", str(checks)]) == 0
    capsys.readouterr()
    assert cli.main(["segment-source", *project, "--shots", ",".join(shots[:3])]) == 0
    readiness = json.loads(capsys.readouterr().out)["visual_readiness"]
    assert [readiness[shot]["ready"] for shot in shots[:3]] == [True, False, True]
    assert shots[1] in readiness[shots[1]]["blockers"][0]

    wave = tmp_path / "voice.wav"
    wave.write_bytes(b"synthetic approved voice snapshot bytes")
    write_json(voice_reference_manifest_path(tmp_path), {"assignments": [{
        "character_id": "CHR-A", "status": "current", "confirmed_by_user": True, "approval_ref": "fixture",
        "authorization": {"status": "authorized"}, "snapshot_path": wave.name, "sha256": artifacts.digest(wave),
    }]})
    manifest = artifacts.load_manifest(tmp_path)
    manifest["artifacts"].append({"artifact_id": "ART-VOICE-CHR-A", "logical_id": "voice.character.CHR-A",
        "type": "voice_reference", "status": "current", "revision": "", "path_or_url": wave.name,
        "user_approved": True, "confirmation_ref": "fixture", "depends_on": []})
    artifacts.save_manifest(tmp_path, manifest)
    state = load_project_state(tmp_path)
    state["current_artifacts"].append("ART-VOICE-CHR-A")
    write_project_state(tmp_path, state)

    package = tmp_path / "video.json"
    source = {"artifact_id": "DIR-R01", "revision": "R01", "path": "03_导演/R01.json"}
    candidate = {"schema_version": "2.0", "revision": "R01", "source_storyboard": source,
                 "scope": {"type": "partial_in_progress"}, "audio_policy": "voice_reference",
                 "generation_segments": []}
    write_json(package, candidate)
    input_path = tmp_path / "segment.json"
    for i, shot in enumerate(selected):
        write_json(input_path, {"segment_id": f"SEG-0{i + 1}", "source_shots": [shot],
                                "duration_seconds": 6.125 if i == 0 else 5,
                                "prompt": "主角说：“不。”" if i == 0 else "同事抬眼。"})
        assert cli.main(["put-segment", *project, "--package", package.name, "--input", str(input_path)]) == 0
    register = ["register", *project, "--package", package.name, "--artifact-id", "VID-R01",
                "--selected-shots", ",".join(selected)]
    before = package.read_bytes()
    middle_check = tmp_path / "05_分镜/VS-02_视觉补充请求.json"
    original_check = middle_check.read_bytes()
    middle_check.unlink()
    with pytest.raises(ValueError, match=shots[2]):
        cli.main(register)
    assert package.read_bytes() == before
    middle_check.write_bytes(original_check)
    assert cli.main(register) == 0
    pkg = read_json(package)
    assert pkg["scope"]["type"] == "selected_ranges"
    assert shots[1] in pkg["scope"]["omitted_shot_ids"]
    assert [span["edit_range_seconds"] for span in pkg["scope"]["independent_ranges"]] == [[0, 6.125], [12.125, 17.125]]
    first = pkg["generation_segments"][0]
    assert first["duration_seconds"] == 7
    assert first["edit_out_seconds"] == first["target_edit_duration_seconds"] == 6.125
    snapshot, = pkg["source_voice_references"]
    assert snapshot["sha256"] == artifacts.digest(wave)
    entry = next(row for row in artifacts.load_manifest(tmp_path)["artifacts"] if row["artifact_id"] == "VID-R01")
    assert entry["depends_on"] == ["storyboard.package", "visual.asset.manifest", "voice.character.CHR-A"]
    assert cli.main(["status", *project, "--package", package.name]) == 0

    middle_check.unlink()
    with pytest.raises(ValueError, match=shots[2]):
        artifacts.adopt_initial_package(tmp_path, "VID-R01", "synthetic selected scope approval")
    middle_check.write_bytes(original_check)
    original_voice = wave.read_bytes()
    wave.write_bytes(b"changed snapshot")
    with pytest.raises(ValueError, match="voice.character.CHR-A"):
        artifacts.adopt_initial_package(tmp_path, "VID-R01", "synthetic selected scope approval")
    wave.write_bytes(original_voice)
    assert artifacts.adopt_initial_package(tmp_path, "VID-R01", "synthetic selected scope approval")["artifact"]["status"] == "current"

    args = argparse.Namespace(revision="R02", reason="局部返修")
    baseline = {"path_or_url": package.name}
    last = pkg["generation_segments"][-1]
    replacement = {**last, "source_shots": [{"shot_id": selected[-1]}]}
    patch = {"segments": [replacement], "remove_segment_ids": [first["segment_id"]]}
    write_json(tmp_path / "patch.json", patch)
    assert cli.main(["patch-revision", *project, "--revision", "R02", "--out", "video-next.json",
                     "--patch-json", str(tmp_path / "patch.json"), "--reason", args.reason]) == 0
    updated = read_json(tmp_path / "video-next.json")
    assert updated["generation_segments"][0]["source_shots"] == [selected[-1]]
    scope = updated["scope"]
    assert scope["type"] == "selected_ranges" and scope["unwritten_shot_ids"] == []
    assert scope["independent_ranges"] == [{"segment_ids": [last["segment_id"]], "shot_ids": [selected[-1]],
                                            "edit_range_seconds": [12, 17]}]
    with pytest.raises(ValueError, match="缺当前导演镜号"):
        cli._patch_video(tmp_path, pkg, {"segments": [{**replacement, "source_shots": [{"shot_id": "unknown"}]}]},
                         args, baseline)
    outside = {"segments": [{"segment_id": "extra", "source_shot_ids": [shots[1]], "prompt": "他转头。",
                             "duration_seconds": 5}]}
    with pytest.raises(ValueError, match="超出原已采用选区"):
        cli._patch_video(tmp_path, pkg, outside, args, baseline)
    args.selected_shots = ",".join(shots[:3])
    expanded, _, _ = cli._patch_video(tmp_path, pkg, outside, args, baseline)
    assert expanded["scope"]["independent_ranges"][0]["shot_ids"] == shots[:3]


@pytest.mark.parametrize("roles,entities,expected", [
    (["scene_background"], ["AST-LOC-01"], False),
    (["prop", "state_reference"], ["AST-LOC-01", "AST-PR-01"], False),
    (["layout", "state_reference"], ["AST-CH-01"], False),
    (["layout", "spatial_anchor"], ["AST-CH-01"], False),
    (["spatial_anchor", "product_face_effect"], ["AST-CH-01"], True),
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
        assert materials[0]["requires_face_certification"] is (False if "layout" in roles else wanted)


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


@pytest.mark.parametrize("framing", ["竖屏手部与礼盒近景特写", "双手捧礼盒微距特写", "手部与手机屏幕特写"])
def test_hand_object_insert_breaks_closeup_seam(framing):
    from scripts.core.segment_planner import is_cutaway_or_empty_shot
    left, right = shot(1, framing="面部微特写"), shot(2, framing=framing)
    assert is_cutaway_or_empty_shot(right)
    assert evaluate_same_scene_seam(left, right)[1] is None
    assert not is_cutaway_or_empty_shot(shot(2, framing="面部与肩部微特写"))


def test_position_map_requires_both_prompt_constraints():
    layout = {"roles": ["layout", "spatial_anchor"]}
    scope = "@图片3 仅用于锁定人物与家具相对方位。"
    exclude = "严禁将该俯视位置示意图或无五官素体人偶作为分镜镜头拍进成片。"
    for prompt in ("参考@图片3。", scope, exclude, scope + "禁止路人出现在成片镜头。"):
        warning, = scan_segment_craft_warnings(prompt, materials=[layout])
        assert "方位约束" in warning
    assert scan_segment_craft_warnings(scope + exclude, materials=[layout]) == []


def test_outline_identifies_generic_board_and_unready_request(tmp_path, monkeypatch, capsys):
    from scripts import visual_stage_cli as visual
    office_project(tmp_path)
    ctx = visual._ctx(tmp_path)
    for index, aid in enumerate(["AST-CH-01", "AST-CH-02"]):
        output = dict(ctx["confirmed_outputs"][ctx["chosen_by_ast"][aid]])
        binding = aid + "@BOARD-01"
        output["output_kind"] = "人物1×4" if index == 0 else ""
        if index:
            output["path"] = tmp_path / "人物四宫格.png"
        ctx["chosen_by_ast"][aid] = binding
        ctx["confirmed_outputs"][binding] = output
    ctx["kickoff"]["image_generation"]["scope"] = "required_asset_outputs"
    monkeypatch.setattr(visual, "_ctx", lambda _: ctx)
    assert visual.main(["outline", "--project", str(tmp_path)]) == 0
    outline = json.loads(capsys.readouterr().out)
    boards = [a for a in outline["scenes"][0]["assets"] if a["category"] == "CHARACTER"]
    assert len(boards) == 2 and all(a["layout"] == "1x4_board" and a["needs_visual_check"] for a in boards)
    assert visual.main(["build-create-request", "--project", str(tmp_path), "--target", "SUP-01",
                        "--output-image", "map.png", "--out", "request.json", "--prompt", "空间关系图"]) == 0
    reply = json.loads(capsys.readouterr().out)
    assert not reply["supplement_generation_readiness"]["ready"]
    assert "--apply" not in reply["next_command"]


@pytest.mark.parametrize("field,value", [("category", None), ("asset_id", None), ("name", None),
                                         ("category", "无效"), ("image_decision", "无效")])
def test_put_assets_explains_invalid_fields(tmp_path, field, value):
    from scripts import narrative_package as narrative
    from scripts.core.io import write_json
    office_project(tmp_path)
    item = {"asset_id": "AST-PR-01", "name": "礼盒", "category": "PROP"}
    if value is None:
        del item[field]
    else:
        item[field] = value
    write_json(tmp_path / "assets.json", [item])
    write_json(tmp_path / "draft.json", {"status": "draft"})
    with pytest.raises(ValueError, match=field):
        narrative.main(["put-assets", "--project", str(tmp_path), "--package", "draft.json",
                        "--input", str(tmp_path / "assets.json")])
    assert json.loads((tmp_path / "draft.json").read_text()) == {"status": "draft"}


def test_same_scene_earlier_props_context_and_two_tier_seam_warnings(tmp_path):
    narrative = {
        "asset_requirements": [
            {"asset_id": "AST-CH-01", "category": "CHARACTER", "name": "林母"},
            {"asset_id": "AST-LOC-01", "category": "LOCATION", "name": "餐厅"},
            {"asset_id": "AST-LOC-02", "category": "LOCATION", "name": "卧室"},
            {
                "asset_id": "AST-PR-01",
                "category": "PROP",
                "name": "双层不锈钢保温饭盒",
                "identity_constraints": ["米白外层双层保温饭盒，金属内胆"],
            },
            {
                "asset_id": "AST-PR-02",
                "category": "PROP",
                "name": "透明塑料盒沙拉",
                "image_decision": "无需独立图",
                "identity_constraints": ["透明一次性塑料餐盒"],
            },
        ]
    }
    shots = [
        {**shot(1, framing="中景"), "source_asset_requirement_ids": ["AST-CH-01", "AST-LOC-01", "AST-PR-01"],
         "action": "林母将保温饭盒放在餐桌上并揭开盒盖", "cut": {"exit": "保温饭盒已揭盖置于桌面"}},
        {**shot(2, framing="面部特写"), "source_asset_requirement_ids": ["AST-CH-01", "AST-LOC-01"],
         "action": "林母抬头望向门口"},
        {**shot(3, framing="过肩近景"), "source_asset_requirement_ids": ["AST-CH-01", "AST-LOC-01"],
         "action": "林母收回视线"},
        {**shot(4, framing="中景"), "source_asset_requirement_ids": ["AST-CH-01", "AST-LOC-02"],
         "action": "林母走入卧室"},
    ]
    board = {"scenes": [{"scene_id": "S01", "shots": shots[:3]}, {"scene_id": "S02", "shots": shots[3:]}]}
    ctx = {
        "project": tmp_path,
        "storyboard": board,
        "narrative": narrative,
        "ready_assets": {"AST-PR-01": ["AST-PR-01@PROP_MAIN"]},
        **cli._shot_index(board),
    }
    earlier = cli._build_same_scene_earlier_props(ctx, ["SH-3"])
    assert len(earlier) == 1
    assert earlier[0]["asset_id"] == "AST-PR-01"
    assert earlier[0]["binding"] == "AST-PR-01@PROP_MAIN"
    assert earlier[0]["in_current_shots"] is False
    assert earlier[0]["last_seen_shot"] == "SH-1"
    assert earlier[0]["last_action"] == "保温饭盒已揭盖置于桌面"
    assert earlier[0]["state_source"] == "director_plan"
    assert cli._build_same_scene_earlier_props(ctx, ["SH-4"]) == []

    seg1 = {
        "segment_id": "SEG-01",
        "source_shots": ["SH-1"],
        "materials": [{"asset_id": "AST-CH-01"}, {"asset_id": "AST-PR-01", "role": "prop"}],
        "prompt": "[分镜正文]\n中景：林母把双层不锈钢保温饭盒放到餐桌上并揭盖。\n[声音]\n<桌面轻响>，无 BGM。",
    }
    # Desktop completely out of frame & no mention -> 0 prop warnings
    seg2_offscreen = {
        "segment_id": "SEG-02",
        "source_shots": ["SH-2"],
        "materials": [{"asset_id": "AST-CH-01"}],
        "prompt": "[分镜正文]\n面部特写：林母抬头望向玄关方向，神情克制。\n[声音]\n<室内安静底声>，无 BGM。",
    }
    assert scan_cross_segment_seam_issues(board, [seg1, seg2_offscreen], narrative=narrative) == []

    # 2 cuts later: [声音] mentions generic "饭盒" -> Tier 2 check reminder (even if a layout map carries AST-PR-01 in entity_ids)
    seg3_audio_generic = {
        "segment_id": "SEG-03",
        "source_shots": ["SH-3"],
        "materials": [
            {"asset_id": "AST-CH-01"},
            {"artifact_id": "SUP-05", "role": "layout", "roles": ["layout", "spatial_anchor"],
             "entity_ids": ["AST-CH-01", "AST-PR-01"], "path": "05_分镜/SUP-05_位置关系图.png"},
        ],
        "prompt": "[分镜正文]\n过肩近景：林母垂眸轻叹。\n[声音]\n<塑料饭勺轻碰饭盒边声>，无 BGM。",
    }
    w_tier2 = scan_cross_segment_seam_issues(board, [seg1, seg2_offscreen, seg3_audio_generic], narrative=narrative)
    assert any("SEG-03 提及「饭盒」" in w and "AST-PR-01（双层不锈钢保温饭盒）" in w and "AST-PR-02" not in w and "排除纯画外音" in w for w in w_tier2)

    # Visual body explicitly mentions "保温饭盒" without mounting AST-PR-01 -> Tier 1 missing-prop reminder
    seg3_visual_exact = {
        "segment_id": "SEG-03",
        "source_shots": ["SH-3"],
        "materials": [{"asset_id": "AST-CH-01"}],
        "prompt": "[分镜正文]\n过肩近景：林母伸手将桌上的保温饭盒往中间推了推。\n[声音]\n<室内底声>，无 BGM。",
    }
    w_tier1 = scan_cross_segment_seam_issues(board, [seg1, seg2_offscreen, seg3_visual_exact], narrative=narrative)
    assert any("SEG-03 正文提及前序同空间道具 AST-PR-01（双层不锈钢保温饭盒），疑似漏挂该道具母图" in w for w in w_tier1)

    # Different physical space (SH-4 bedroom) -> chain broken, 0 prop warning
    seg4_other_room = {
        "segment_id": "SEG-04",
        "source_shots": ["SH-4"],
        "materials": [{"asset_id": "AST-CH-01"}],
        "prompt": "[分镜正文]\n中景：林母走进卧室想起刚才的保温饭盒。\n[声音]\n<脚步声>，无 BGM。",
    }
    assert scan_cross_segment_seam_issues(board, [seg1, seg2_offscreen, seg4_other_room], narrative=narrative) == []
