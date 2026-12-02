"""Lean tests for stage_context_cli after retiring the prepare/mark-read check-in ceremony."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def test_stage_context_cli_help_excludes_retired_prepare_ceremony() -> None:
    res = subprocess.run(
        [sys.executable, str(REPO / "scripts/stage_context_cli.py"), "--help"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    for kept in ("status", "recover-tx", "kickoff", "authorize-workflow", "open-change", "accept-artifact", "adopt-package", "confirm-script-in-chat", "handoff"):
        assert kept in res.stdout
    for retired in ("ensure-prepared", "record-method-reading", "review-pack"):
        assert retired not in res.stdout


def test_kickoff_can_register_workflow_authorization_and_status_exits_cleanly(tmp_path: Path) -> None:
    proj = tmp_path / "demo_proj"
    subprocess.run(
        [sys.executable, str(REPO / "scripts/init_desktop_project.py"), "--path", str(proj)],
        cwd=REPO,
        check=True,
    )
    answers = proj / "answers.json"
    answers.write_text(json.dumps({
        "decision_ref": "user-kickoff-test-ref",
        "creation": {"workflow": "creative", "creative_scope": "测试项目", "target_duration_seconds": 60, "target_duration_note": "60s"},
        "product": {"mode": "none"},
        "canvas": {
            "platform": "redframe",
            "model": "Seedance 2.5",
            "aspect_ratio": "9:16",
            "resolution": "480p",
            "target_url": "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=test-canvas",
            "target_project_id": "newProject00000000000000000000000000000000",
        },
        "image_generation": {"provider": "redframe", "model": "Seedream 5.0 Pro", "fee_scope": "existing_quota", "reference_upload_authorized": True, "scope": "required_assets_and_supplements", "authorization_ref": "user-kickoff-test-ref"},
    }, ensure_ascii=False), encoding="utf-8")
    res = subprocess.run(
        [
            sys.executable, str(REPO / "scripts/stage_context_cli.py"),
            "kickoff", "--project", str(proj),
            "--answers-json", str(answers),
            "--authorization-id", "FLOW-TEST",
            "--authorize-skill", "storyboard-planner",
            "--authorize-skill", "storyboard-director",
            "--authorize-skill", "voiceover-to-video-script",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(res.stdout)
    assert data["authorization"]["id"] == "FLOW-TEST"
    st = subprocess.run(
        [sys.executable, str(REPO / "scripts/stage_context_cli.py"), "status", "--project", str(proj)],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    st_json = json.loads(st.stdout)
    assert st_json["read_only"] is True
    assert "steps" in st_json
    handoff = subprocess.run(
        [sys.executable, str(REPO / "scripts/stage_context_cli.py"), "handoff", "--project", str(proj)],
        cwd=REPO, capture_output=True, text=True, check=True,
    )
    path = json.loads(handoff.stdout)["next_actions"][0]["handoff_path"]
    card = Path(path).read_text(encoding="utf-8")
    assert "narrative_package.py init" in card and "--objective" in card
    assert "--title" not in card and "stage_startup.md" not in card


@pytest.mark.parametrize("authorization_flags", (
    ["--authorization-id", "NEW"],
    ["--authorization-id", "NEW", "--authorize-skill", "invalid-skill"],
    ["--authorization-id", "NEW", "--authorize-skill", "storyboard-planner", "--authorization-ref", " "],
    ["--authorization-id", "EXISTS", "--authorize-skill", "storyboard-planner"],
))
def test_kickoff_rejects_invalid_combined_authorization_before_writing(tmp_path, authorization_flags):
    from scripts import stage_context_cli as cli
    from scripts.core.errors import StageContextError
    from scripts.core.io import write_json
    from scripts.init_desktop_project import initialize

    project = initialize(tmp_path / "fixture")
    cli.main(["authorize-workflow", "--project", str(project), "--authorization-id", "EXISTS",
              "--authorization-ref", "synthetic authorization", "--skill", "storyboard-planner"])
    request = project / "00_项目管理/project_request.json"
    state = project / "00_项目管理/project_state.json"
    before = request.read_bytes(), state.read_bytes()
    answers = tmp_path / "answers.json"
    write_json(answers, {"decision_ref": "synthetic kickoff", "product": {"mode": "none"}})
    with pytest.raises(StageContextError, match="授权"):
        cli.main(["kickoff", "--project", str(project), "--answers-json", str(answers), *authorization_flags])
    assert (request.read_bytes(), state.read_bytes()) == before


def test_status_returns_ok_true_when_all_stages_including_delivery_complete(tmp_path: Path, monkeypatch) -> None:
    import argparse
    from scripts.core import stage_handoff

    proj = tmp_path / "completed_proj"
    subprocess.run(
        [sys.executable, str(REPO / "scripts/init_desktop_project.py"), "--path", str(proj)],
        cwd=REPO,
        check=True,
    )
    answers = proj / "answers.json"
    answers.write_text(json.dumps({
        "decision_ref": "done-ref",
        "creation": {"workflow": "creative", "creative_scope": "测试", "target_duration_seconds": 30, "target_duration_note": "30s"},
        "product": {"mode": "none"},
        "canvas": {"platform": "redframe", "model": "Seedance 2.5", "aspect_ratio": "9:16", "resolution": "480p",
                   "target_url": "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=test",
                   "target_project_id": "newProject00000000000000000000000000000000"},
    }, ensure_ascii=False), encoding="utf-8")
    subprocess.run(
        [
            sys.executable, str(REPO / "scripts/stage_context_cli.py"),
            "kickoff", "--project", str(proj), "--answers-json", str(answers),
            "--authorization-id", "FLOW-DONE", "--authorize-skill", "storyboard-planner",
        ],
        cwd=REPO,
        check=True,
    )
    (proj / "00_项目管理/artifact_manifest.json").write_text(
        json.dumps({"schema_version": "1.0", "artifacts": []}), encoding="utf-8"
    )
    monkeypatch.setattr(
        stage_handoff.context,
        "resolve_production_handoff",
        lambda *a, **kw: {
            "steps": [
                {"action": "narrative", "status": "complete", "reason": "done"},
                {"action": "assets", "status": "not_applicable", "reason": "当前无需资产"},
                {"action": "delivery", "status": "complete", "reason": "done"},
            ]
        },
    )
    res = stage_handoff.status(argparse.Namespace(project=str(proj)))
    assert res["ok"] is True
    assert res["all_stages_complete"] is True
    assert res["production_allowed"] is False
    assert "全流程已完成" in res["next_stage_note"]


def test_doctor_and_set_canvas_surface_unindexed_files_and_fix_commands(tmp_path):
    import subprocess
    import sys

    REPO = Path(__file__).resolve().parents[2]
    proj = tmp_path / "legacy_proj"
    subprocess.run(
        [sys.executable, str(REPO / "scripts/init_desktop_project.py"), "--path", str(proj)],
        cwd=REPO,
        check=True,
    )
    (proj / "02_编导").mkdir(parents=True, exist_ok=True)
    (proj / "02_编导/R04_叙事包.json").write_text('{"revision": "R04"}', encoding="utf-8")

    doc_proc = subprocess.run(
        [sys.executable, str(REPO / "scripts/stage_context_cli.py"), "doctor", "--project", str(proj)],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    doc = json.loads(doc_proc.stdout)
    assert "02_编导/R04_叙事包.json" in doc["unindexed_candidate_files"]
    assert doc["canvas_configured"] is False
    assert any("kickoff --project" in cmd for cmd in doc["actionable_fixes"])
    assert not any("set-canvas" in cmd for cmd in doc["actionable_fixes"])

    set_cmd = [
            sys.executable, str(REPO / "scripts/stage_context_cli.py"),
            "set-canvas", "--project", str(proj),
            "--target-url", "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=abc-123", "--target-project-id", "workspace-abc",
    ]
    request = proj / "00_项目管理/project_request.json"
    before = request.read_bytes()
    refused = subprocess.run(set_cmd, cwd=REPO, capture_output=True, text=True)
    assert refused.returncode == 2 and "kickoff" in json.loads(refused.stderr)["error"]
    assert request.read_bytes() == before
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"decision_ref": "synthetic kickoff", "product": {"mode": "none"}}), encoding="utf-8")
    subprocess.run(
        [sys.executable, str(REPO / "scripts/stage_context_cli.py"), "kickoff", "--project", str(proj),
         "--answers-json", str(answers)], cwd=REPO, check=True, capture_output=True)
    doc = subprocess.run(doc_proc.args, cwd=REPO, capture_output=True, text=True)
    assert any("set-canvas --project" in cmd for cmd in json.loads(doc.stdout)["actionable_fixes"])

    set_proc = subprocess.run(set_cmd, cwd=REPO, capture_output=True, text=True, check=True)
    set_out = json.loads(set_proc.stdout)
    assert set_out["canvas"]["target_project_id"] == "workspace-abc"
    assert [set_out["canvas"][k] for k in ("platform", "model", "aspect_ratio", "resolution")] == [
        "redframe", "Seedance 2.5", "9:16", "480p"]

    help_proc = subprocess.run(
        [sys.executable, str(REPO / "scripts/redframe_draft.py"), "--help"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "write-creative" in help_proc.stdout
    assert "write-recreation" in help_proc.stdout


def test_set_canvas_preserves_registered_specs_and_applies_explicit_flags(tmp_path):
    from scripts import stage_context_cli as cli
    from scripts.core.io import read_json, write_json

    canvas = {"platform": "studio", "model": "custom", "resolution": "1080p", "aspect_ratio": "16:9"}
    path = tmp_path / "00_项目管理/project_request.json"
    write_json(path, {"kickoff": {"decision_ref": "chat-1", "product": {"mode": "none"}, "canvas": canvas}})
    args = ["set-canvas", "--project", str(tmp_path), "--target-url", "https://example.org/?projectId=new"]
    cli.cmd_set_canvas(cli.parser().parse_args(args))
    updated = read_json(path)["kickoff"]["canvas"]
    assert updated == {**canvas, "target_url": args[-1], "target_project_id": "new"}
    cli.cmd_set_canvas(cli.parser().parse_args(args + ["--platform", "redframe", "--model", "chosen",
                                                        "--resolution", "720p", "--aspect-ratio", "1:1"]))
    assert read_json(path)["kickoff"]["canvas"] == {**updated, "platform": "redframe", "model": "chosen",
                                                   "resolution": "720p", "aspect_ratio": "1:1"}

    url = "https://example.org/#/workspace?canvasId=6047af24"
    cli.main(["set-canvas", "--project", str(tmp_path), "--target-url", url,
              "--target-project-id", "newProject123"])
    cli.main(["set-canvas", "--project", str(tmp_path), "--target-url", url])
    assert read_json(path)["kickoff"]["canvas"]["target_project_id"] == "newProject123"


def test_doctor_and_recover_tx_handle_interrupted_and_corrupt_journals(tmp_path, capsys):
    import shlex

    from scripts import stage_context_cli as cli
    from scripts.core.errors import StageContextError
    from scripts.core.io import TRANSACTION_ROOT, read_json
    from scripts.core.revision_control import _commit_json_transaction_unlocked
    from scripts.init_desktop_project import initialize

    project = initialize(tmp_path / "fixture's recoverable project")
    source = project / "02_编导/candidate.json"
    source.write_text('{"candidate":true}', encoding="utf-8")
    root = project / TRANSACTION_ROOT
    (root / "00-empty").mkdir(parents=True)
    targets = {project / "a.json": {"updated": True}, project / "b.json": {"updated": True}}
    with pytest.raises(RuntimeError, match="fault injection"):
        _commit_json_transaction_unlocked(project, targets, reason="fixture", transaction_id="01-pending", fail_after=1)

    cli.main(["doctor", "--project", str(project)])
    report = json.loads(capsys.readouterr().out)
    fix = next(command for command in report["actionable_fixes"] if "recover-tx" in command)
    assert shlex.split(fix)[2:] == ["recover-tx", "--project", str(project)]
    assert not (root / "00-empty/result.json").exists() and not (project / "b.json").exists()

    result = root / "01-pending/result.json"
    result.write_text("{", encoding="utf-8")
    cli.main(["doctor", "--project", str(project)])
    report = json.loads(capsys.readouterr().out)
    assert "02_编导/candidate.json" in report["unindexed_candidate_files"]
    assert str(result) in report["transactions"][1]["anomalies"][0]
    assert fix in report["actionable_fixes"]
    with pytest.raises(StageContextError) as exc:
        cli.main(shlex.split(fix)[2:])
    assert str(result) in str(exc.value) and not (project / "b.json").exists()

    result.unlink()
    assert cli.main(shlex.split(fix)[2:]) == 0
    recovery = json.loads(capsys.readouterr().out)
    assert recovery["transactions"] == [{"transaction_id": "01-pending", "state": "committed"}]
    assert read_json(root / "00-empty/result.json")["state"] == "aborted"
    assert read_json(project / "b.json") == targets[project / "b.json"]
    assert cli.main(shlex.split(fix)[2:]) == 0
    assert json.loads(capsys.readouterr().out)["transactions"] == []


def test_creative_canvas_summary_selects_adopted_revision(tmp_path):
    from scripts.core.stage_handoff import _canvas_delivery_summary
    from scripts.core.io import write_json
    states = {
        "phase": "legacy", "video_draft_preparation": {"status": "prepared", "written_video_nodes": 1},
        "creative_R05_aaaaaaaa": {"nodes": {"SEG-01": "n1", "SEG-02": "n2"}, "prompt_sha256": "a"*64,
                                  "phase": "structured_readback_verified"},
        "creative_R06_bbbbbbbb": {"nodes": {"SEG-01": "n1"}, "phase": "readback_complete"},
        "draft_receipts": {
            "verified": {"node_id": "n1", "phase": "readback_complete",
                         "binding": {"source": {"revision": "R05", "sha256": "a"*64}}},
            "other": {"node_id": "n2", "phase": "readback_complete",
                      "binding": {"source": {"revision": "R04", "sha256": "b"*64}}}}}
    write_json(tmp_path / "06_视频/画布交付回执.json", states)
    selected = _canvas_delivery_summary(tmp_path, {"revision": "R05", "checksum": "a"*64})
    assert selected["written_video_nodes"] == 2 and selected["readback_complete_nodes"] == 1
    assert _canvas_delivery_summary(tmp_path)["readback_complete_nodes"] == 1
