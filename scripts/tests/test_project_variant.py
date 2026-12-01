"""Finalized variants preserve source bytes and bind writes to a registered copy."""
from pathlib import Path
from contextlib import nullcontext
from copy import deepcopy
from unittest.mock import Mock
import sys

from scripts import redframe_variant_canvas as seed_cli

import pytest

from scripts import stage_context_cli as cli
from scripts.core.io import read_json, sha256_file, sha256_json, write_json
from scripts.core.project_kickoff import REQUEST_PATH, resolve_canvas_file, validate_kickoff
from scripts.core.project_variant import MANIFEST, SEED_RECEIPT, VARIANT, fork_variant, preview_variant, prune_canvas_for_variant

URL = "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId="
MAPPING = dict(schema_version="1.0", label="换角", notes="",
               replacements=[dict(asset_id="AST-01", kind="character", direction="短发")],
               dialogue_ids=["D1"], reframe_shot_ids=["S3"])


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    kickoff = dict(decision_ref="确认", creation=dict(workflow="creative", creative_scope="剧情", target_duration_seconds=30),
                   product=dict(mode="none"), canvas=dict(platform="redframe", model="m", aspect_ratio="9:16",
                   resolution="480p", target_project_id="proj1", target_url=URL + "old", canvas_title="定稿/故事/碳酸"))
    write_json(root / REQUEST_PATH, {"project_name": "source", "kickoff": kickoff})
    shots = [dict(shot_id=f"S{i}", source_asset_requirement_ids=["AST-01"] if i == 1 else [],
                  audio={"dialogue": [{"dialogue_id": "D1"}] if i == 2 else []}) for i in range(1, 5)]
    entries = []
    for lid, doc in [
        ("narrative.package", {"asset_requirements": [{"asset_id": "AST-01"}]}),
        ("storyboard.package", {"scenes": [{"shots": shots}]}),
        ("video.prompt", {"generation_segments": [
            dict(segment_id="A", source_shots=["S1"], prompt=""),
            dict(segment_id="B", source_shots=["S4"], prompt="使用 AST-01@BRD"),
            dict(segment_id="C", source_shots=["S4"], prompt="AST-010 X-AST-01"),
        ]}),
    ]:
        path = root / (lid + ".json")
        write_json(path, doc)
        entries.append(dict(artifact_id=lid, logical_id=lid, revision="R01", checksum=sha256_file(path),
                            path_or_url=path.name, status="current", type=lid))
    for ident, shot, asset in [("01", "S1", "AST-01"), ("SB1", "S4", "AST-01"), ("02", "S2", "AST-02"), ("03", "S4", "AST-02")]:
        request = dict(request_id="VS-" + ident, source_shot_ids=[shot], existing_references=[{"ref_id": asset + "@BRD"}])
        write_json(root / f"05_分镜/VS-{ident}_视觉补充请求.json", request)
    write_json(root / MANIFEST, {"schema_version": "1.0", "artifacts": entries})
    for name in ("root.lock", "06_视频/片段/a", "06_视频/草稿回读/b", "99_历史与废弃/c"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"excluded")
    (root / "image").write_bytes(b"image")
    (root / "linked-image").symlink_to(root / "image")
    return root


def tree(root):
    return {p.relative_to(root): sha256_file(p) if p.is_file() else None for p in root.rglob("*")}


def test_read_only_impact(source, tmp_path):
    before = tree(tmp_path)
    report = preview_variant(source, MAPPING)
    assert tree(tmp_path) == before
    impact = report["impact"]
    assert impact["affected_shots"] == {"S1": ["AST-01"], "S2": ["D1"], "S3": ["reframe"]}
    assert impact["segments"] == {"A": "redo", "B": "redo", "C": "reuse"}
    assert impact["supplements"] == {"SUP-01": "redo", "SUP-SB1": "review", "SUP-02": "review", "SUP-03": "reuse"}
    assert impact["assets_to_redo"][0]["tasks"] == ["1×4 角色设定拼板", "人脸认证"]
    assert [row[0] for row in impact["ordered_stage_hints"]] == [
        "creative-director", "storyboard-planner", "asset-image-assistant", "storyboard-director", "voiceover-to-video-script"]


@pytest.mark.parametrize("change", [
    {"replacements": [{"asset_id": "AST-404", "kind": "prop", "direction": "修改"}]},
    {"replacements": [{"asset_id": "AST-01", "kind": "other", "direction": "修改"}]},
    {"replacements": [{"asset_id": "AST-01", "kind": "scene"}]}, {"dialogue_ids": ["absent"]},
    {"reframe_shot_ids": ["absent"]}, {"schema_version": "2"},
])
def test_mapping_rejects_unknown_ids_or_invalid_schema(source, change):
    with pytest.raises(ValueError):
        preview_variant(source, {**MAPPING, **change})


def test_fork_copy_and_registration(source, tmp_path):
    write_json(source / SEED_RECEIPT, {"canvasId": "old"})
    write_json(source / "06_视频/画布交付回执.json", {"target_url": URL + "old"})
    request = read_json(source / REQUEST_PATH)
    request["kickoff"]["image_generation"] = dict(
        provider="redframe", model="Seedream 5.5", scope="required_assets_and_supplements",
        authorization_ref="源项目", reference_upload_authorized=True, fee_scope="existing_quota")
    write_json(source / REQUEST_PATH, request)
    before = tree(source)
    dest = tmp_path / "variant"
    fork_variant(source, MAPPING, dest)
    req = read_json(dest / REQUEST_PATH)
    assert req["project_name"] == dest.name
    assert "image_generation" not in req["kickoff"]
    assert not (dest / "06_视频/画布交付回执.json").exists()
    canvas = req["kickoff"]["canvas"]
    assert canvas["variant_of_canvas"] == dict(target_url=URL + "old", target_project_id="proj1", canvas_file="画布1.json")
    assert canvas["variant_canvas_confirmed"] is False
    assert read_json(dest / VARIANT)["source_manifest_sha256"] == sha256_file(source / MANIFEST)
    with pytest.raises(ValueError, match="尚未登记"):
        resolve_canvas_file(canvas)
    for rel in [SEED_RECEIPT, "root.lock", "06_视频/片段", "06_视频/草稿回读", "99_历史与废弃"]:
        assert not (dest / rel).exists()
    for path in dest.rglob("*"):
        rel = path.relative_to(dest)
        if path.is_file() and rel not in (Path(REQUEST_PATH), VARIANT):
            assert not path.is_symlink() and sha256_file(path) == before[rel]
    with pytest.raises(cli.context.StageContextError, match="保留当前画布"):
        cli.context.kickoff_project(dest, request["kickoff"])
    cmd = ["set-canvas", "--project", str(dest), "--target-url", URL + "new"]
    with pytest.raises(cli.context.StageContextError, match="源画布"):
        cli.main(cmd + ["--canvas-file", "画布1.json"])
    with pytest.raises(cli.context.StageContextError, match="canvasId"):
        cli.main(["set-canvas", "--project", str(dest), "--target-url", URL + "old", "--canvas-file", "画布2.json"])
    assert cli.main(cmd + ["--canvas-file", "画布2.json"]) == 0
    assert resolve_canvas_file(read_json(dest / REQUEST_PATH)["kickoff"]["canvas"]) == "画布2.json"
    with pytest.raises(cli.context.StageContextError, match="同时提供"):
        cli.main(["set-canvas", "--project", str(dest), "--target-url", URL + "another"])
    with pytest.raises(FileExistsError):
        fork_variant(source, MAPPING, dest)
    with pytest.raises(ValueError):
        fork_variant(source, MAPPING, source / "inside")
    assert before == tree(source)


@pytest.mark.parametrize("filename", ["../x.json", "a/b.json", "a\\b.json", "canvas", "x..y.json"])
def test_kickoff_filename(source, filename):
    kickoff = read_json(source / REQUEST_PATH)["kickoff"]
    kickoff["canvas"]["canvas_file"] = filename
    with pytest.raises(ValueError, match="canvas_file"):
        validate_kickoff(kickoff)


def test_skill_contract():
    root = Path(__file__).resolve().parents[2] / "skills/finalized-variant"
    assert read_json(root / "knowledge-profile.json") == dict(schema_version="1.0", skill=root.name, topics=[], professional_methods=[])
    assert read_json(root / "templates/variant-mapping.json")["schema_version"] == "1.0"
    skill = (root / "SKILL.md").read_text()
    assert all(token in skill for token in ("--preview", "--canvas-file", "用户确认", "授权", "modules/variant-method.md"))


def test_cli_fork_and_doctor(source, tmp_path):
    mapping_file = tmp_path / "mapping.json"
    write_json(mapping_file, MAPPING)
    args = cli.parser().parse_args(["fork-variant", "--source", str(source), "--mapping", str(mapping_file),
                                    "--canvas-file", "新画布.json", "--label", "新景", "--preview"])
    plan = cli.cmd_fork_variant(args)
    dest = Path(plan["dest"])
    assert dest.name.startswith("source_变体_新景_") and not dest.exists()
    args.preview = False
    cli.cmd_fork_variant(args)
    doctor_args = cli.parser().parse_args(["doctor", "--project", str(dest)])
    diagnostics = cli.cmd_doctor(doctor_args)["variant_diagnostics"]
    assert diagnostics["confirmed"] is False and "--canvas-file '新画布.json'" in diagnostics["fix_hint"]
    assert "pending_live_checks" not in diagnostics
    cli.main(["set-canvas", "--project", str(dest), "--target-url", URL + "new", "--canvas-file", "新画布.json"])
    doctor = cli.cmd_doctor(doctor_args)
    hint = doctor["variant_diagnostics"]["fix_hint"]
    assert "redframe_variant_canvas.py seed" in hint and hint in doctor["actionable_fixes"]
    receipt = dict(canvasId="new", canvas_file="新画布.json", target_sha256="a" * 64, dry_run=False)
    write_json(dest / SEED_RECEIPT, {**receipt, "canvasId": "previous"})
    assert cli.cmd_doctor(doctor_args)["variant_diagnostics"]["fix_hint"] == hint
    write_json(dest / SEED_RECEIPT, receipt)
    doctor = cli.cmd_doctor(doctor_args)
    assert doctor["variant_diagnostics"]["fix_hint"] is None and hint not in doctor["actionable_fixes"]


def test_stale_or_unconfirmed_frozen_canvas_rejected(source):
    from scripts.redframe_draft import plan_canvas_file
    req = read_json(source / REQUEST_PATH)
    canvas = req["kickoff"]["canvas"]
    plan = {k: canvas[k] for k in ("target_url", "target_project_id")}
    with pytest.raises(ValueError, match="目标画布"):
        plan_canvas_file(source, {**plan, "canvas_file": "画布2.json"})
    canvas.update(variant_of_canvas={**plan, "canvas_file": "画布1.json"}, canvas_file="画布2.json")
    write_json(source / REQUEST_PATH, req)
    with pytest.raises(ValueError, match="尚未登记"):
        plan_canvas_file(source, plan)
    canvas.update(target_url=URL + "new", variant_canvas_confirmed=True)
    write_json(source / REQUEST_PATH, req)
    with pytest.raises(ValueError, match="目标画布"):
        plan_canvas_file(source, plan)
    plan.update(target_url=canvas["target_url"])
    assert plan_canvas_file(source, plan) == "画布2.json"
    with pytest.raises(ValueError, match="目标画布"):
        plan_canvas_file(source, {**plan, "canvas_file": "画布1.json"})


def test_preview_cli_performs_no_filesystem_writes(source, tmp_path):
    """Audit attempted writes, including temporary files removed before the command exits."""
    import subprocess
    import sys

    mapping_file = tmp_path / "mapping.json"
    write_json(mapping_file, MAPPING)
    program = """
import os, sys
from scripts import stage_context_cli

def readonly(event, args):
    mutations = {'os.mkdir', 'os.rename', 'os.remove', 'os.rmdir', 'os.link', 'os.symlink',
                 'os.chmod', 'os.truncate', 'os.utime'}
    if event in mutations or (event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)):
        raise AssertionError(f'Preview attempted a write: {event} {args}')

sys.addaudithook(readonly)
raise SystemExit(stage_context_cli.main(sys.argv[1:]))
"""
    subprocess.run([sys.executable, "-B", "-c", program, "fork-variant", "--preview", "--source", str(source),
                    "--mapping", str(mapping_file)], check=True, capture_output=True,
                   cwd=Path(__file__).resolve().parents[2])


@pytest.fixture
def graph():
    return dict(nodes=[dict(id="a", type="image", data={"faceCertification": {"ok": True}}),
                       dict(id="b", type="remote-videoNode"), dict(id="c", type="remote-videoGenerationNode")],
                edges=[dict(source="a", target="a"), dict(source="a", target="b"), dict(source="c", target="a")],
                viewport={"zoom": 2}, toonflowCanvas=True)


def test_prune(graph):
    original = deepcopy(graph)
    pruned, stats = prune_canvas_for_variant(graph)
    assert pruned == {**original, "nodes": original["nodes"][:1], "edges": original["edges"][:1]}
    assert stats == dict(before_nodes=3, after_nodes=1, before_edges=3, after_edges=1,
                         removed_node_ids=["b", "c"], before_by_type={n["type"]: 1 for n in graph["nodes"]},
                         after_by_type={"image": 1}, face_certified_nodes=1)
    pruned["nodes"][0]["data"]["faceCertification"].clear()
    pruned["viewport"].clear()
    assert graph == original


@pytest.mark.parametrize("case", ["missing_origin", "unconfirmed", "same_file", "occupied", "dry_run",
                                   "success", "source_changed", "wrong_ids", "lost_edges"])
def test_seed(source, graph, monkeypatch, case):
    request = read_json(source / REQUEST_PATH)
    canvas = request["kickoff"]["canvas"]
    if case != "missing_origin":
        canvas.update(variant_of_canvas=dict(target_project_id="proj1", target_url=URL + "old", canvas_file="画布1.json"),
                      variant_canvas_confirmed=case != "unconfirmed", target_url=URL + "new",
                      canvas_file="画布1.json" if case == "same_file" else "画布2.json")
    write_json(source / REQUEST_PATH, request)
    empty = {**graph, "nodes": [], "edges": []}
    pruned, stats = prune_canvas_for_variant(graph)
    target = Mock()
    target.read_canvas.side_effect = [graph if case == "occupied" else empty, empty if case == "wrong_ids" else pruned]
    if case == "lost_edges":
        target.read_canvas.side_effect = [empty, {**pruned, "edges": []}]
    origin = Mock()
    origin.read_canvas.side_effect = [graph, empty if case == "source_changed" else graph]
    opener = Mock(return_value=nullcontext(target))
    factory = Mock(return_value=origin)
    monkeypatch.setattr(seed_cli, "open_workspace", opener)
    monkeypatch.setattr(seed_cli, "RedframeWorkspace", factory)
    monkeypatch.setitem(sys.modules, "headless_edge", Mock())
    errors = dict(missing_origin="variant_of_canvas", unconfirmed="尚未登记", same_file="不能与源画布相同",
                  occupied="非空", source_changed="SHA256", wrong_ids="回读节点", lost_edges="回读节点")
    if case in errors:
        with pytest.raises(ValueError, match=errors[case]):
            seed_cli.seed(source)
    else:
        receipt = seed_cli.seed(source, dry_run=case == "dry_run")
        assert receipt["stats"] == stats and receipt["canvasId"] == "new" and receipt["canvas_file"] == "画布2.json"
        assert receipt["source_sha256"] == sha256_json(graph)
        assert receipt["target_before_sha256"] == sha256_json(empty)
        factory.assert_called_once_with(target.page, "proj1", canvas_file="画布1.json")
    if case in ("missing_origin", "unconfirmed", "same_file"):
        opener.assert_not_called()
    if case in ("success", "source_changed", "wrong_ids", "lost_edges"):
        target.write_canvas.assert_called_once_with(empty, pruned)
        assert origin.read_canvas.call_count == target.read_canvas.call_count == 2
    else:
        target.write_canvas.assert_not_called()
    if case == "success":
        assert read_json(source / SEED_RECEIPT) == receipt
        assert receipt["target_sha256"] == sha256_json(pruned)
        assert receipt["source_after_sha256"] == receipt["source_sha256"]
    else:
        assert not (source / SEED_RECEIPT).exists()
