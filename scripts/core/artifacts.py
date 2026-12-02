"""桌面项目产物清单与依赖失效图。

`00_项目管理/artifact_manifest.json` 是桌面项目的机器可读产物视图，只管理状态：
candidate / current / stale / superseded / rejected。本模块绝不移动或
删除用户文件；历史版本由 Git 归档承担。

失效采用两阶段替代：上游变化 → 直接或间接依赖它的 current 产物标为 stale（文件
保留）→ 生成并确认替代版本 → 新版本 current、旧版本 superseded。
"""

from __future__ import annotations

import hashlib
import json
import re

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import confirmation_scope
from .acceptance_rules import (
    _eligible_agent_adoption,
    _whole_artifact_receipt,
    artifact_is_adopted as _rules_artifact_is_adopted,
    artifact_is_confirmed as _rules_artifact_is_confirmed,
    delegated_dialogue_passed as _rules_delegated_dialogue_passed,
    exact_narrative_approval,
    formal_adoption as _rules_formal_adoption,
    narrative_has_exact_approval as _rules_narrative_has_exact_approval,
    read_agent_acceptance as _rules_read_agent_acceptance,
    require_current_agent_acceptance as _rules_require_current_agent_acceptance,
    skill_for_artifact,
    supplement_director_shots,
    unchanged_director_usage as _rules_unchanged_director_usage,
    validate_agent_acceptance as _rules_validate_agent_acceptance,
    validate_current_dependencies as _rules_validate_current_dependencies,
)
from .io import canonical_json_bytes, project_lock, project_locked, read_json, utc_now, write_json
from .manifest_store import (
    ARTIFACT_STATUSES,
    MANIFEST_PATH,
    _FORMAL_PACKAGE_LOGICAL_IDS,
    _Manifest,
    _assert_unique_artifact_ids,
    cache_file_digests as _store_cache_file_digests,
    cache_file_reads,
    current_artifacts,
    digest,
    load_manifest,
    project_path,
    verify_image_confirmation as _store_verify_image_confirmation,
    voice_reference_manifest_path,
)
from .project_state import load_project_state
from .revision_store import save_manifest as _store_save_manifest


@dataclass(frozen=True)
class InvalidationReport:
    stale_ids: set[str]
    reason: str
    revision: str
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stale_ids": sorted(self.stale_ids),
            "reason": self.reason,
            "revision": self.revision,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class PromotionReport:
    logical_id: str
    new_artifact_id: str
    superseded_artifact_ids: list[str]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "logical_id": self.logical_id,
            "new_artifact_id": self.new_artifact_id,
            "superseded_artifact_ids": list(self.superseded_artifact_ids),
            "warnings": list(self.warnings),
        }


_DEFAULT_LOAD_MANIFEST = load_manifest


def save_manifest(project_root: Path, manifest: dict[str, Any]) -> None:
    _store_save_manifest(
        project_root,
        manifest,
        load_manifest_fn=None if load_manifest is _DEFAULT_LOAD_MANIFEST else load_manifest,
        read_json_fn=read_json,
        write_json_fn=write_json,
    )


def narrative_has_exact_approval(project_root: Path, source_path: Path, narrative: dict[str, Any],
                                 *, delegated=False, chat_subtitle_review_ids=()) -> bool:
    """Recognize the requested adoption basis for these exact narrative bytes."""
    return _rules_narrative_has_exact_approval(
        project_root,
        source_path,
        narrative,
        delegated=delegated,
        chat_subtitle_review_ids=chat_subtitle_review_ids,
        load_manifest_fn=load_manifest,
        load_state_fn=load_project_state,
        file_digest=digest,
        read_json_fn=read_json,
    )


def _delegated_dialogue_passed(root, entry, state):
    return _rules_delegated_dialogue_passed(root, entry, state, file_digest=digest, read_json_fn=read_json)


def _video_revision_visual_rows(root, payload, segments, prior, director, known_shots, state):
    """Use only changed rows for the new visual check on a verified full revision."""
    from .prompt_body import source_shot_ids
    from .revision_store import _generation_segments

    baseline_path = project_path(root, prior.get("path_or_url", ""))
    if (not baseline_path.is_relative_to(root) or baseline_path.suffix.lower() != ".json"
            or not baseline_path.is_file() or prior.get("artifact_id") not in state["current_artifacts"]
            or not artifact_is_adopted(prior, state, root)
            or payload["source_storyboard"].get("sha256") != director["checksum"]):
        return segments
    try:
        raw = baseline_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != prior.get("checksum"):
            return segments
        baseline = json.loads(raw.decode("utf-8"))
        previous = _generation_segments(baseline)
    except (OSError, ValueError):
        return segments
    if not previous or not isinstance(baseline.get("generation_segments"), list):
        return segments

    # Only the candidate identity, author self-check, and revision reconciliation
    # may differ outside of the explicit generation rows.
    ignored = {"generation_segments", "revision", "document", "self_check", "segment_reconciliation"}
    before = {key: value for key, value in baseline.items() if key not in ignored}
    after = {key: value for key, value in payload.items() if key not in ignored}
    if canonical_json_bytes(before) != canonical_json_bytes(after):
        return segments
    if ([row["segment_id"] for row in previous] != [row["segment_id"] for row in segments]
            or {shot for row in previous for shot in source_shot_ids(row)} != known_shots):
        return segments
    if any(source_shot_ids(old) != source_shot_ids(new)
           or any(old.get(key) != new.get(key) for key in ("source_dialogue_ids", "source_paragraph_ids"))
           for old, new in zip(previous, segments)):
        return segments
    return [new for old, new in zip(previous, segments) if canonical_json_bytes(old) != canonical_json_bytes(new)]


def video_prompt_dependencies(root, payload, segments, storyboard, manifest, state, *, file_digest=None):
    """Determine the upstream exports and approved voice snapshots this manuscript consumes."""
    from .quality_evidence import director_shot_audio, source_shot_ids

    file_digest = digest if file_digest is None else file_digest
    logical_ids = ["storyboard.package"]
    if any(row.get("logical_id") == "visual.asset.manifest" and row.get("status") == "current"
           for row in manifest["artifacts"]):
        from .visual_handoff import read_adopted_package
        read_adopted_package(root, manifest, state, "visual.asset.manifest")
        logical_ids.append("visual.asset.manifest")
    voice_path = payload.get("voice_reference_manifest_path")
    global_voice = payload.get("audio_policy") == "voice_reference" or bool(voice_path)
    if voice_path and project_path(root, voice_path) != voice_reference_manifest_path(root).resolve():
        raise ValueError("声音清单必须指向本项目的准确快照")
    if not global_voice and not any(row.get("speaking_characters") for row in segments):
        return logical_ids, []
    shot_audio = director_shot_audio([storyboard])
    used = set()
    for row in segments:
        declared = row.get("speaking_characters")
        if not global_voice and not declared:
            continue
        parts = [part for shot in source_shot_ids(row) for part in shot_audio.get(shot, [])
                 if part.get("presentation") != "ON_SCREEN_TEXT"]
        speakers = {part.get("speaker_id") for part in parts}
        if any(not isinstance(speaker, str) or not speaker.strip() or speaker.upper() == "UNKNOWN"
               for speaker in speakers):
            raise ValueError(f"{row['segment_id']} 的声音参考缺准确说话者")
        speakers = {speaker.removeprefix("CHR-") for speaker in speakers}
        if declared is not None and (
                not isinstance(declared, list) or any(not isinstance(item, dict)
                    or not isinstance(item.get("character_id"), str) for item in declared)
                or {item["character_id"].removeprefix("CHR-") for item in declared} != speakers):
            raise ValueError(f"{row['segment_id']} 声音角色与来源对白说话者不一致")
        used.update(speakers)
    snapshots = []
    for speaker in sorted(used):
        allowed = {f"voice.character.{speaker}", f"voice.character.CHR-{speaker}"}
        hits = [row for row in manifest["artifacts"]
                if row.get("logical_id") in allowed and row.get("status") == "current"]
        if (len(hits) != 1 or hits[0].get("type") != "voice_reference"
                or not _rules_artifact_is_adopted(hits[0], state, root, file_digest=file_digest)):
            raise ValueError(f"角色 {speaker} 缺唯一已确认的当前声音快照")
        anchor = hits[0]
        snapshots.append({"logical_id": anchor["logical_id"], "artifact_id": anchor["artifact_id"],
                          "revision": anchor["revision"], "path": anchor["path_or_url"],
                          "sha256": file_digest(project_path(root, anchor["path_or_url"]))})
        logical_ids.append(anchor["logical_id"])
    return logical_ids, snapshots


def validate_candidate_submission(project_root: Path, entry: dict[str, Any],
                                 manifest: dict[str, Any] | None = None, *, reading_existing: bool = False,
                                 approval_receipt: dict[str, Any] | None = None,
                                 state=None, checked=None, file_digest=None,
                                 check_registered_dependencies=True) -> str | None:
    """Recheck platform-neutral source contracts at a formal adoption boundary.

    Candidate drafting/registration stays permissive. The supported adoption
    APIs call this immediately before making a manuscript current, so stale
    upstream approvals or a drifted file cannot pass on an earlier review.
    This validates local project contracts only; it does not certify meaning,
    quality, or an external delivery platform.

    Reading an already adopted baseline for upstream repair does not require
    newly introduced fields. Adoption and delivery keep the strict default.
    A caller reusing dependency checks must pass that operation's state.
    """
    logical_id = entry.get("logical_id")
    if logical_id not in _FORMAL_PACKAGE_LOGICAL_IDS:
        return
    root = Path(project_root).resolve()
    manifest = manifest if manifest is not None else load_manifest(root)
    state = load_project_state(root) if state is None else state
    path = project_path(root, entry.get("path_or_url", ""))
    if not path.is_file() or not path.is_relative_to(root):
        raise ValueError("正式稿件必须是项目内可读文件")
    # Older Markdown/event packages remain readable as history, but no longer
    # qualify for current formal status through a supported write API.
    if path.suffix.lower() != ".json":
        raise ValueError("旧 Markdown/事件包仅保留历史读取；正式稿采用须使用结构化 JSON 契约")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError("正式稿件 JSON 不可读：" + str(path)) from exc
    candidate_sha256 = hashlib.sha256(raw).hexdigest()
    if entry.get("checksum") and candidate_sha256 != entry["checksum"]:
        raise ValueError("候选稿件字节已偏离登记 hash")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise ValueError("正式稿件 JSON 不可读：" + str(path)) from exc
    if not isinstance(payload, dict):
        raise ValueError("正式稿件必须是 JSON 对象")
    if payload.get("revision") and payload["revision"] != entry.get("revision"):
        raise ValueError("正式稿件正文 revision 与登记版本不一致")

    # Preserve each package's real dependencies: narrative lineage/evidence,
    # storyboard's exact confirmed narrative, and video prompt's exact board.
    validate_current_dependencies(entry, manifest, state, root, checked=checked, file_digest=file_digest)
    if logical_id == "narrative.package":
        if "story_paragraphs" not in payload:
            raise ValueError("正式 narrative.package 必须包含 story_paragraphs 来源对账")
        from .story_sources import validate_story_sources
        delegated = bool(entry.get("agent_acceptance") and _delegated_dialogue_passed(root, entry, state))
        exact = exact_narrative_approval(approval_receipt, entry, candidate_sha256)
        validate_story_sources(payload, project_root=root, narrative_path=path, require_dialogue_evidence=True,
                               require_character_output=not reading_existing,
                               require_promotion_dialogue=not reading_existing,
                               exact_human_approval=exact,
                               chat_subtitle_review_ids=(approval_receipt.get('subtitle_review_ids', ())
                                   if exact and approval_receipt.get('channel') == 'chat_confirmation' else ()),
                               delegated_creative_approval=delegated)
    elif logical_id == "storyboard.package":
        if payload.get("schema_version") not in ("4.0", "5.0"):
            raise ValueError("旧导演事件包仅保留历史读取；正式 storyboard.package 须使用 5.0（或 4.0）JSON 契约")
        if not reading_existing:
            from .quality_evidence import required_visuals
            required_visuals(payload)
        narrative, narrative_path = _read_confirmed_package_source(root, manifest, state, payload.get("source_narrative"),
                                                                    "narrative.package")
        from .story_sources import validate_story_sources
        validate_story_sources(narrative, payload, project_root=root, narrative_path=narrative_path,
                               require_dialogue_evidence=True)
    else:
        from .quality_evidence import validate_native_binding_claims
        validate_native_binding_claims(payload, root, entry.get('revision'))
        # Existing frozen delivery JSON is a channel adapter artifact. Its
        # native readback gate remains in _assert_review_current; it is not the
        # platform-neutral video manuscript contract.
        if "target_url" in payload and "drafts" in payload:
            raise ValueError("渠道冻结快照不是平台无关 video.prompt 正式稿件")
        source = payload.get("source_storyboard")
        if not isinstance(source, dict):
            if not any(key in payload for key in ("generation_segments", "creative_sections")):
                raise ValueError("旧视频提示包仅保留历史读取；正式 video.prompt 须包含 generation_segments")
            raise ValueError("正式视频提示词必须绑定准确 source_storyboard")
        storyboard = _confirmed_package_source(root, manifest, state, source, "storyboard.package")
        narrative_ref = storyboard.get("source_narrative")
        narrative, narrative_path = _read_confirmed_package_source(root, manifest, state, narrative_ref, "narrative.package")
        from .story_sources import validate_story_sources
        validate_story_sources(narrative, storyboard, project_root=root, narrative_path=narrative_path,
                               require_dialogue_evidence=True)
        from . import revision_store
        from .quality_evidence import director_shot_audio, replay_source_audio, source_shot_ids
        segments = revision_store._generation_segments(payload)
        if segments is None:
            raise ValueError("正式视频提示词必须包含真实 generation_segments，材料分组不能代替生成段")
        known_shots = {shot["shot_id"] for scene in storyboard.get("scenes", [])
                       for shot in scene.get("shots", [])}
        prior = [item for item in manifest.get("artifacts", [])
                 if item.get("logical_id") == logical_id and item.get("status") == "current"]
        if len(prior) > 1:
            raise ValueError("视频提示词旧版不唯一；生成段续跑基线未知")
        content_segment_ids = None
        if not reading_existing:
            from .asset_refs import require_bound_asset_materials
            from .delivery_files import declared_input_roots, discover_dependencies
            from .visual_handoff import require_handoff_visual_inputs
            scope = payload.get("scope")
            selected = isinstance(scope, dict) and scope.get("type") == "selected_ranges"
            if (payload.get("production_blocked") is True
                    or isinstance(scope, dict) and (scope.get("unwritten_shot_ids")
                        or scope.get("type") == "partial_in_progress"
                        or selected and not scope.get("independent_ranges"))):
                raise ValueError("视频稿本轮范围仍有阻塞或未写镜号")
            required_deps, voice_snapshots = video_prompt_dependencies(
                root, payload, segments, storyboard, manifest, state, file_digest=file_digest)
            registered_deps = set(entry.get("depends_on") or [])
            if check_registered_dependencies and (voice_snapshots != payload.get("source_voice_references", [])
                    or {ref["logical_id"] for ref in voice_snapshots}
                    != {lid for lid in registered_deps if lid.startswith("voice.character.")}):
                raise ValueError("视频稿须登记准确的声音参考依赖及当前快照字节")
            if (check_registered_dependencies and "visual.asset.manifest" in required_deps
                    and "visual.asset.manifest" not in registered_deps):
                raise ValueError("视频稿须登记当前已采用的 visual.asset.manifest 依赖")
            director = next(item for item in manifest["artifacts"]
                            if item.get("logical_id") == "storyboard.package" and item.get("status") == "current")
            visual_rows = segments
            if (not selected and prior and entry.get("status") == "candidate"
                    and entry.get("artifact_id") != prior[0]["artifact_id"]
                    and entry.get("depends_on") == prior[0].get("depends_on")):
                visual_rows = _video_revision_visual_rows(root, payload, segments, prior[0],
                                                          director, known_shots, state)
            content_segment_ids = [row['segment_id'] for row in visual_rows]
            if visual_rows:
                require_handoff_visual_inputs(root, storyboard, director,
                                              {shot for row in visual_rows for shot in source_shot_ids(row)},
                                              rows=visual_rows, manifest=manifest, state=state)
            asset_references = []
            for row in segments:
                if (row.get("production_blocked") is True or row.get("submit_ready") is False
                        or row.get("blockers")):
                    raise ValueError(f"{row['segment_id']}: 视频段未就绪")
                refs = row.get("materials", row.get("candidate_upload_order", []))
                if isinstance(refs, list):
                    asset_references.extend(refs)
            require_bound_asset_materials(root, asset_references, file_digest=file_digest)
            dependencies = discover_dependencies(
                root, input_roots=declared_input_roots(payload),
                payload=payload, verify_hashes=True)
            if not dependencies["ok"]:
                raise ValueError("视频稿输入不可用：" + "；".join(dependencies["errors"] + dependencies["uncheckable"]))
        for row in segments:
            unknown = set(source_shot_ids(row)) - known_shots
            if unknown:
                raise ValueError("视频来源镜号不属于准确已确认导演包：" + ", ".join(sorted(unknown)))
        if prior:
            revision_store._validate_segment_reconciliation(root, prior[0], payload, read_json_fn=read_json)
        from .boundary_rules import validate_generation_boundaries
        state_supplements = [item for item in manifest["artifacts"]
                             if item.get("type") == "visual-supplement-image" and item.get("status") == "current"]
        validate_generation_boundaries(
            payload, storyboard, root, require_physical=not reading_existing,
            source_artifact={'artifact_id': entry['artifact_id'], 'revision': entry['revision'],
                             'sha256': candidate_sha256}, state=state,
            prompt_content_segment_ids=content_segment_ids, enforce_hard_cuts=not reading_existing,
            state_supplements=state_supplements)
        if not reading_existing:
            shot_audio = director_shot_audio([storyboard])
            if shot_audio or any("source_audio" in row for row in segments):
                replay_source_audio(segments, shot_audio)
                from .prompt_body import dialogue_body_issues, narrative_speaker_names, submitted_prompt_body
                speaker_names = narrative_speaker_names(narrative)
                for row in segments:
                    if content_segment_ids is None or row["segment_id"] in content_segment_ids:
                        issues = dialogue_body_issues(submitted_prompt_body(row), row["source_audio"], source_shot_ids(row),
                                                     speaker_names=speaker_names)
                        if issues:
                            raise ValueError("；".join(issues))
    if digest(path) != candidate_sha256:
        raise ValueError("候选稿件在提交校验期间发生变化；重新登记并审核")
    return candidate_sha256


def _confirmed_package_source(root: Path, manifest: dict[str, Any], state: dict[str, Any],
                              reference: Any, logical_id: str) -> dict[str, Any]:
    payload, _ = _read_confirmed_package_source(root, manifest, state, reference, logical_id)
    return payload


def _read_confirmed_package_source(root: Path, manifest: dict[str, Any], state: dict[str, Any],
                              reference: Any, logical_id: str) -> tuple[dict[str, Any], Path]:
    if not isinstance(reference, dict):
        raise ValueError("正式稿件缺少准确来源引用：" + logical_id)
    matches = [item for item in manifest.get("artifacts", [])
               if item.get("logical_id") == logical_id and item.get("status") == "current"]
    if len(matches) != 1:
        raise ValueError("正式稿件上游必须有唯一 current：" + logical_id)
    source = matches[0]
    if not artifact_is_adopted(source, state, root):
        raise ValueError("正式稿件上游 current 缺少有效确认：" + logical_id)
    path = project_path(root, source.get("path_or_url", ""))
    if (not path.is_file() or not source.get("checksum")
            or digest(path) != source["checksum"]):
        raise ValueError("正式稿件上游文件缺失或 hash 已过期：" + logical_id)
    if (reference.get("revision") != source.get("revision")
            or (reference.get("artifact_id") and reference["artifact_id"] != source.get("artifact_id"))
            or (reference.get("logical_id") and reference["logical_id"] != logical_id)
            or (reference.get("path") and project_path(root, reference["path"]) != path)):
        raise ValueError("正式稿件来源引用与已确认 current 身份/修订/路径不一致：" + logical_id)
    try:
        value = read_json(path)
    except (OSError, ValueError) as exc:
        raise ValueError("正式稿件上游 JSON 不可读：" + logical_id) from exc
    if not isinstance(value, dict):
        raise ValueError("正式稿件上游必须是 JSON 对象：" + logical_id)
    if value.get("revision") != source.get("revision"):
        raise ValueError("正式稿件上游正文 revision 与登记版本不一致：" + logical_id)
    return value, path


def adopt_initial_package(project_root: Path, artifact_id: str, approval_ref: str,
                          *, scope_description: str = "", website_approval=None, chat_approval=None) -> dict[str, Any]:
    """Atomically confirm and select a first formal package in an empty lineage."""
    from .revision_store import _commit_json_transaction_unlocked, require_production
    from .script_approval import require_script_approval
    if not approval_ref.strip():
        raise ValueError("正式稿采用必须提供准确 approval_ref")
    root = Path(project_root).resolve()
    with project_lock(root):
        require_production(root)
        manifest = load_manifest(root)
        entry = next((item for item in manifest.get("artifacts", [])
                      if item.get("artifact_id") == artifact_id), None)
        if entry is None or entry.get("logical_id") not in _FORMAL_PACKAGE_LOGICAL_IDS:
            raise ValueError("找不到待正式采用的叙事/导演/视频稿件候选")
        if entry.get("status") != "candidate":
            raise ValueError("首次正式采用只能从 candidate 开始")
        if entry.get("revision_requested"):
            raise ValueError("本版已收到返修请求，请核对新稿后再确认")
        logical_id = entry["logical_id"]
        if any(item.get("logical_id") == logical_id and item.get("status") in {"current", "stale"}
               for item in manifest.get("artifacts", [])):
            raise ValueError("该逻辑产物已有 current/stale 版本；返修须使用 revision_control")
        path = project_path(root, entry.get("path_or_url", ""))
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("正式稿件必须是项目内可读文件")
        current_sha256 = digest(path)
        require_script_approval(root, {**entry, "path_or_url": path.relative_to(root).as_posix(),
                                       "checksum": current_sha256}, approval_ref, website_approval,
                                chat_approval=chat_approval)
        receipt = confirmation_scope.new_receipt(
            confirmation_scope.SCOPE_ARTIFACT,
            description=scope_description,
            extra={"kind": "package-adoption", "artifact_ids": [artifact_id],
                   "logical_id": logical_id, "revision": entry.get("revision"),
                   "sha256": current_sha256, "approval_ref": approval_ref,
                   "at": utc_now(), **(chat_approval.receipt_fields() if chat_approval else {})},
        )
        submission_sha256 = validate_candidate_submission(root, entry, manifest, approval_receipt=receipt)
        if not submission_sha256:
            raise ValueError("正式采用入口只接受当前结构化 JSON 稿件")
        if digest(path) != submission_sha256 or receipt["sha256"] != submission_sha256:
            raise ValueError("候选稿件在整稿确认期间发生变化；重新登记并审核")
        entry["checksum"] = submission_sha256
        entry["status"] = "current"
        entry["user_approved"] = True
        state = load_project_state(root)
        state.setdefault("user_confirmations", []).append(receipt)
        state["current_artifacts"] = list(dict.fromkeys([*state.get("current_artifacts", []), artifact_id]))
        transaction = _commit_json_transaction_unlocked(root, {
            root / MANIFEST_PATH: manifest,
            root / "00_项目管理" / "project_state.json": state,
        }, reason="adopt initial formal package", write_json_fn=write_json)
        adopted = next(item for item in load_manifest(root)["artifacts"]
                       if item.get("artifact_id") == artifact_id)
        if not artifact_is_confirmed(adopted, load_project_state(root), root):
            raise ValueError("登记事务已提交但确认回读未通过；不得交付或进入下游")
        return {"artifact": adopted, "confirmation": receipt, "transaction": transaction}


def validate_agent_submission(project_root: Path, entry: dict[str, Any], manifest: dict[str, Any],
                              report: dict[str, Any]) -> str:
    """Reuse manuscript/source checks; supplemental images retain exact shot use."""
    skill_for_artifact(entry)
    root = Path(project_root).resolve()
    if entry.get("logical_id") in {"narrative.package", "storyboard.package", "video.prompt"}:
        return validate_candidate_submission(root, entry, manifest)
    path = project_path(root, entry.get("path_or_url", ""))
    if (entry.get("type") != "visual-supplement-image" or not path.is_relative_to(root)
            or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}
            or not path.is_file() or not path.stat().st_size
            or not entry.get("revision") or digest(path) != entry.get("checksum")):
        raise ValueError("自主验收补图须是项目内准确修订、hash 的真实图片")
    if "storyboard.package" not in (entry.get("depends_on") or []):
        raise ValueError("自主验收补图须绑定当前导演包依赖")
    state = load_project_state(root)
    validate_current_dependencies(entry, manifest, state, root)
    boards = [item for item in manifest.get("artifacts", [])
              if item.get("logical_id") == "storyboard.package" and item.get("status") == "current"]
    if len(boards) != 1:
        raise ValueError("自主验收补图须有唯一有效导演包")
    validate_candidate_submission(root, boards[0], manifest)
    board = read_json(project_path(root, boards[0]["path_or_url"]))
    shots = {shot["shot_id"] for scene in board.get("scenes", []) for shot in scene.get("shots", [])}
    usage = confirmation_scope.image_usage_shots(report.get("usage"), required=True)
    if not set(usage) <= shots:
        raise ValueError("自主验收补图用途镜号不属于准确当前导演包")
    from .quality_evidence import validate_image_evidence
    validate_image_evidence(root, path, entry.get("quality_evidence"), usage,
                            product_reference=entry.get("product_reference"), artifact=entry, state=state,
                            file_digest=digest)
    return digest(path)


def adopt_initial_agent_artifact(project_root: Path, artifact_id: str, report_path: str,
                                 *, expected_checksum: str | None = None) -> dict[str, Any]:
    """Adopt authorized downstream work without minting a human confirmation."""
    from .revision_store import _commit_json_transaction_unlocked, require_production
    root = Path(project_root).resolve()
    with project_lock(root):
        require_production(root)
        manifest = load_manifest(root)
        entry = next((item for item in manifest.get("artifacts", [])
                      if item.get("artifact_id") == artifact_id), None)
        if entry is None or entry.get("status") != "candidate" or entry.get("user_approved") is not False:
            raise ValueError("自主首次采用只能从未获人审的准确 candidate 开始")
        skill_for_artifact(entry)
        if any(item.get("logical_id") == entry["logical_id"] and item.get("status") in {"current", "stale"}
               for item in manifest.get("artifacts", [])):
            raise ValueError("该逻辑产物已有 current/stale 版本；返修须使用 revision_control")
        path = project_path(root, entry.get("path_or_url", ""))
        if not path.is_file() or not path.is_relative_to(root):
            raise ValueError("自主采用候选必须是项目内真实文件")
        actual = digest(path)
        if entry.get("checksum") and entry["checksum"] != actual:
            raise ValueError("自主采用候选已偏离登记 hash")
        if expected_checksum is not None and expected_checksum != actual:
            raise ValueError("自主采用候选实际字节与单段预检来源的 sha256 不符")
        entry["checksum"] = actual
        state = load_project_state(root)
        entry["agent_acceptance"], report = read_agent_acceptance(
            root, entry, report_path, state=state, file_digest=digest, read_json_fn=read_json
        )
        if validate_agent_submission(root, entry, manifest, report) != actual or digest(path) != actual:
            raise ValueError("候选在自主采用检查期间发生变化")
        validate_agent_acceptance(root, entry, state=state, file_digest=digest, read_json_fn=read_json)
        entry["status"] = "current"
        entry["user_approved"] = False
        state["current_artifacts"] = list(dict.fromkeys([*state.get("current_artifacts", []), artifact_id]))
        transaction = _commit_json_transaction_unlocked(root, {
            root / MANIFEST_PATH: manifest,
            root / "00_项目管理" / "project_state.json": state,
        }, reason="adopt initial agent-accepted artifact", write_json_fn=write_json)
        adopted = next((item for item in load_manifest(root)["artifacts"] if item.get("artifact_id") == artifact_id), None)
        selected = load_project_state(root)
        if (adopted is None or artifact_id not in selected["current_artifacts"]
                or not artifact_is_adopted(adopted, selected, root)):
            raise ValueError("自主采用事务已提交但验收回读未通过；不得交付或进入下游")
        return {"artifact": adopted, "agent_acceptance": entry["agent_acceptance"], "transaction": transaction}


def unchanged_director_usage(project, baseline, replacement, shot_ids) -> bool:
    """Prove a supplement's ordered scene context against two exact director files."""
    return _rules_unchanged_director_usage(
        project, baseline, replacement, shot_ids, file_digest=digest, read_json_fn=read_json
    )


def unchanged_director_edges(project, manifest, state, baseline, replacement) -> set[tuple[str, str]]:
    """Cut only direct edges with already adopted, unchanged image usage."""
    if (baseline.get('logical_id') != 'storyboard.package'
            or baseline.get('status') != 'current'
            or not artifact_is_adopted(baseline, state, project)):
        return set()
    kept = set()
    current = current_artifacts(manifest)
    logical_ids = [item.get('logical_id') for item in current]
    for item in current:
        if (item.get('type') != 'visual-supplement-image' or not item.get('agent_acceptance')
                or logical_ids.count(item.get('logical_id')) != 1
                or 'storyboard.package' not in (item.get('depends_on') or [])):
            continue
        try:
            report = validate_agent_acceptance(
                project, item, state=state, file_digest=digest, read_json_fn=read_json
            )
            validate_current_dependencies(item, manifest, state, project)
            if unchanged_director_usage(project, baseline, replacement, supplement_director_shots(item, report)):
                kept.add(('storyboard.package', item['logical_id']))
        except (KeyError, OSError, TypeError, ValueError):
            continue
    return kept


def asset_export_snapshot(project, entry, previous=None, *, file_digest=None):
    """Read a registered export once per locked operation, bound to its exact entry."""
    from .asset_refs import registered_output_snapshot

    identity = (project.resolve(), *(entry.get(key) for key in ('artifact_id', 'path_or_url', 'checksum')))
    if previous is not None and previous[0] == identity:
        return previous
    return identity, registered_output_snapshot(project, entry, file_digest=file_digest,
                                                include_discarded=entry.get('status') in {'current', 'stale'})


def asset_output_impact(project, manifest, baseline, replacement):
    """Find exact video segment impact against two verified asset output sets."""
    if baseline is None or replacement is None:
        return set(), {}
    from .revision_store import _generation_segments

    fields = ('path', 'sha256', 'purpose', 'view', 'state', 'output_kind')
    unchanged = {key for key, original in baseline.items() if key in replacement
                 and all(original.get(field) == replacement[key].get(field) for field in fields)}
    videos = [item for item in current_artifacts(manifest) if item.get('logical_id') == 'video.prompt']
    if not videos:
        videos = [item for item in manifest.get('artifacts', [])
                  if item.get('logical_id') == 'video.prompt' and item.get('status') == 'stale']
    if (len(videos) != 1 or videos[0].get('type') != 'video.prompt'
            or 'visual.asset.manifest' not in (videos[0].get('depends_on') or [])):
        return set(), {}
    item = videos[0]
    try:
        path = project_path(project, item['path_or_url'])
        if not path.is_relative_to(project.resolve()) or digest(path) != item.get('checksum'):
            return set(), {}
        segments = _generation_segments(read_json(path)) or []
        master_paths = {Path(selected['path']) for selected in baseline.values()}
        bound, affected = set(), []
        for row in segments:
            refs = row.get('materials', row.get('candidate_upload_order', []))
            if not isinstance(refs, list):
                return set(), {}
            row_keys = set()
            for ref in refs:
                if not isinstance(ref, dict):
                    return set(), {}
                if not (ref.get('asset_id') or ref.get('output_id')):
                    if ref.get('path') and project_path(project, ref['path']) in master_paths:
                        return set(), {}
                    continue
                key = (ref.get('asset_id'), ref.get('output_id'))
                selected = baseline.get(key)
                if (not selected or not ref.get('path') or project_path(project, ref['path']) != Path(selected['path'])
                        or ref.get('sha256') != selected['sha256']):
                    return set(), {}
                row_keys.add(key)
            bound.update(row_keys)
            if row_keys - unchanged:
                affected.append(row['segment_id'])
        if affected:
            return set(), {item['artifact_id']: affected}
        if bound:
            return {('visual.asset.manifest', item['logical_id'])}, {}
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        pass
    return set(), {}


def dependency_closure(manifest: dict[str, Any], roots: set[str], *, unchanged_edges=()) -> set[str]:
    """Follow the adopted branch, preferring current over stale for each ID.

    A stale version still carries the path to its current downstream dependents
    until it is replaced. Candidates and replaced/rejected versions are history,
    so their dependencies cannot invalidate the adopted branch.
    """
    active = current_artifacts(manifest)
    current_logical_ids = {item.get("logical_id") for item in active}
    active += [item for item in manifest.get("artifacts", [])
               if item.get("status") == "stale"
               and item.get("logical_id") not in current_logical_ids]
    dependents: dict[str, set[str]] = {}
    for item in active:
        logical_id = item.get("logical_id")
        if logical_id:
            for dependency in item.get("depends_on") or []:
                edge = str(dependency), str(logical_id)
                if edge not in unchanged_edges:
                    dependents.setdefault(edge[0], set()).add(edge[1])
    impacted: set[str] = set()
    pending = set(roots)
    while pending:
        current = pending.pop()
        if current not in impacted:
            impacted.add(current)
            pending.update(dependents.get(current, set()))
    return impacted


def stamp_user_approval(entry: dict[str, Any], approval_ref: str) -> dict[str, Any]:
    """给非正式稿件条目盖用户批准戳：旗与凭据必须同写，缺凭据不许盖旗。"""
    if not str(approval_ref or "").strip():
        raise ValueError("user_approved 盖戳必须提供 approval_ref 凭据")
    entry["user_approved"] = True
    entry["confirmation_ref"] = approval_ref
    return entry


@project_locked
def register_workspace_artifact(project_root: Path, artifact: dict[str, Any]) -> dict[str, Any]:
    """登记一个新产物（默认 candidate）。不覆盖用户已有确认，不删除任何文件。"""
    manifest = load_manifest(project_root)
    entry = append_workspace_candidate(project_root, manifest, artifact)
    save_manifest(project_root, manifest)
    return entry


@project_locked
def upsert_package_candidate(project_root, artifact):
    """Refresh an ordinary, unreviewed director/video draft without deleting its entry."""
    manifest = load_manifest(project_root)
    existing = next((row for row in manifest["artifacts"] if row["artifact_id"] == artifact["artifact_id"]), None)
    if existing is None:
        existing = append_workspace_candidate(project_root, manifest, artifact)
    else:
        identity = ("logical_id", "type", "path_or_url", "revision")
        if (existing.get("status") != "candidate" or existing.get("user_approved") is not False
                or any(k in existing for k in ("agent_acceptance", "revision_managed", "confirmation_ref",
                                               "revision_requested", "review_markdown", "reading_copy"))
                or existing.get("review_status") not in (None, "unreviewed")
                or any(existing.get(k) != artifact[k] for k in identity)):
            raise ValueError(f"产物已存在且不是同路径未审候选，不可原地刷新：{artifact['artifact_id']}")
        from .revision_store import candidate_test_context
        if existing.get("candidate_test") != (candidate_test_context(project_root) or {}).get("run_id"):
            raise ValueError("隔离试验候选仅能在原试验中刷新")
        existing.update(checksum=artifact["checksum"], depends_on=artifact["depends_on"])
    save_manifest(project_root, manifest)
    return existing


def require_writable_package_path(project, path, *, manifest=None):
    """Reject in-place changes to bound package bytes while holding the project lock."""
    manifest = load_manifest(project) if manifest is None else manifest
    for entry in manifest["artifacts"]:
        if (entry.get("status") in {"current", "stale"} or entry.get("user_approved")
                or "agent_acceptance" in entry):
            bound = entry.get("path_or_url")
            if bound and project_path(project, bound) == path:
                raise ValueError(f"稿件路径已绑定产物 {entry['artifact_id']}，请用 init --from-package 另存新修订")


def pending_narrative_candidate(manifest, artifact_id, *, active_candidate_id=None):
    entries = [entry for entry in manifest["artifacts"] if entry.get("logical_id") == "narrative.package"]
    if artifact_id != active_candidate_id and any(entry["status"] in {"current", "stale"} for entry in entries):
        raise ValueError("编导稿已有正式版本，返修须走活动变更案")
    for entry in entries:
        if entry["artifact_id"] == artifact_id and entry["status"] == "candidate" and not entry.get("candidate_test"):
            return entry
    raise ValueError(f"编导返修来源不再是待审候选：{artifact_id}")


def append_workspace_candidate(project_root, manifest, artifact):
    """Validate and append in memory. The caller owns the project lock and manifest save."""
    required = {"artifact_id", "logical_id", "type", "path_or_url"}
    missing = sorted(required - set(artifact))
    if missing:
        raise ValueError(f"产物缺少字段：{missing}")
    if any(item.get("artifact_id") == artifact.get("artifact_id") for item in manifest.get("artifacts", [])):
        raise ValueError(f"产物已存在：{artifact.get('artifact_id')}")
    entry = dict(artifact)
    if (entry.get("logical_id") in _FORMAL_PACKAGE_LOGICAL_IDS
            and entry.get("status", "candidate") != "candidate"):
        raise ValueError("正式稿件只能先登记为 candidate；须经采用或变更提交入口完成来源/分段校验")
    from .revision_store import candidate_test_context
    testing = candidate_test_context(project_root)
    if testing:
        if entry.get("status", "candidate") != "candidate" or entry.get("user_approved", False) is not False:
            raise ValueError("候选测试不能登记正式产物")
        entry.update(candidate_test=testing["run_id"], review_status="unreviewed", production_blocked=True)
    entry.setdefault("status", "candidate")
    entry.setdefault("revision", "")
    entry.setdefault("depends_on", [])
    entry.setdefault("user_approved", False)
    entry.setdefault("created_at", utc_now())
    if entry["status"] not in ARTIFACT_STATUSES:
        raise ValueError(f"未知产物状态：{entry['status']}")
    manifest.setdefault("artifacts", []).append(entry)
    return entry


def mark_impacted_artifacts_stale(
    manifest: dict[str, Any],
    changed_ids: set[str],
    reason: str,
    revision: str,
    *,
    unchanged_edges=(),
    asset_output_segments=None,
) -> InvalidationReport:
    """把直接或间接依赖变化项的 current 产物标为 stale。

    按 `depends_on` 反向遍历：从变化项出发，沿依赖边找到所有受影响的 logical_id，
    只修改清单状态，不移动或删除文件。
    """
    changed = set(changed_ids)
    if not changed:
        return InvalidationReport(set(), reason, revision)
    impacted = dependency_closure(manifest, changed, unchanged_edges=unchanged_edges)
    stale_ids: set[str] = set()
    now = utc_now()
    for item in manifest.get("artifacts", []):
        logical_id = item.get("logical_id")
        exact_asset_event = asset_output_segments is not None and logical_id == 'video.prompt'
        scope = (asset_output_segments or {}).get(item.get('artifact_id'))
        if scope and any(dep in impacted for dep in (item.get('depends_on') or []) if dep != 'visual.asset.manifest'):
            scope = None
        scope_fields = ({'asset_output_segment_ids': scope} if scope else {'asset_output_scope': 'unknown'}) if exact_asset_event else {}
        stale_reason = {"reason": reason, "revision": revision, "at": now, **scope_fields}
        if item.get("status") == "current" and logical_id in impacted:
            stale_ids.add(str(logical_id))
            item["status"] = "stale"
            item.setdefault("stale_reasons", []).append(stale_reason)
        elif exact_asset_event and item.get('status') == 'stale' and logical_id in impacted:
            reasons = item.setdefault('stale_reasons', [])
            prior = next((entry for entry in reversed(reasons)
                          if 'asset_output_segment_ids' in entry or 'asset_output_scope' in entry), {})
            if any(prior.get(key) != value for key, value in scope_fields.items()):
                reasons.append(stale_reason)
    return InvalidationReport(stale_ids, reason, revision)


@project_locked
def promote_candidate(project_root: Path, logical_id: str, artifact_id: str, *,
                      previous_asset_snapshot=None, file_digest=None) -> PromotionReport:
    """确认新候选产物：新版本设 current，同一 logical_id 的旧版本变 superseded。"""
    from .revision_store import require_production
    require_production(project_root)
    manifest = load_manifest(project_root)
    new_item = next((item for item in manifest.get("artifacts", []) if item.get("artifact_id") == artifact_id), None)
    if new_item is None:
        raise ValueError(f"找不到产物：{artifact_id}")
    if new_item.get("logical_id") != logical_id:
        raise ValueError("候选的 logical_id 与替换目标不一致")
    if (new_item.get("agent_acceptance") or
            new_item.get("type") == "visual-supplement-image" and new_item.get("user_approved") is not True):
        raise ValueError("通用 promote_candidate 不能自主采用；请使用自主采用或变更提交入口")
    if logical_id in _FORMAL_PACKAGE_LOGICAL_IDS and new_item.get("status") != "candidate":
        raise ValueError("只能正式采用 candidate 产物")
    submission_sha256 = validate_candidate_submission(project_root, new_item, manifest)
    if logical_id in _FORMAL_PACKAGE_LOGICAL_IDS and not submission_sha256:
        raise ValueError("旧稿件/未识别结构不能晋升为 current；仅保留历史读取")
    if logical_id in _FORMAL_PACKAGE_LOGICAL_IDS:
        raise ValueError("通用 promote_candidate 不能正式采用稿件；请使用 adopt-package 或 revision_control.commit_change")
    active = [item for item in manifest.get("artifacts", [])
              if item.get("logical_id") == logical_id
              and item.get("artifact_id") != artifact_id
              and item.get("status") in {"current", "stale"}]
    if any(item.get("agent_acceptance") for item in active):
        raise ValueError("通用 promote_candidate 不能替换已自主采用产物；请使用 revision_control")
    if len(active) > 1:
        raise ValueError("同一 logical_id 对应多个有效/待返工产物，先明确独立替换对象，不能整组覆盖")
    # Compute on the adopted graph before replacement; existing manual callers
    # may already have invalidated it, so stale rows must remain idempotent.
    if logical_id == 'visual.asset.manifest':
        if new_item.get('user_approved') is not True:
            raise ValueError('资产清单须有用户对准确图片的确认')
        replacement = asset_export_snapshot(project_root, new_item, file_digest=file_digest)[1]
        if replacement is None:
            raise ValueError('资产表含未获用户确认或字节不符的输出')
        baseline = (asset_export_snapshot(project_root, active[0], previous_asset_snapshot, file_digest=file_digest)[1]
                    if active else None)
        unchanged_edges, segments = asset_output_impact(project_root, manifest, baseline, replacement)
        mark_impacted_artifacts_stale(manifest, {logical_id}, '采用了新的资产表',
                                     new_item.get('revision', ''), unchanged_edges=unchanged_edges,
                                     asset_output_segments=segments)
    elif active:
        mark_impacted_artifacts_stale(manifest, {logical_id},
                                     "上游产物已采用新版本，需复核准确下游依赖", new_item.get("revision", ""))
    superseded: list[str] = []
    now = utc_now()
    for item in manifest.get("artifacts", []):
        if item.get("logical_id") != logical_id or item.get("artifact_id") == artifact_id:
            continue
        if item.get("status") in {"current", "stale"}:
            superseded.append(item.get("artifact_id"))
            item["status"] = "superseded"
            item["superseded_at"] = now
    new_item["status"] = "current"
    if submission_sha256 and not new_item.get("checksum"):
        new_item["checksum"] = submission_sha256
    save_manifest(project_root, manifest)
    return PromotionReport(logical_id, artifact_id, superseded)


def cache_file_digests(read_digest=None, *, check_for_changes=False):
    """Reuse file digests within one operation, optionally rechecking file identity."""
    return _store_cache_file_digests(digest if read_digest is None else read_digest, check_for_changes=check_for_changes)


def verify_image_confirmation(path, receipt, *, file_digest=None):
    """Verify new byte-bound receipts; do not invent hashes for older approvals."""
    return _store_verify_image_confirmation(path, receipt, file_digest=digest if file_digest is None else file_digest)


def read_agent_acceptance(project, entry, report_path, *, state=None, file_digest=None, read_json_fn=None):
    """Return the acceptance pointer and the report validated from those exact bytes."""
    return _rules_read_agent_acceptance(
        project,
        entry,
        report_path,
        state=state,
        file_digest=digest if file_digest is None else file_digest,
        read_json_fn=read_json if read_json_fn is None else read_json_fn,
    )


def validate_agent_acceptance(project, entry, *, state=None, file_digest=None, read_json_fn=None):
    """Recheck immutable evidence for consumption; never produces confirmation."""
    return _rules_validate_agent_acceptance(
        project,
        entry,
        state=state,
        file_digest=digest if file_digest is None else file_digest,
        read_json_fn=read_json if read_json_fn is None else read_json_fn,
    )


def formal_adoption(entry, root):
    """Return the completed, hash-bound adoption evidence for a bundled artifact."""
    return _rules_formal_adoption(entry, root, file_digest=digest, read_json_fn=read_json)


def artifact_is_confirmed(entry, state, root=None):
    return _rules_artifact_is_confirmed(entry, state, root, file_digest=digest, read_json_fn=read_json)


def require_current_agent_acceptance(entry, state, root, *, file_digest=None):
    """Return the validated report for a currently adopted, agent-accepted artifact."""
    return _rules_require_current_agent_acceptance(
        entry, state, root, file_digest=digest if file_digest is None else file_digest, read_json_fn=read_json
    )


def artifact_is_adopted(entry, state, root=None):
    """Read human adoption or separately authorized, byte-bound agent acceptance."""
    return _rules_artifact_is_adopted(entry, state, root, file_digest=digest, read_json_fn=read_json)


def validate_current_dependencies(entry, manifest, state, root, *, checked=None, file_digest=None, read_payload=None):
    """Read-only consumption check; never resurrect historical files as current."""
    return _rules_validate_current_dependencies(
        entry,
        manifest,
        state,
        root,
        checked=checked,
        file_digest=digest if file_digest is None else file_digest,
        read_payload=read_json if read_payload is None else read_payload,
        is_adopted_fn=artifact_is_adopted,
    )
