"""Lean tests for stage_context_cli after retiring the prepare/mark-read check-in ceremony."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_stage_context_cli_help_excludes_retired_prepare_ceremony() -> None:
    res = subprocess.run(
        [sys.executable, str(REPO / "scripts/stage_context_cli.py"), "--help"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    for kept in ("status", "kickoff", "authorize-workflow", "open-change", "accept-artifact", "adopt-package", "confirm-script-in-chat", "handoff"):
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
    assert any("set-canvas" in cmd for cmd in doc["actionable_fixes"])

    set_proc = subprocess.run(
        [
            sys.executable, str(REPO / "scripts/stage_context_cli.py"),
            "set-canvas", "--project", str(proj),
            "--target-url", "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=abc-123",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    set_out = json.loads(set_proc.stdout)
    assert set_out["canvas"]["target_project_id"] == "abc-123"

    help_proc = subprocess.run(
        [sys.executable, str(REPO / "scripts/redframe_draft.py"), "--help"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "write-creative" in help_proc.stdout
    assert "write-recreation" in help_proc.stdout
