"""Tests for the 3-segment Redframe canvas title contract (`完成状况/内容概括/品类`)."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import recreation_package, redframe_draft, redframe_image_revision, stage_context_cli
from scripts.core.artifacts import digest
from scripts.core.io import read_json, write_json
from scripts.core.manifest_store import MANIFEST_PATH
from scripts.core.project_kickoff import (
    REQUEST_PATH,
    default_product_category,
    format_canvas_title,
    kickoff_project,
    load_kickoff,
    parse_canvas_title,
    require_canvas_title,
)
from scripts.core.recreation_segments import PLAN, PROMPTS
from scripts.core.redframe_image_ui import ImageUIError, RedframeImageUI
from scripts.core.redframe_recreation import recreation_groups

REPO = Path(__file__).resolve().parents[2]
REDFRAME_URL = "https://redframe-ai.xmpaohong.com:28888/#/workspace?canvasId=canvas-demo-01"
PROJECT_ID = "newProjectd89db30e7eea4031a93daef6937e4d4e"


def test_parse_and_format_canvas_title_enforces_three_segment_contract() -> None:
    parsed = parse_canvas_title("定稿/都在看我/碳酸")
    assert parsed == {
        "completion_status": "定稿",
        "content_summary": "都在看我",
        "category": "碳酸",
        "canvas_title": "定稿/都在看我/碳酸",
    }
    assert format_canvas_title(content_summary="都在看我", category="碳酸") == "进行中/都在看我/碳酸"
    assert default_product_category({"mode": "insert", "product_id": "造物者温泉酸面膜"}) == "碳酸"
    assert default_product_category({"mode": "none"}) == "无产品"

    for bad in (
        "",
        "未命名261130",
        "定稿-都在看我-碳酸",
        "草稿/都在看我/碳酸",
        "进行中/都在看我",
        "进行中/都在看我/碳酸/多余",
        "进行中//碳酸",
        "进行中/都在看我\n第二行/碳酸",
    ):
        with pytest.raises(ValueError, match="画布标题"):
            parse_canvas_title(bad)

    with pytest.raises(ValueError, match="缺少红帧画布标题"):
        require_canvas_title({"platform": "redframe", "target_url": REDFRAME_URL})


def test_kickoff_set_canvas_and_doctor_manage_canvas_title(tmp_path: Path) -> None:
    subprocess.run(
        [sys.executable, str(REPO / "scripts/init_desktop_project.py"), "--path", str(tmp_path / "proj")],
        cwd=REPO,
        check=True,
    )
    proj = tmp_path / "proj"

    # Kickoff without canvas_title succeeds for backward compatibility, but emits advisory + doctor fix
    res = kickoff_project(
        proj,
        {
            "decision_ref": "用户确认测试",
            "creation": {"workflow": "creative"},
            "product": {"mode": "insert", "product_id": "造物者温泉酸面膜", "product_usage": "real_use"},
            "canvas": {
                "platform": "redframe",
                "target_url": REDFRAME_URL,
                "target_project_id": PROJECT_ID,
            },
        },
    )
    assert "canvas_title_missing" in res

    doc = stage_context_cli.cmd_doctor(stage_context_cli.parser().parse_args(["doctor", "--project", str(proj)]))
    assert doc["canvas_configured"] is True
    assert doc["canvas_title_configured"] is False
    assert any("--canvas-title '进行中/<视频开头内容概括>/碳酸'" in fix for fix in doc["actionable_fixes"])

    # Set title from video opening summary (auto-fills 进行中 and 碳酸 from selected product)
    assert stage_context_cli.main([
        "set-canvas",
        "--project",
        str(proj),
        "--content-summary",
        "都在看我",
    ]) == 0
    loaded = load_kickoff(proj)
    assert loaded["canvas"]["canvas_title"] == "进行中/都在看我/碳酸"

    doc_after = stage_context_cli.cmd_doctor(stage_context_cli.parser().parse_args(["doctor", "--project", str(proj)]))
    assert doc_after["canvas_title_configured"] is True
    assert doc_after["canvas_title"] == "进行中/都在看我/碳酸"

    # Flip status to 定稿 without repeating URL
    assert stage_context_cli.main([
        "set-canvas",
        "--project",
        str(proj),
        "--completion-status",
        "定稿",
    ]) == 0
    assert load_kickoff(proj)["canvas"]["canvas_title"] == "定稿/都在看我/碳酸"


def test_redframe_image_ui_ensure_canvas_title_preserves_workspace_title_attr() -> None:
    class FakeTitleInput:
        def __init__(self, display_value: str, *, persist: bool = True) -> None:
            self.display_value = display_value
            self.persist = persist
            self.actions: list[tuple[str, str]] = []

        def count(self) -> int:
            return 1

        def wait_for(self, **kwargs) -> None:
            assert kwargs["state"] == "attached"

        def get_attribute(self, attr: str, **_kwargs) -> str:
            assert attr == "title"
            return f"/app/data/workspaces/{PROJECT_ID}"

        def input_value(self, **_kwargs) -> str:
            return self.display_value

        def click(self, **_kwargs) -> None:
            self.actions.append(("click", ""))

        def fill(self, value: str, **_kwargs) -> None:
            self.actions.append(("fill", value))
            if self.persist:
                self.display_value = value

        def press(self, key: str, **_kwargs) -> None:
            self.actions.append(("press", key))

    class FakePage:
        def __init__(self, control: FakeTitleInput) -> None:
            self.url = REDFRAME_URL
            self.control = control

        def set_default_timeout(self, _ms: int) -> None:
            pass

        def set_default_navigation_timeout(self, _ms: int) -> None:
            pass

        def get_by_label(self, name: str, *, exact: bool) -> FakeTitleInput:
            assert exact and name == "项目名称"
            return self.control

    class DummyWorkspace:
        read_budget = 30_000

    ctrl = FakeTitleInput("未命名261130")
    ui = RedframeImageUI(FakePage(ctrl), PROJECT_ID, REDFRAME_URL, workspace=DummyWorkspace())
    assert ui.ensure_canvas_title("进行中/都在看我/碳酸") == "进行中/都在看我/碳酸"
    assert ctrl.actions == [("click", ""), ("fill", "进行中/都在看我/碳酸"), ("press", "Enter")]

    # Second call with same title is idempotent (no extra click/fill)
    assert ui.ensure_canvas_title("进行中/都在看我/碳酸") == "进行中/都在看我/碳酸"
    assert len(ctrl.actions) == 3

    # Non-persisting DOM raises ImageUIError
    broken_ui = RedframeImageUI(FakePage(FakeTitleInput("未命名261130", persist=False)), PROJECT_ID, REDFRAME_URL, workspace=DummyWorkspace())
    with pytest.raises(ImageUIError, match="canvas title"):
        broken_ui.ensure_canvas_title("进行中/都在看我/碳酸")


def test_image_create_recreation_groups_and_rename_canvas_cli_enforce_title(tmp_path: Path, monkeypatch, capsys) -> None:
    # 1. redframe_image_revision create_plan blocks unnamed Redframe canvas
    req_file = tmp_path / "req.json"
    write_json(req_file, {"target": "AST-01@ENV-01", "prompt": "现代高管走廊全景。"})
    monkeypatch.setattr(
        redframe_image_revision,
        "load_kickoff",
        lambda _p: {
            "canvas": {"platform": "redframe", "target_url": REDFRAME_URL, "target_project_id": PROJECT_ID},
            "image_generation": {"provider": "redframe", "model": "Doubao Seedream 5.5", "scope": "required_assets_and_supplements"},
        },
    )
    with pytest.raises(ValueError, match="缺少红帧画布标题"):
        redframe_image_revision.create_plan(tmp_path, req_file, Path("04_资产/候选/env.png"))

    # 2. recreation_groups blocks unnamed Redframe URL on write, and allows status flip 进行中 -> 定稿 without rebuilding groups
    proj = tmp_path / "rec"
    proj.mkdir()
    narrative = {
        "story_paragraphs": [{"paragraph_id": "p1", "text": "都在看我。"}],
        "dialogues": [{"dialogue_id": "d1", "text": "所有人都在看我。", "source_paragraph_id": "p1"}],
    }
    write_json(proj / "narrative.json", narrative)
    write_json(proj / MANIFEST_PATH, {"artifacts": [{
        "artifact_id": "n1",
        "logical_id": "narrative.package",
        "revision": "R01",
        "user_approved": True,
        "checksum": digest(proj / "narrative.json"),
        "status": "current",
        "path_or_url": "narrative.json",
    }]})
    write_json(proj / "00_项目管理/project_state.json", {
        "current_artifacts": ["n1"],
        "user_confirmations": [{"scope": "artifact", "artifact_ids": ["n1"]}],
    })
    base_canvas = {
        "platform": "redframe",
        "model": "Seedance 2.5",
        "target_url": REDFRAME_URL,
        "target_project_id": PROJECT_ID,
        "aspect_ratio": "9:16",
        "resolution": "480p",
    }
    write_json(proj / REQUEST_PATH, {
        "kickoff": {
            "decision_ref": "fixture",
            "product": {"mode": "none"},
            "creation": {"workflow": "depth-guided-recreation"},
            "canvas": base_canvas,
        }
    })
    plan_doc = {
        "first_frame": 0,
        "end_frame": 120,
        "fps": 30,
        "product_visible_frames": [],
        "references": {},
        "segments": [{
            "id": "SEG-01",
            "frames": [0, 120],
            "mode": "text",
            "reference_frames": [],
            "paragraph_ids": ["p1"],
            "dialogue_ids": ["d1"],
            "motion": None,
            "appearance": [],
            "depth_omission_reason": "测试",
            "causal_action_chain": [{"action": "走来", "observer": "女二", "dialogue_ids": ["d1"]}],
        }],
        "narrative_id": "n1",
        "narrative_revision": "R01",
        "narrative_sha256": digest(proj / "narrative.json"),
    }
    write_json(proj / PLAN, plan_doc)
    write_json(proj / "prompt_input.json", [{"id": "SEG-01", "prompt": "### 素材职责\n都在看我。“所有人都在看我。”"}])
    assert recreation_package.main(["sync-plan", "--project", str(proj)]) == 0
    assert recreation_package.main(["put-prompt", "--project", str(proj), "--input", str(proj / "prompt_input.json")]) == 0
    capsys.readouterr()
    assert recreation_package.main(["build-groups", "--project", str(proj)]) == 2
    assert "缺少红帧画布标题" in capsys.readouterr().err

    # Register 进行中/都在看我/碳酸, build groups, and then flip to 定稿/都在看我/碳酸 via rename_canvas_cli
    req_data = read_json(proj / REQUEST_PATH)
    req_data["kickoff"]["canvas"]["canvas_title"] = "进行中/都在看我/碳酸"
    write_json(proj / REQUEST_PATH, req_data)
    assert recreation_package.main(["build-groups", "--project", str(proj)]) == 0
    groups_path = proj / recreation_package.GROUPS
    _, resolved_canvas = recreation_groups(proj, groups_path, for_write=True)
    assert resolved_canvas["canvas_title"] == "进行中/都在看我/碳酸"
    req_data["kickoff"]["canvas"]["completion_status"] = "定稿"  # Legacy stale title metadata.
    write_json(proj / REQUEST_PATH, req_data)
    original_request = (proj / REQUEST_PATH).read_bytes()

    events: list[str] = []
    persist = False

    class FakeSessionUI:
        def __init__(self) -> None:
            self.title = "进行中/都在看我/碳酸"
            self.page = type("P", (), {"reload": lambda _self, **_kw: events.append("reload")})()
            self.workspace = type("W", (), {"read_canvas": lambda _self: events.append("read-canvas")})()

        def close_dialog(self) -> None:
            events.append("close_dialog")

        def ensure_canvas_title(self, val: str) -> str:
            events.append(f"ensure:{val}")
            self.title = val
            return val

        def read_canvas_title(self) -> str:
            events.append("read")
            return self.title if persist else "进行中/都在看我/碳酸"

    @contextmanager
    def fake_session(_hb, *, project_id: str, canvas_url: str):
        assert project_id == PROJECT_ID and canvas_url == REDFRAME_URL
        yield FakeSessionUI()

    import scripts.core.redframe_image_ui as image_ui_mod
    monkeypatch.setattr(image_ui_mod, "image_browser_session", fake_session)

    capsys.readouterr()
    rename = ["--project", str(proj), "--completion-status", "定稿"]
    assert redframe_draft.rename_canvas_cli([*rename, "--preflight"], host_browser=True) == 0
    assert not events and (proj / REQUEST_PATH).read_bytes() == original_request
    assert redframe_draft.rename_canvas_cli(rename, host_browser=True) == 2
    assert (proj / REQUEST_PATH).read_bytes() == original_request
    events.clear()
    capsys.readouterr()
    persist = True
    rc = redframe_draft.rename_canvas_cli(rename, host_browser=True)
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["canvas_title"] == "定稿/都在看我/碳酸"
    assert events == ["close_dialog", "read-canvas", "ensure:定稿/都在看我/碳酸", "reload", "read", "read-canvas"]
    assert load_kickoff(proj)["canvas"]["canvas_title"] == "定稿/都在看我/碳酸"
    assert "completion_status" not in read_json(proj / REQUEST_PATH)["kickoff"]["canvas"]
    # Groups file remains valid after flipping canvas_title to 定稿!
    _, resolved_after = recreation_groups(proj, groups_path, for_write=True)
    assert resolved_after["canvas_title"] == "定稿/都在看我/碳酸"
