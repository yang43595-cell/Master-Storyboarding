"""Regression coverage for visual-stage registration and separate board decisions."""
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from scripts import asset_stage_cli, visual_stage_cli
from scripts.core.io import read_json, sha256_file, write_json
from scripts.core.manifest_store import MANIFEST_PATH, load_manifest
from scripts.core.project_state import new_project_state, write_project_state
from scripts.core.quality_rules import IMAGE_ASPECTS
from scripts.core.revision_store import CONTROL_RELATIVE, CONTROL_SCHEMA_VERSION


@pytest.fixture
def visual_project(tmp_path):
    artifacts = []
    storyboard = {"project_id": "synthetic", "scenes": [{"shots": [{"shot_id": "S01-001"}, {"shot_id": "S01-002"}]}]}
    for logical, path in (("storyboard.package", "director.json"), ("visual.asset.manifest", "assets.json")):
        write_json(tmp_path / path, storyboard if logical == "storyboard.package" else {})
        artifacts.append({"logical_id": logical, "artifact_id": logical + "-01", "revision": "R01",
                          "type": logical, "path_or_url": path, "status": "current",
                          "checksum": sha256_file(tmp_path / path), "user_approved": True})
    write_json(tmp_path / MANIFEST_PATH, {"artifacts": artifacts})
    state = new_project_state()
    state.update(current_artifacts=[art["artifact_id"] for art in artifacts],
                 user_confirmations=[{"artifact_ids": [art["artifact_id"]], "approval_ref": "test:user"}
                                     for art in artifacts])
    write_project_state(tmp_path, state)
    Image.new("RGB", (5, 6), "red").save(tmp_path / "old.png")
    Image.new("RGB", (5, 6), "blue").save(tmp_path / "new.png")
    item = {"artifact_id": "SUP-01", "logical_id": "visual.supplement.a", "revision": "R01",
            "request_path": "05_分镜/request.json", "source_shot_ids": ["S01-001"], "image_path": "old.png",
            "observation": "镜面左上角映出侧脸，手指未遮住镜面。"}
    ctx = {"dir_entry": artifacts[0], "dir_sha256": artifacts[0]["checksum"], "kickoff": {}, "storyboard": storyboard}
    visual_stage_cli._save_one_check(tmp_path, ctx, {
        **item, "request_id": "VS-01", "decision": "request_supplement"
    }, item["request_path"])
    return tmp_path, ctx, item


@pytest.mark.parametrize("fault", ["artifact_id", "image_path", "request_path", "observation", "checks",
                                   "unrelated", "multiple_targets", "wrong_change_id"])
def test_failed_supplement_keeps_files_and_pending_change(visual_project, fault):
    project, ctx, item = visual_project
    manifest_path = project / MANIFEST_PATH
    manifest = read_json(manifest_path)
    manifest["artifacts"].append({"artifact_id": "OLD", "logical_id": item["logical_id"],
        "type": "visual-supplement-image", "status": "current", "path_or_url": "old.png", "revision": "R00"})
    write_json(manifest_path, manifest)
    targets = ["narrative.package"]
    if fault == "multiple_targets":
        targets.append(item["logical_id"])
    control = project / CONTROL_RELATIVE
    write_json(control, {"schema_version": CONTROL_SCHEMA_VERSION, "active_change": {
        "change_id": "CHG-NAR", "targets": [{"logical_id": t} for t in targets], "status": "awaiting_review"},
        "history": []})
    request = project / item["request_path"]
    item.update(image_path="new.png")
    error = "活动变更单"
    if fault in ("image_path", "request_path"):
        item[fault] = "05_分镜"  # existing directory is not an input file
        error = "文件不存在"
    elif fault in ("artifact_id", "observation"):
        item[fault] = "  "
        error = fault
    elif fault == "checks":
        item["checks"] = {"ownership": {"result": "pass", "observation": " ", "locator": "全图"}}
        error = "checks"
    elif fault == "wrong_change_id":
        item["change_id"] = "CHG-NAR"
    before = [p.read_bytes() for p in (manifest_path, control, request)]
    with pytest.raises(SystemExit, match=error):
        visual_stage_cli._register_one_supplement(project, ctx, item)
    assert [p.read_bytes() for p in (manifest_path, control, request)] == before


def test_registration_preserves_observed_checks_or_leaves_candidate_unchecked(visual_project):
    project, ctx, item = visual_project
    register = visual_stage_cli._register_one_supplement
    def last():
        return load_manifest(project)["artifacts"][-1]["quality_evidence"]

    register(project, ctx, item)
    assert last()["observation"] == item["observation"] and last()["checks"] == {}
    assert last()["status"] != "pass"
    checks = {k: {"result": "not_applicable", "locator": "镜面左侧", "observation": "画面只含镜面与人物侧脸"}
              for k in IMAGE_ASPECTS}
    checks["identity_wardrobe"] = {"result": "pass", "locator": "镜面左上角", "observation": "发饰与参考图一致"}
    register(project, ctx, {**item, "checks": checks})
    previous = last()
    rebind = {**item, "artifact_id": "SUP-02", "rebind_from": "SUP-01"}
    del rebind["observation"]
    register(project, ctx, rebind)
    assert last()["checks"] == checks
    assert last()["checked_at"] == previous["checked_at"] and last()["view"] == previous["view"]
    assert "SUP-01" in last()["observation"] and item["observation"] in last()["observation"]
    with pytest.raises(SystemExit, match="observation"):
        register(project, ctx, {**rebind, "image_path": "new.png"})
    # Same image hash alone does not validate a stale upstream evidence receipt.
    request = project / item["request_path"]
    write_json(request, {**read_json(request), "target_state": "另一个状态"})
    with pytest.raises(SystemExit, match="observation"):
        register(project, ctx, rebind)


@pytest.mark.parametrize("shown,quote,should_confirm", [
    ("boards-72", None, False), ("boards-72", "   ", False),
    ("boards-72", "我确认刚展示的四格拼版", True), (None, None, False),
])
def test_board_confirmation_requires_its_own_quote(tmp_path, monkeypatch, shown, quote, should_confirm):
    calls = []
    def run(cmd, **kw):
        if "compose-boards" in cmd:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"shown": shown}))
        calls.append((cmd[cmd.index("--shown") + 1], json.loads(kw["input"])))
        return SimpleNamespace(returncode=0, stdout="{}")

    monkeypatch.setattr(asset_stage_cli.subprocess, "run", run)
    args = ["confirm-round", "--project", str(tmp_path), "--shown", "originals", "--quote", "单图通过",
            "--compose-boards", "--auto-confirm-boards", "--boards-review-ref", "chat-72"]
    if quote is not None:
        args.extend(["--boards-quote", quote])
    if shown and not should_confirm:
        with pytest.raises(SystemExit, match="boards-72.*--boards-quote"):
            asset_stage_cli.main(args)
    else:
        assert asset_stage_cli.main(args) == 0
    assert calls[0][0] == "originals"
    if should_confirm:
        assert calls[1][0] == shown and calls[1][1]["quote"] == quote and calls[1][1]["review_ref"] == "chat-72"
    else:
        assert len(calls) == 1


def test_awaiting_candidate_change_is_reused_only_for_its_supplement(visual_project):
    from scripts.core import revision_control as rc

    project, ctx, item = visual_project
    downstream = project / "05_分镜/consumer.json"
    write_json(downstream, {
        "source_shot_ids": item["source_shot_ids"],
        "existing_references": [{"ref_id": "SUP-01", "path": "old.png"}],
        "relationship_reference": {"ref_id": "SUP-01", "sha256": sha256_file(project / "old.png")},
    })
    visual_stage_cli._register_one_supplement(project, ctx, item)
    manifest = read_json(project / MANIFEST_PATH)
    manifest["artifacts"][-1]["status"] = "current"
    write_json(project / MANIFEST_PATH, manifest)
    rc.open_change(project, change_id="CHG-SUP", tier="T0", logical_ids=[item["logical_id"]],
                   reason="同一补图换绑")
    result = visual_stage_cli._register_one_supplement(project, ctx, {**item, "artifact_id": "SUP-NEXT",
        "revision": "R02", "image_path": "new.png", "observation": "新图右侧镜面上缘完整入画"})
    change = rc.show_change(project)["active_change"]
    assert result["change_id"] == change["change_id"] == "CHG-SUP"
    assert change["candidate_receipt"]["artifact_id"] == "SUP-NEXT"
    assert read_json(downstream)["existing_references"][0]["path"] == "old.png"
    rc.confirm_candidate(project, change_id="CHG-SUP", approval_ref="test:confirmed",
                         usage={"source_shot_ids": item["source_shot_ids"]})
    rc.commit_change(project, change_id="CHG-SUP")
    assert read_json(downstream)["existing_references"] == [{"ref_id": "SUP-NEXT", "path": "new.png"}]
    assert read_json(downstream)["relationship_reference"]["sha256"] == sha256_file(project / "new.png")


def test_save_check_preserves_pinned_relationship_and_requires_actual_observation(visual_project):
    project, ctx, item = visual_project
    base = {"request_id": "VS-02", "source_shot_ids": item["source_shot_ids"]}
    save = visual_stage_cli._save_one_check
    with pytest.raises(SystemExit, match="observation"):
        save(project, ctx, {**base, "decision": "no_supplement", "observation": " "})
    relationship = {"ref_id": "SUP-00", "sha256": sha256_file(project / "old.png")}
    reuse = {**base, "decision": "reuse_existing", "relationship_reference": relationship,
             "existing_references": [{"kind": "confirmed_supplement", "ref_id": "SUP-00",
                                      "path": "old.png", "coverage": "镜面与人物站位"}]}
    with pytest.raises(SystemExit, match="observation"):
        save(project, ctx, reuse)
    record = save(project, ctx, {**reuse, "observation": item["observation"]})
    assert read_json(project / record["saved"])["relationship_reference"] == relationship
    with pytest.raises(SystemExit, match="return_upstream.reason"):
        save(project, ctx, {**base, "decision": "return_upstream", "return_upstream": {"reason": "  "}})
    record = save(project, ctx, {**base, "decision": "return_upstream",
                                "return_upstream": {"target": "storyboard-planner", "reason": "人物站位未定"}})
    blocked = read_json(project / record["saved"])
    assert blocked["status"] == "blocked" and blocked["max_images"] == 0
    assert blocked["return_upstream"] == {"required": True, "target": "storyboard-planner", "reason": "人物站位未定"}


@pytest.mark.parametrize(("field", "value", "error"), [
    ("target", "SUP-01", "红帧生图请求"),
    ("source_shot_ids", ["S01-002"], "镜号"),
    ("project_id", "different", "当前导演包"),
])
def test_supplement_rejects_mismatched_request_sources(visual_project, field, value, error):
    project, ctx, item = visual_project
    request = project / item["request_path"]
    write_json(request, {**read_json(request), field: value})
    with pytest.raises(SystemExit, match=error):
        visual_stage_cli._register_one_supplement(project, ctx, item)
    assert len(load_manifest(project)["artifacts"]) == 2


def test_manual_deviation_adopts_only_the_user_scoped_use_and_is_idempotent(visual_project, monkeypatch, capsys):
    from scripts.core.asset_refs import require_references
    from scripts.core.project_state import load_project_state
    from scripts.core.quality_evidence import validate_image_evidence

    project, ctx, item = visual_project
    use = {"source_shot_ids": item["source_shot_ids"], "roles": ["layout"], "entity_ids": ["AST-001"], "state_id": None}
    fail = {"result": "fail", "observation": "包型比参考宽", "locator": "画面右侧"}
    checks = {key: {"result": "pass", "observation": "镜面和站位保持一致", "locator": "画面中央"}
              for key in IMAGE_ASPECTS}
    checks["product_geometry"] = fail
    item.update(**use, checks=checks)
    entry_file, user_file = project / "register.json", project / "decision.json"
    write_json(entry_file, item)
    decision = {"artifact_id": item["artifact_id"], "image_sha256": sha256_file(project / item["image_path"]),
                "use": use, "checks": {"product_geometry": fail}, "at": "2026-12-02T14:04:00+08:00",
                "decision_ref": "chat:1234", "quote": "包型偏差我接受，只用于第一镜的构图。"}
    monkeypatch.setattr(visual_stage_cli, "_ctx", lambda _: ctx)
    args = ["register-supplement", "--project", str(project), "--input", str(entry_file),
            "--accepted-deviation-json", str(user_file)]
    write_json(user_file, {**decision, "at": "2026-12-02T14:04:00"})
    with pytest.raises(SystemExit, match="时区"):
        visual_stage_cli.main(args)
    assert len(load_manifest(project)["artifacts"]) == 2
    write_json(user_file, decision)
    assert visual_stage_cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["user_accepted_deviations"] == ["product_geometry"]
    entry = load_manifest(project)["artifacts"][-1]
    assert entry["status"] == "current" and entry["user_approved"] and "agent_acceptance" not in entry
    evidence = entry["quality_evidence"]
    assert evidence["status"] == "fail" and evidence["checks"]["product_geometry"] == fail
    assert require_references(project, [item["artifact_id"]], use["source_shot_ids"])[0]
    with pytest.raises(ValueError, match="fail/unknown"):
        validate_image_evidence(project, project / item["image_path"], evidence, use["source_shot_ids"],
                                reference={**use, "roles": ["appearance"]}, artifact=entry)
    state = load_project_state(project)
    assert state["user_confirmations"][-1]["usage"]["accepted_deviations"] == [decision]
    before = (project / MANIFEST_PATH).read_bytes()
    assert visual_stage_cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["already_current"]
    assert (project / MANIFEST_PATH).read_bytes() == before
