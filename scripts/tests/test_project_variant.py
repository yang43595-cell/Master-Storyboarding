"""Finalized variants preserve source bytes and bind writes to a registered copy."""
from pathlib import Path
from contextlib import nullcontext
from copy import deepcopy
from unittest.mock import Mock
import sys

from scripts import redframe_variant_canvas as seed_cli

import pytest

from scripts import stage_context_cli as cli
from scripts.core import acceptance_rules, revision_control
from scripts.core.asset_refs import MASTER_DIR, confirmed_images
from scripts.core.io import read_json, sha256_file, sha256_json, write_json
from scripts.core.project_kickoff import REQUEST_PATH, resolve_canvas_file, validate_kickoff
from scripts.core.project_state import load_project_state, write_project_state
from scripts.core.project_variant import (
    MANIFEST, RECREATION_GROUPS, SEED_INTENT, SEED_RECEIPT, VARIANT, fork_variant, preview_variant, prune_canvas_for_variant,
)
from scripts.core.recreation_segments import PLAN, PROMPTS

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
    manifest = read_json(source / MANIFEST)
    manifest["artifacts"][0]["user_approved"] = True
    write_json(source / MANIFEST, manifest)
    state = load_project_state(source)
    state.update(project_status="finalized", finalization={"record_path": "项目定稿记录.md"},
                 current_artifacts=["narrative.package"], user_confirmations=[
                     {"kind": "package-adoption", "scope": "artifact", "status": "user-confirmed",
                      "artifact_ids": ["narrative.package"]},
                     {"kind": "final-edit-confirmation", "status": "user-confirmed"},
                 ])
    write_project_state(source, state)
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
    variant = read_json(dest / VARIANT)
    assert variant["source_manifest_sha256"] == sha256_file(source / MANIFEST)
    assert variant["source_closure"] == {
        "project_status": "finalized", "finalization": {"record_path": "项目定稿记录.md"},
        "final_edit_confirmations": [{"kind": "final-edit-confirmation", "status": "user-confirmed"}],
    }
    assert load_project_state(dest)["project_status"] == "active"
    assert load_project_state(dest)["finalization"] is None
    assert load_project_state(dest)["current_artifacts"] == []
    assert variant["pending_artifacts"]["video.prompt"]["segments"] == {"A": "redo", "B": "redo"}
    with pytest.raises(ValueError, match="尚未登记"):
        resolve_canvas_file(canvas)
    for rel in [SEED_RECEIPT, "root.lock", "06_视频/片段", "06_视频/草稿回读", "99_历史与废弃"]:
        assert not (dest / rel).exists()
    for path in dest.rglob("*"):
        rel = path.relative_to(dest)
        if (path.is_file() and rel not in (Path(REQUEST_PATH), VARIANT, MANIFEST)
                and path.name not in {"project_state.json", "project_state.md"}):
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
    assert revision_control.inspect_change(dest, ["narrative.package"])["tier"] == "T2"
    with pytest.raises(ValueError, match="语义变更"):
        revision_control.open_change(dest, logical_ids=["narrative.package"], change_id="R02", tier="T0", reason="返修")
    assert revision_control.open_change(dest, logical_ids=["narrative.package"], change_id="R02", tier="T2",
                                        reason="返修")["state"] == "committed"
    assert before == tree(source)


def test_fork_inherits_only_exact_autonomous_adoption(source, tmp_path):
    manifest = read_json(source / MANIFEST)
    _, entry, _ = manifest["artifacts"]
    doc = read_json(source / entry["path_or_url"])
    doc["status"] = "confirmed"
    write_json(source / entry["path_or_url"], doc)
    entry.update(checksum=sha256_file(source / entry["path_or_url"]), user_approved=False)
    write_json(source / MANIFEST, manifest)
    state = load_project_state(source)
    state["current_artifacts"] = [entry["artifact_id"]]
    write_project_state(source, state)
    skill = "storyboard-planner"
    acceptance_rules.register_workflow_authorization(source, authorization_id="source-grant",
                                                     authorization_ref="source confirmation", skills=[skill])
    profile_path = acceptance_rules.ROOT / "skills" / skill / "review-profile.json"
    report = {"schema_version": "1.0", "kind": "agent-self-check", "scope": "artifact", "verdict": "pass",
              "authorization_id": "source-grant", "agent_id": "synthetic", "checked_at": "2026-12-02",
              **acceptance_rules.acceptance_binding(source, entry),
              "review_profile_sha256": sha256_file(profile_path),
              "checks": [{"id": check["id"], "result": "pass", "observation": "synthetic", "locator": "synthetic"}
                         for check in read_json(profile_path)["production_artifact_checks"]]}
    report_path = source / "report.json"
    write_json(report_path, report)
    entry["agent_acceptance"] = acceptance_rules.build_agent_acceptance(source, entry, report_path)
    write_json(source / MANIFEST, manifest)
    mapping = {**MAPPING, "replacements": [], "dialogue_ids": [], "reframe_shot_ids": []}
    dest = tmp_path / "variant"
    fork_variant(source, mapping, dest)
    assert load_project_state(dest)["workflow_authorizations"] == []
    assert acceptance_rules.artifact_is_adopted(entry, load_project_state(dest), dest)
    with pytest.raises(ValueError, match="不存在"):
        acceptance_rules.require_workflow_authorization(dest, "source-grant", skill)
    with pytest.raises(ValueError):
        acceptance_rules.build_agent_acceptance(dest, {**entry, "status": "candidate"}, dest / "report.json")
    write_json(dest / entry["path_or_url"], {**doc, "extra": "modified"})
    assert not acceptance_rules.artifact_is_adopted(entry, load_project_state(dest), dest)

    pending_dest = tmp_path / "pending"
    fork_variant(source, {**mapping, "reframe_shot_ids": ["S1"]}, pending_dest)
    pending_manifest = read_json(pending_dest / MANIFEST)
    pending_entry = pending_manifest["artifacts"][1]
    assert pending_entry["status"] == "stale"
    pending_entry["status"] = "current"
    write_json(pending_dest / MANIFEST, pending_manifest)
    assert not acceptance_rules.artifact_is_adopted(pending_entry, load_project_state(pending_dest), pending_dest)


def test_preview_nested_candidate_ranges_and_missing_image_evidence(source):
    manifest = read_json(source / MANIFEST)
    video = manifest["artifacts"][2]
    path = source / video["path_or_url"]
    shots = [
        {"segment_id": "main", "source_shots": [{"shot_id": "S4"}], "edit_in_seconds": 0, "edit_out_seconds": 5},
        {"segment_id": "nested", "source_shot_ids": ["S1"], "edit_in_seconds": 5, "edit_out_seconds": 10},
    ]
    write_json(path, {"creative_sections": [{"generation_segments": shots[:1]}],
                      "independent_candidate_ranges": [{"generation_segments": shots[1:]}]})
    video["checksum"] = sha256_file(path)
    image = {**video, "artifact_id": "SUP-03-R01", "logical_id": "supplement.03", "type": "visual-supplement-image"}
    manifest["artifacts"].append(image)
    write_json(source / MANIFEST, manifest)
    impact = preview_variant(source, MAPPING)["impact"]
    assert impact["segments"] == {"main": "reuse", "nested": "redo"}
    assert impact["supplements"]["SUP-03-R01"] == "review"


def test_fork_asset_resolver_hides_only_outputs_marked_for_replacement(source, tmp_path):
    def approved(root, asset, filename, data):
        image = root / filename
        image.write_bytes(data)
        receipt = f"{filename}.confirmation.json"
        write_json(root / receipt, {"frame_path": filename, "image_sha256": sha256_file(image)})
        return {"asset_id": asset, "status": "confirmed", "confirmed_outputs": [
            {"output_id": "headshot", "path": filename, "user_confirmation_ref": receipt}]}

    master = Path(MASTER_DIR) / "R01/visual-asset-manifest.json"
    replaced = approved(source, "AST-01", "former.png", b"former")
    retained = approved(source, "AST-02", "retained.png", b"retained")
    write_json(source / master, {"assets": [replaced, retained]})
    assert confirmed_images(source)["AST-01"]["outputs"]
    dest = tmp_path / "variant"
    fork_variant(source, MAPPING, dest)

    resolved = confirmed_images(dest, requests=["AST-01@headshot", "AST-02"])
    old_hash = sha256_file(source / "former.png")
    assert resolved["AST-01"]["outputs"] == []
    assert resolved["AST-01"]["availability_reason"] == "variant_replacement_pending"
    assert resolved["AST-01"]["unavailable_outputs"][0]["sha256"] == old_hash
    assert resolved["AST-02"]["outputs"][0]["sha256"] == sha256_file(source / "retained.png")
    assert confirmed_images(source)["AST-01"]["outputs"][0]["sha256"] == old_hash

    replacement = approved(dest, "AST-01", "new.png", b"new")
    write_json(dest / MASTER_DIR / "R02/visual-asset-manifest.json", {"assets": [replacement]})
    assert confirmed_images(dest)["AST-01"]["outputs"][0]["sha256"] == sha256_file(dest / "new.png")


def test_recreation_fork_without_storyboard_holds_only_affected_draft_segments(source, tmp_path):
    request = read_json(source / REQUEST_PATH)
    request["kickoff"]["creation"] = {"workflow": "depth-guided-recreation"}
    write_json(source / REQUEST_PATH, request)
    manifest = read_json(source / MANIFEST)
    entry = manifest["artifacts"][0]
    path = source / entry["path_or_url"]
    narrative = read_json(path)
    narrative["dialogues"] = [{"dialogue_id": "D1"}]
    write_json(path, narrative)
    entry["checksum"] = sha256_file(path)
    write_json(source / MANIFEST, {**manifest, "artifacts": [entry]})
    binding = {"narrative_id": entry["artifact_id"], "narrative_sha256": entry["checksum"]}
    write_json(source / PLAN, {**binding, "segments": [
        {"id": "SEG-01", "dialogue_ids": ["D1"]}, {"id": "SEG-02", "dialogue_ids": []}]})
    plan_hash = sha256_file(source / PLAN)
    write_json(source / PROMPTS, {**binding, "plan_sha256": plan_hash, "segments": [
        {"id": "SEG-01", "prompt": "旧对白"}, {"id": "SEG-02", "prompt": "原参考"}]})
    write_json(source / RECREATION_GROUPS, {**binding, "plan_path": PLAN.as_posix(), "plan_sha256": plan_hash,
               "source_prompt_path": PROMPTS.as_posix(), "source_prompt_sha256": sha256_file(source / PROMPTS),
               "groups": [{"id": "SEG-01+02", "source_segment_ids": ["SEG-01", "SEG-02"]}]})
    mapping = {**MAPPING, "replacements": [], "reframe_shot_ids": []}
    before = tree(source)
    dest = tmp_path / "recreation-variant"
    impact = fork_variant(source, mapping, dest)["impact"]
    assert impact["segments"] == {"SEG-01": "redo", "SEG-02": "reuse"}
    assert impact["recreation_groups"] == {"SEG-01+02": "redo"}
    draft = read_json(dest / PROMPTS)
    assert draft["pending_segments"] == ["SEG-01"]
    assert [row["id"] for row in draft["segments"]] == ["SEG-02"]
    assert draft["pending_previous_prompts"]["SEG-01"]["prompt"] == "旧对白"
    assert read_json(dest / RECREATION_GROUPS)["source_prompt_sha256"] != sha256_file(dest / PROMPTS)
    assert tree(source) == before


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
        factory.assert_called_once_with(target.page, "proj1", canvas_file="画布1.json",
                                        target_url=URL + "old", allow_other_canvas=True)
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
        assert read_json(source / SEED_INTENT)["target_expected_sha256"] == receipt["target_sha256"]
        target.page.reload.assert_called_once()
    else:
        assert not (source / SEED_RECEIPT).exists()
    if opener.called:
        assert opener.call_args.kwargs["image_preload_scope"] is not None


def test_seed_recovers_after_remote_save_and_local_interruption(source, graph, monkeypatch):
    request = read_json(source / REQUEST_PATH)
    request["kickoff"]["canvas"].update(
        variant_of_canvas=dict(target_project_id="proj1", target_url=URL + "old", canvas_file="画布1.json"),
        variant_canvas_confirmed=True, target_url=URL + "new", canvas_file="画布2.json")
    write_json(source / REQUEST_PATH, request)
    remote = {**graph, "nodes": [], "edges": []}

    def save_then_disconnect(before, after):
        nonlocal remote
        assert before == remote
        intent = read_json(source / SEED_INTENT)
        assert intent["target_expected_sha256"] == sha256_json(after)
        assert intent["target_before_sha256"] == sha256_json(before)
        assert intent["canvas_file"] == "画布2.json"
        remote = after
        raise RuntimeError("connection lost")

    target = Mock()
    target.read_canvas.side_effect = lambda: remote
    target.write_canvas.side_effect = save_then_disconnect
    origin = Mock()
    origin.read_canvas.return_value = graph
    monkeypatch.setattr(seed_cli, "open_workspace", Mock(return_value=nullcontext(target)))
    monkeypatch.setattr(seed_cli, "RedframeWorkspace", Mock(return_value=origin))
    monkeypatch.setitem(sys.modules, "headless_edge", Mock())
    with pytest.raises(RuntimeError, match="connection lost"):
        seed_cli.seed(source)
    assert not (source / SEED_RECEIPT).exists()
    receipt = seed_cli.seed(source)
    assert read_json(source / SEED_RECEIPT) == receipt
    assert receipt["target_url"] == URL + "new" and receipt["target_project_id"] == "proj1"
    assert receipt["target_sha256"] == sha256_json(remote)
    target.page.reload.assert_called_once()
    assert seed_cli.seed(source) == receipt
    (source / SEED_RECEIPT).unlink()
    assert seed_cli.seed(source) == receipt
    target.write_canvas.assert_called_once()
    remote = {**remote, "edges": []}
    with pytest.raises(ValueError, match="SHA256"):
        seed_cli.seed(source)
    target.write_canvas.assert_called_once()
