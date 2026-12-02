"""Deterministic, file-backed change control for local project revisions.

This module deliberately tracks project facts only: one active change, its
frozen artifact scope, candidate receipts, reviews, and user confirmations.
It never selects or starts an Agent, stores thread state, or decides a stage.
"""

from __future__ import annotations

import json
import copy
import hashlib
import uuid
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Iterable

from . import confirmation_scope
from .acceptance_rules import is_variant_revision_baseline, variant_baseline_is_pending
from .errors import RevisionControlError
from .artifacts import (dependency_closure, mark_impacted_artifacts_stale,
                        unchanged_director_edges, validate_candidate_submission, validate_agent_submission)
from .io import (
    PROJECT_LOCK_RELATIVE,
    TRANSACTION_ROOT,
    canonical_json_bytes,
    file_lock,
    project_lock,
    recover_transactions as _io_recover_transactions,
    normalized_text_sha256,
    read_json,
    sha256_file,
    sha256_json,
    utc_now,
    write_bytes,
    write_json,
)
from .manifest_store import load_manifest, project_path
from .project_state import (
    load_project_state, reconcile_current_artifacts, render_project_state_markdown,
    validate_project_state,
)
from .revision_store import (
    CONTROL_RELATIVE,
    CONTROL_SCHEMA_VERSION,
    LOCK_RELATIVE,
    MANAGE,
    TIER_VALUES,
    _commit_json_transaction_unlocked as _store_commit_json_transaction_unlocked,
    _control_default,
    _generation_segments,
    _json_bytes,
    _load_control as _store_load_control,
    _transaction_dir,
    _validate_segment_reconciliation as _store_validate_segment_reconciliation,
    guard_action as _store_guard_action,
    inspect_revision_status as _store_inspect_revision_status,
    show_change as _store_show_change,
)


REPO_ROOT = Path(__file__).resolve().parents[2]


def ensure_clean_repo_for_external_rework(project_root: Path):
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("MSB_ALLOW_DIRTY_REPO") == "1":
        return
    project = project_root.resolve()
    if any(project.is_relative_to(root.resolve()) for root in
           (REPO_ROOT, Path("/tmp"), Path("/private/tmp"), Path(tempfile.gettempdir()))):
        return
    if not (REPO_ROOT / ".git").exists():
        return
    try:
        status = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--", "scripts", "skills", "schemas"],
            capture_output=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("无法核验仓库源码状态，请检查 Git 后重试") from exc
    if status.stdout.strip():
        raise ValueError("检测到仓库源码（scripts/skills/schemas）存在未提交改动：推进业务项目返修时禁止顺手修改底层框架代码或陪跑全仓单测；请先恢复仓库干净状态专注当前项目交片，框架优化点记入项目 00_项目管理/待优化记录.md 结案后单修（确属人工授权联调可设 MSB_ALLOW_DIRTY_REPO=1）。")


class _DeliveryProjectBindingError(RevisionControlError):
    """A delivery report needs a fresh readback of the platform project ID."""


def _load_control(project: Path) -> dict[str, Any]:
    return _store_load_control(project, read_json_fn=read_json)


def _validate_segment_reconciliation(project: Path, baseline: dict[str, Any], candidate: Any) -> None:
    _store_validate_segment_reconciliation(project, baseline, candidate, read_json_fn=read_json)


def guard_action(
    project: Path,
    *,
    logical_ids: list[str],
    change_id: str | None = None,
) -> dict[str, Any]:
    return _store_guard_action(project, logical_ids=logical_ids, change_id=change_id, read_json_fn=read_json)


def show_change(project: Path) -> dict[str, Any]:
    return _store_show_change(project, read_json_fn=read_json)


_SCRIPT_REVIEW_TRACKING = {"website_publication_started", "reading_copy", "review_markdown"}


def _manifest_digest(manifest: dict[str, Any], candidate: dict | None = None, *, legacy_timestamp=False) -> str:
    if candidate and candidate.get("logical_id") == "narrative.package":
        manifest = {**manifest, "artifacts": [
            {key: value for key, value in item.items() if key not in _SCRIPT_REVIEW_TRACKING}
            if item.get("artifact_id") == candidate["artifact_id"] else item
            for item in manifest["artifacts"]
        ]}
        if not legacy_timestamp:
            # Publishing or refreshing the reading copy updates this bookkeeping timestamp.
            manifest.pop("updated_at", None)
    return sha256_json(manifest)


def _within_project(project: Path, value: str | Path) -> tuple[Path, str]:
    resolved = project_path(project, str(value)).resolve()
    try:
        relative = resolved.relative_to(project)
    except ValueError as exc:
        raise RevisionControlError(f"候选文件必须位于项目内：{resolved}") from exc
    if not resolved.is_file():
        raise RevisionControlError(f"候选文件不存在或不是普通文件：{resolved}")
    return resolved, relative.as_posix()


def _destination_within_project(project: Path, value: str | Path) -> tuple[Path, str]:
    resolved = project_path(project, str(value)).resolve()
    try:
        relative = resolved.relative_to(project)
    except ValueError as exc:
        raise RevisionControlError(f"候选目标必须位于项目内：{resolved}") from exc
    if resolved.exists():
        raise RevisionControlError(f"T0 候选目标已存在，拒绝覆盖：{resolved}")
    return resolved, relative.as_posix()


def _current_by_logical(manifest: dict[str, Any], logical_id: str, *, allow_stale: bool = False,
                        variant_project: Path | None = None) -> dict[str, Any]:
    found = [
        item for item in manifest.get("artifacts", [])
        if item.get("logical_id") == logical_id
        and (item.get("status") == "current" or item.get("status") == "stale" and (
            allow_stale or variant_project is not None and logical_id == "narrative.package"
            and is_variant_revision_baseline(variant_project, item)))
    ]
    if len(found) != 1:
        raise RevisionControlError(f"{logical_id} 必须恰有一个 current 产物，实际 {len(found)} 个")
    return found[0]


def _dependency_closure(manifest: dict[str, Any], roots: Iterable[str]) -> list[str]:
    return sorted(dependency_closure(manifest, {str(item) for item in roots}))


def _assert_active(control: dict[str, Any], change_id: str) -> dict[str, Any]:
    active = control.get("active_change")
    if not isinstance(active, dict) or active.get("change_id") != change_id:
        raise RevisionControlError(f"活动变更案不存在：{change_id}")
    return active


def _assert_manifest_head(change: dict[str, Any], manifest: dict[str, Any]) -> None:
    if not _manifest_head_matches(change, manifest):
        raise RevisionControlError("产物清单已变化，必须重新 inspect/open 变更案")


def _manifest_head_matches(change: dict[str, Any], manifest: dict[str, Any]) -> bool:
    expected = change.get("manifest_sha256")
    candidate = change.get("candidate_receipt")
    return (expected == _manifest_digest(manifest, candidate)
            or bool(candidate and candidate.get("logical_id") == "narrative.package"
                    and expected == _manifest_digest(manifest, candidate, legacy_timestamp=True)))


def _append_confirmation(state: dict[str, Any], receipt: dict[str, Any]) -> None:
    state.setdefault("user_confirmations", []).append(receipt)


def _commit_json_transaction_unlocked(
    project: Path,
    updates: dict[Path, Any],
    *,
    reason: str,
    transaction_id: str | None = None,
    fail_after: int | None = None,
    preserve_state_extensions: bool = False,
) -> dict[str, Any]:
    return _store_commit_json_transaction_unlocked(
        project,
        updates,
        reason=reason,
        transaction_id=transaction_id,
        fail_after=fail_after,
        preserve_state_extensions=preserve_state_extensions,
        write_json_fn=write_json,
    )


def recover_transactions(project: Path) -> list[dict[str, Any]]:
    """Finish committed intents and safely close prepared-but-undecided work."""
    return _io_recover_transactions(project, read_json_fn=read_json)


def inspect_change(project: Path, logical_ids: list[str], candidate: str | None = None) -> dict[str, Any]:
    """Return a conservative tier floor. Only proven equivalence receives T0."""
    project = project.resolve()
    manifest = load_manifest(project)
    if not logical_ids:
        raise RevisionControlError("inspect 至少需要一个 --target-logical-id")
    bases = [_current_by_logical(manifest, item, variant_project=project) for item in logical_ids]
    tier = "T2"
    reason = "semantic_review_required"
    unchanged_edges = set()
    if candidate is not None and len(bases) == 1 and bases[0].get("status") == "current":
        candidate_path, relative = _within_project(project, candidate)
        source_raw = str(bases[0].get("path_or_url") or "")
        source = project_path(project, source_raw).resolve()
        if source.is_file():
            same = False
            if source.suffix.lower() == ".json" and candidate_path.suffix.lower() == ".json":
                try:
                    payload = read_json(candidate_path)
                    same = canonical_json_bytes(read_json(source)) == canonical_json_bytes(payload)
                    if (not same and bases[0].get("logical_id") == "storyboard.package"
                            and isinstance(payload, dict)):
                        replacement = {**bases[0], "path_or_url": relative, "status": "candidate",
                                       "revision": payload.get("revision"), "checksum": sha256_file(candidate_path)}
                        unchanged_edges = unchanged_director_edges(project, manifest, load_project_state(project),
                                                                   bases[0], replacement)
                except (OSError, json.JSONDecodeError):
                    same = False
            elif source.suffix.lower() in {".md", ".txt", ".json", ".yaml", ".yml"}:
                same = normalized_text_sha256(source) == normalized_text_sha256(candidate_path)
            else:
                same = sha256_file(source) == sha256_file(candidate_path)
            if same:
                tier, reason = "T0", "proven_equivalent_candidate"
    freeze = [] if tier == "T0" else sorted(dependency_closure(manifest, set(logical_ids),
                                                              unchanged_edges=unchanged_edges))
    return {
        "tier": tier,
        "reason": reason,
        "targets": [{"logical_id": item.get("logical_id"), "artifact_id": item.get("artifact_id"), "revision": item.get("revision")} for item in bases],
        "frozen_logical_ids": freeze,
        "manifest_sha256": _manifest_digest(manifest),
    }


def open_change(
    project: Path,
    *,
    change_id: str,
    tier: str,
    logical_ids: list[str],
    reason: str,
    evidence_refs: list[str] | None = None,
    authorization_id: str | None = None,
) -> dict[str, Any]:
    ensure_clean_repo_for_external_rework(project)
    if tier not in TIER_VALUES:
        raise RevisionControlError(f"未知 tier：{tier}")
    if len(set(logical_ids)) != 1:
        raise RevisionControlError("最小返工机制一次只处理一个目标逻辑 ID；请拆分为独立变更案")
    project = project.resolve()
    with project_lock(project):
        control = _load_control(project)
        if control.get("active_change") is not None:
            raise RevisionControlError("每个项目同时只能有一个活动变更案")
        manifest = load_manifest(project)
        bases = [_current_by_logical(manifest, item, allow_stale=authorization_id is not None,
                                     variant_project=project) for item in logical_ids]
        for item in bases:
            if variant_baseline_is_pending(project, item) and (
                    tier == "T0" or not is_variant_revision_baseline(project, item)):
                raise RevisionControlError("变体待返修基线须有源版本证据及适用的语义变更级别")
            if item.get("status") == "stale":
                source = project_path(project, item.get("path_or_url", ""))
                if (not (item.get("agent_acceptance") or item.get("user_approved"))
                        or not item.get("checksum") or not source.is_file()
                        or sha256_file(source) != item["checksum"]):
                    raise RevisionControlError("失效基线须有原采用依据及未变化的准确文件字节")
        authorization = None
        if authorization_id is not None:
            from .revision_store import require_production
            from .acceptance_rules import require_workflow_authorization, skill_for_artifact
            require_production(project)
            skill = skill_for_artifact(bases[0])
            grant = require_workflow_authorization(project, authorization_id, skill)
            authorization = {"id": authorization_id, "sha256": sha256_json(grant), "skill": skill}
        change = {
            "change_id": change_id,
            "tier": tier,
            "reason": reason,
            "evidence_refs": list(evidence_refs or []),
            "targets": [
                {"logical_id": item["logical_id"], "artifact_id": item["artifact_id"], "revision": item.get("revision"), "checksum": item.get("checksum")}
                for item in bases
            ],
            "frozen_logical_ids": [] if tier == "T0" else _dependency_closure(manifest, logical_ids),
            "impact_gate": "not_required" if tier == "T0" else "awaiting_confirmation",
            "status": "awaiting_candidate" if tier == "T0" else "awaiting_impact_confirmation",
            "manifest_sha256": _manifest_digest(manifest),
            "opened_at": utc_now(),
            "candidate_receipt": None,
            "review": None,
        }
        if authorization is not None:
            change["workflow_authorization"] = authorization
            change["impact_gate"] = "authorized"
            change["status"] = "awaiting_candidate"
        control["active_change"] = change
        return _commit_json_transaction_unlocked(project, {project / CONTROL_RELATIVE: control}, reason="open revision change")


def materialize_t0(
    project: Path,
    *,
    change_id: str,
    source_path: str,
    destination_path: str,
    transform: str,
) -> dict[str, Any]:
    """Create a new mechanically equivalent candidate without invoking an Agent."""
    if transform not in {"canonical-json", "copy"}:
        raise RevisionControlError("T0 仅支持 canonical-json 或 copy")
    project = project.resolve()
    with project_lock(project):
        control = _load_control(project)
        change = _assert_active(control, change_id)
        if change.get("tier") != "T0" or change.get("status") != "awaiting_candidate":
            raise RevisionControlError("materialize-t0 仅适用于等待候选的 T0 变更案")
        source, _ = _within_project(project, source_path)
        destination, relative = _destination_within_project(project, destination_path)
        if transform == "canonical-json":
            if source.suffix.lower() != ".json":
                raise RevisionControlError("canonical-json 仅支持 JSON 文件")
            try:
                value = read_json(source)
            except (OSError, json.JSONDecodeError) as exc:
                raise RevisionControlError(f"T0 源 JSON 无法解析：{source}") from exc
            write_json(destination, value)
            if canonical_json_bytes(value) != canonical_json_bytes(read_json(destination)):
                raise RevisionControlError("T0 JSON 规范化后内容不一致")
        else:
            write_bytes(destination, source.read_bytes())
            if sha256_file(source) != sha256_file(destination):
                raise RevisionControlError("T0 文件复制后摘要不一致")
        return {"path": relative, "transform": transform, "sha256": sha256_file(destination), "bytes": destination.stat().st_size}


def confirm_impact(project: Path, *, change_id: str, approval_ref: str) -> dict[str, Any]:
    if not approval_ref.strip():
        raise RevisionControlError("影响确认必须提供 approval_ref")
    project = project.resolve()
    with project_lock(project):
        control = _load_control(project)
        change = _assert_active(control, change_id)
        if change.get("status") != "awaiting_impact_confirmation":
            raise RevisionControlError("当前变更案不等待影响确认")
        manifest = load_manifest(project)
        _assert_manifest_head(change, manifest)
        receipt = {"kind": "revision-impact", "change_id": change_id, "approval_ref": approval_ref, "at": utc_now()}
        change["impact_gate"] = "confirmed"
        change["impact_confirmation"] = receipt
        change["status"] = "awaiting_candidate"
        state = load_project_state(project)
        _append_confirmation(state, receipt)
        return _commit_json_transaction_unlocked(project, {
            project / CONTROL_RELATIVE: control,
            project / MANAGE / "project_state.json": state,
        }, reason="confirm revision impact")


_CANDIDATE_REFRESH_STATUSES = {
    "awaiting_candidate",
    "awaiting_review",
    "awaiting_candidate_confirmation",
    "blocked",
}


def request_script_revision(project: Path, *, review_ref: str, artifact_id: str | None = None,
                            source_binding: dict | None = None, quote: str | None = None) -> dict[str, Any]:
    """Record a rejection against the still-pending narrative with these exact bytes."""
    if not review_ref.strip() or (source_binding is None and (not artifact_id or not quote or not quote.strip())):
        raise RevisionControlError("编导打回须提供待审产物 ID、用户原话和准确消息位置")
    project = project.resolve()
    with project_lock(project):
        from .revision_store import require_production
        require_production(project)
        manifest = load_manifest(project)
        entries = [row for row in manifest["artifacts"]
                   if row.get("logical_id") == "narrative.package" and row.get("status") == "candidate"
                   and not row.get("user_approved") and not row.get("agent_acceptance")
                   and not row.get("candidate_test")
                   and (artifact_id is None or row.get("artifact_id") == artifact_id)]
        if source_binding is not None:
            bound_path = project_path(project, source_binding["path"])
            entries = [row for row in entries if project_path(project, row["path_or_url"]) == bound_path
                       and row.get("revision") == source_binding["revision"]
                       and row.get("checksum") == source_binding["sha256"]]
        if not entries and source_binding is not None:
            return {"recorded": False, "status": "no_matching_candidate"}
        if len(entries) != 1:
            raise RevisionControlError("须匹配唯一待审编导候选")
        entry = entries[0]
        source, _ = _within_project(project, entry["path_or_url"])
        if sha256_file(source) != entry.get("checksum"):
            raise RevisionControlError("待审编导候选已偏离登记字节，不能登记打回")
        if entry.get("revision_requested"):
            return {"recorded": True, "artifact_id": entry["artifact_id"], "already_requested": True}
        control = _load_control(project)
        active = control.get("active_change") or {}
        updates = {project / MANAGE / "artifact_manifest.json": manifest}
        candidate = active.get("candidate_receipt") or {}
        active_candidate = candidate.get("artifact_id") == entry["artifact_id"]
        head_matches = active_candidate and _manifest_head_matches(active, manifest)
        entry.update(revision_requested=True, revision_requested_at=utc_now(), revision_request_ref=review_ref)
        if quote is not None:
            entry["revision_request_quote"] = quote
        if active_candidate:
            if head_matches:
                active["manifest_sha256"] = _manifest_digest(manifest, candidate)
            active["status"] = "blocked"
            updates[project / CONTROL_RELATIVE] = control
        _commit_json_transaction_unlocked(project, updates, reason="request script revision")
        return {"recorded": True, "artifact_id": entry["artifact_id"]}


def record_candidate(
    project: Path,
    *,
    change_id: str,
    artifact_id: str,
    logical_id: str,
    artifact_type: str,
    candidate_path: str,
    revision: str,
    depends_on: list[str] | None = None,
    artifact_metadata: dict[str, Any] | None = None,
    script_reading: dict[str, Any] | None = None,
    replaces_script: dict[str, Any] | None = None,
    expected_checksum: str | None = None,
) -> dict[str, Any]:
    if artifact_metadata is not None and (
            artifact_type != "visual-supplement-image"
            or not isinstance(artifact_metadata, dict)
            or set(artifact_metadata) - {"quality_evidence", "product_reference", "source_receipt"}):
        raise RevisionControlError("图片候选元数据只允许质量证据、产品参考与来源回执；不能注入采用身份")
    project = project.resolve()
    with project_lock(project):
        control = _load_control(project)
        change = _assert_active(control, change_id)
        if change.get("status") not in _CANDIDATE_REFRESH_STATUSES:
            raise RevisionControlError("当前变更案不接受候选")
        if change.get("tier") != "T0" and change.get("impact_gate") not in {"confirmed", "authorized"}:
            raise RevisionControlError("当前变更案尚未完成影响确认，不能登记候选")
        if logical_id not in {item["logical_id"] for item in change.get("targets") or []}:
            raise RevisionControlError("候选不属于活动变更案的目标产物")
        prior_receipt = change.get("candidate_receipt")
        if isinstance(prior_receipt, dict) and prior_receipt.get("logical_id") != logical_id:
            raise RevisionControlError("候选不属于活动变更案的目标产物")
        manifest = load_manifest(project)
        _assert_manifest_head(change, manifest)
        existing_cand = next(
            (item for item in (manifest.get("artifacts") or []) if item.get("artifact_id") == artifact_id),
            None,
        )
        source, relative = _within_project(project, candidate_path)
        checksum = sha256_file(source)
        if expected_checksum is not None and checksum != expected_checksum:
            raise RevisionControlError("候选已偏离通过校验的 SHA-256，请重新运行 register")
        same_change = isinstance(prior_receipt, dict) and prior_receipt.get("artifact_id") == artifact_id
        reading_fields = {}
        if script_reading is not None:
            prepared_source, reading = script_reading["source_json"], script_reading["markdown"]
            reading_path, _ = _within_project(project, reading["path"])
            if (logical_id != "narrative.package" or project_path(project, prepared_source["path"]) != source
                    or prepared_source["revision"] != revision or prepared_source["sha256"] != checksum
                    or sha256_file(reading_path) != reading["sha256"]):
                raise RevisionControlError("阅读稿或候选源稿已偏离送审时字节")
            field = "review_markdown" if prepared_source["awaiting_subtitle_approval_ids"] else "reading_copy"
            reading_fields[field] = copy.deepcopy(reading)
        if existing_cand and existing_cand.get("revision_requested"):
            raise RevisionControlError("本版已收到返修请求，须另存新修订并指定被替代的候选")
        if (existing_cand and logical_id == "narrative.package" and existing_cand.get("website_publication_started")
                and checksum != existing_cand.get("checksum")):
            raise RevisionControlError("已发布候选须先登记打回，再另存新修订")
        if prior_receipt and not same_change and logical_id == "narrative.package":
            old = next((item for item in manifest["artifacts"]
                        if item.get("artifact_id") == prior_receipt["artifact_id"]), None)
            if old and old.get("revision_requested"):
                if (not replaces_script or replaces_script.get("artifact_id") != old["artifact_id"]
                        or existing_cand or old.get("revision") == revision
                        or project_path(project, old["path_or_url"]) == source
                        or sha256_file(project_path(project, old["path_or_url"])) != old["checksum"]):
                    raise RevisionControlError("请用 prepare --replaces 指定准确打回候选，另存新修订与稿件")
                reading_fields.update(replaces=old["artifact_id"], revision_changes=replaces_script["revision_changes"])
                old.update(status="superseded", superseded_by=artifact_id, superseded_at=utc_now())
                old.update({key: replaces_script[key] for key in ("user_edited_reading", "reading_copy", "review_markdown")
                            if key in replaces_script})
            elif replaces_script:
                raise RevisionControlError("替代候选须对应本变更案中已打回的待审稿")
        elif replaces_script:
            raise RevisionControlError("替代候选须对应本变更案中已打回的待审稿")
        if existing_cand is not None:
            same_candidate = (
                existing_cand.get("status") == "candidate"
                and existing_cand.get("user_approved") is False
                and "agent_acceptance" not in existing_cand
                and existing_cand.get("logical_id") == logical_id
                and existing_cand.get("type") == artifact_type
            )
            # Only take over plain pre-registrations. Never discard review, experiment or approval metadata.
            plain_fields = {"artifact_id", "logical_id", "type", "revision", "path_or_url", "depends_on",
                            "status", "user_approved", "created_at", "checksum"}
            pre_registered = (
                prior_receipt is None and logical_id in {"storyboard.package", "video.prompt"}
                and artifact_type == logical_id and set(existing_cand) <= plain_fields
                and existing_cand.get("path_or_url") == relative and existing_cand.get("revision") == revision
                and existing_cand.get("checksum") == checksum
            )
            if not (same_candidate and (same_change or pre_registered)):
                raise RevisionControlError(f"候选 artifact_id 已存在：{artifact_id}；请核对原候选的路径、修订、字节和变更案归属")
        baseline_ref = next(item for item in change["targets"] if item["logical_id"] == logical_id)
        prior_item = next(item for item in manifest["artifacts"] if item.get("artifact_id") == baseline_ref["artifact_id"])
        if logical_id == "video.prompt":
            _validate_segment_reconciliation(project, {**baseline_ref, "path_or_url": prior_item.get("path_or_url")},
                read_json(source) if source.suffix.lower() == ".json" else None)
        if source.suffix.lower() == '.json':
            payload = read_json(source)
            if isinstance(payload, dict) and 'revision' in payload and payload['revision'] != revision:
                raise RevisionControlError('候选 JSON revision 与登记修订不一致')
        base_manifest_sha = (
            prior_receipt.get("base_manifest_sha256")
            if isinstance(prior_receipt, dict) and prior_receipt.get("base_manifest_sha256")
            else change["manifest_sha256"]
        )
        receipt = {
            "artifact_id": artifact_id,
            "logical_id": logical_id,
            "path": relative,
            "revision": revision,
            "bytes": source.stat().st_size,
            "sha256": checksum,
            "base_manifest_sha256": base_manifest_sha,
            "recorded_at": utc_now(),
        }
        if existing_cand is not None and same_change and logical_id == "narrative.package":
            for key in ("replaces", "revision_changes"):
                if key in existing_cand:
                    reading_fields[key] = existing_cand[key]
            if checksum == existing_cand.get("checksum"):
                if "website_publication_started" in existing_cand:
                    reading_fields["website_publication_started"] = existing_cand["website_publication_started"]
                if script_reading is None:
                    reading_fields.update({key: existing_cand[key] for key in ("reading_copy", "review_markdown")
                                           if key in existing_cand})
        receipt.update({key: reading_fields[key] for key in ("reading_copy", "review_markdown")
                        if key in reading_fields})
        effective_depends_on = list(depends_on) if depends_on is not None else list(prior_item.get("depends_on", []))
        if (existing_cand is not None and not same_change
                and existing_cand.get("depends_on") != effective_depends_on):
            raise RevisionControlError("预登记候选的依赖与变更案不一致")
        cand_entry = {
            "artifact_id": artifact_id,
            "logical_id": logical_id,
            "type": artifact_type,
            "revision": revision,
            "status": "candidate",
            "path_or_url": relative,
            "depends_on": effective_depends_on,
            "checksum": checksum,
            "revision_managed": True,
            "user_approved": False,
            "created_at": existing_cand.get("created_at", utc_now()) if existing_cand is not None else utc_now(),
            **copy.deepcopy(artifact_metadata or {}),
            **reading_fields,
        }
        if existing_cand is not None:
            if (same_change and existing_cand == cand_entry
                    and all(prior_receipt.get(k) == v for k, v in receipt.items() if k != "recorded_at")):
                return {"state": "unchanged", "files": [], "artifact_id": artifact_id}
            existing_cand.clear()
            existing_cand.update(cand_entry)
            target_item = existing_cand
        else:
            manifest.setdefault("artifacts", []).append(cand_entry)
            target_item = manifest["artifacts"][-1]
        change["candidate_receipt"] = receipt
        change["review"] = None
        if "reviews" in change:
            change["reviews"] = {}
        change.pop("candidate_confirmation", None)
        change.pop("candidate_acceptance", None)
        if logical_id == "storyboard.package" and change.get("tier") != "T0":
            edges = unchanged_director_edges(project, manifest, load_project_state(project),
                                             prior_item, target_item)
            change["frozen_logical_ids"] = sorted(dependency_closure(manifest, {logical_id}, unchanged_edges=edges))
        change["manifest_sha256"] = _manifest_digest(manifest, receipt)
        change["status"] = "awaiting_candidate_confirmation" if change.get("tier") == "T0" else "awaiting_review"
        return _commit_json_transaction_unlocked(project, {
            project / CONTROL_RELATIVE: control,
            project / MANAGE / "artifact_manifest.json": manifest,
        }, reason="record revision candidate")


def _validate_delivery(project: Path, payload: dict) -> None:
    from .canvas_readback import validate_submission
    try:
        validate_submission(payload, project, formal_delivery=True)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise RevisionControlError(f'交付快照当前参考检查失败：{exc}') from exc


def _assert_delivery_report_project(project_id, report) -> None:
    if project_id is None:
        return
    field = 'observed_target_project_id'
    if isinstance(report, dict) and field not in report:
        raise _DeliveryProjectBindingError('旧交付报告缺少刷新后项目 ID；请重新回读并登记新报告')
    if not isinstance(report, dict) or report.get(field) != project_id:
        raise RevisionControlError('交付报告缺少匹配的刷新后项目 ID；请重新回读，不复用旧 PASS')


def _assert_review_current(project: Path, change: dict[str, Any]) -> None:
    """Use the existing change receipt, never treat an old PASS as a new review."""
    candidate = change.get('candidate_receipt') or {}
    source, _ = _within_project(project, candidate['path'])
    platform_project_id = None
    if source.suffix.lower() == '.json':
        payload = read_json(source)
        if isinstance(payload, dict) and 'target_url' in payload and 'drafts' in payload:
            _validate_delivery(project, payload)
            platform_project_id = payload.get('target_project_id')
    # Equivalent copies waive repeated human review, never current input checks.
    if change.get('tier') == 'T0':
        return
    review = change.get('review') or {}
    fields = ('artifact_id', 'revision', 'sha256')
    if (review.get('verdict') != 'approved'
            or review.get('change_id') != change.get('change_id')
            or any(not candidate.get(k) or review.get(k) != candidate[k] for k in fields)):
        raise RevisionControlError('审核凭据未绑定当前候选 artifact/revision/hash；请重新审核，不复用旧 PASS')
    report = None
    if review.get('report_sha256'):
        report_path, _ = _within_project(project, review['report_ref'])
        raw = report_path.read_bytes() if report_path.is_file() else None
        if raw is None or hashlib.sha256(raw).hexdigest() != review['report_sha256']:
            raise RevisionControlError('审核报告内容漂移；不能复用旧 PASS')
        if platform_project_id is not None:
            report = json.loads(raw.decode('utf-8'))
    _assert_delivery_report_project(platform_project_id, report)


def record_review(project: Path, *, change_id: str, verdict: str, report_ref: str) -> dict[str, Any]:
    if verdict not in {"approved", "blocked"}:
        raise RevisionControlError("审核结论必须为 approved 或 blocked")
    if not report_ref.strip():
        raise RevisionControlError("审核必须提供准确 report_ref")
    project = project.resolve()
    with project_lock(project):
        control = _load_control(project)
        change = _assert_active(control, change_id)
        status = change.get("status")
        if status != "awaiting_review":
            if verdict != 'approved' or status not in {'awaiting_candidate_confirmation', 'commit_ready'}:
                raise RevisionControlError("当前变更案不等待审核")
            try:
                _assert_review_current(project, change)
            except _DeliveryProjectBindingError:
                # A pre-upgrade delivery can bind a fresh report for the same candidate.
                pass
            else:
                raise RevisionControlError("当前变更案不等待审核")
        candidate = change.get('candidate_receipt') or {}
        source, _ = _within_project(project, str(candidate.get('path') or ''))
        if not candidate.get('revision') or sha256_file(source) != candidate.get('sha256'):
            raise RevisionControlError('候选版本缺失或审核前发生漂移，不能登记 PASS；请重新登记与审核')
        receipt = {"kind": "revision-review", "change_id": change_id, "verdict": verdict,
                   "report_ref": report_ref, "at": utc_now(),
                   **{k: candidate[k] for k in ('artifact_id', 'revision', 'sha256')}}
        if verdict == 'approved' and source.suffix.lower() == '.json':
            payload = read_json(source)
            if isinstance(payload, dict) and 'target_url' in payload and 'drafts' in payload:
                _validate_delivery(project, payload)
                report_path, relative = _within_project(project, report_ref)
                raw = report_path.read_bytes()
                report = json.loads(raw.decode('utf-8'))
                native = report.get('native_reference_checks', {})
                expected_nodes = {row['node_id'] for row in payload['drafts']}
                native_ok = isinstance(native, dict) and all(
                    native.get(row['node_id']) in ({'passed', 'not_applicable'}
                        if row.get('ordered_media') == [] else {'passed'})
                    for row in payload['drafts'])
                if (report.get('ok') is not True or not payload.get('revision')
                        or report.get('revision') != payload['revision']
                        or report.get('frozen_sha256') != sha256_json(payload)
                        or not isinstance(report.get('submission_checks'), dict)
                        or report['submission_checks'].get('ok') is not True
                        or not native_ok or set(native) != expected_nodes):
                    raise RevisionControlError('交付快照须绑定本修订/hash的完整参考检查和实际实体回读；旧 PASS 不能复用')
                _assert_delivery_report_project(payload.get('target_project_id'), report)
                receipt.update(report_ref=relative, report_sha256=hashlib.sha256(raw).hexdigest())
        change["review"] = receipt
        if status == "awaiting_review":
            change["status"] = "awaiting_candidate_confirmation" if verdict == "approved" else "blocked"
        state = load_project_state(project)
        state["review_report"] = receipt
        return _commit_json_transaction_unlocked(project, {
            project / CONTROL_RELATIVE: control,
            project / MANAGE / "project_state.json": state,
        }, reason="record revision review")


def confirm_candidate(
    project: Path,
    *,
    change_id: str,
    approval_ref: str,
    scope_description: str = "",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not approval_ref.strip():
        raise RevisionControlError("候选确认必须提供 approval_ref")
    from .revision_store import require_production
    from .script_approval import require_script_approval
    project = project.resolve()
    with project_lock(project):
        require_production(project)
        control = _load_control(project)
        change = _assert_active(control, change_id)
        if change.get("workflow_authorization"):
            raise RevisionControlError("自主变更须使用 confirm_agent_candidate，不生成逐稿人工确认")
        if change.get("status") != "awaiting_candidate_confirmation":
            raise RevisionControlError("当前变更案不等待候选确认")
        _assert_review_current(project, change)
        candidate = change.get("candidate_receipt") or {}
        source, _ = _within_project(project, str(candidate.get("path") or ""))
        if sha256_file(source) != candidate.get("sha256"):
            raise RevisionControlError("候选文件在审核后发生漂移，必须重新登记与审核")
        manifest = load_manifest(project)
        _assert_manifest_head(change, manifest)
        candidate_item = next((item for item in manifest.get("artifacts", [])
                               if item.get("artifact_id") == candidate.get("artifact_id")), None)
        if (candidate_item is None or candidate_item.get("status") != "candidate"
                or candidate_item.get("logical_id") != candidate.get("logical_id")
                or candidate_item.get("revision") != candidate.get("revision")
                or candidate_item.get("checksum") != candidate.get("sha256")
                or project_path(project, candidate_item.get("path_or_url", "")) != source):
            raise RevisionControlError("登记候选与当前审核凭据的 ID/逻辑产物/修订/路径/hash 不一致")
        try:
            require_script_approval(project, candidate_item, approval_ref, None)
        except ValueError as exc:
            raise RevisionControlError(str(exc)) from exc
        if candidate_item.get("type") == "visual-supplement-image":
            try:
                confirmation_scope.image_usage_shots(usage, required=True)
            except ValueError as exc:
                raise RevisionControlError(str(exc)) from exc
        elif usage is not None:
            raise RevisionControlError("usage 仅用于独立分镜图片确认；不扩展其他产物许可")
        receipt = confirmation_scope.new_receipt(
            confirmation_scope.SCOPE_ARTIFACT,
            description=scope_description,
            extra={
                "kind": "revision-candidate",
                "change_id": change_id,
                "artifact_id": candidate.get("artifact_id"),
                "revision": candidate.get("revision"),
                "sha256": candidate.get("sha256"),
                "approval_ref": approval_ref,
                "at": utc_now(),
            },
        )
        if usage is not None:
            receipt["usage"] = json.loads(json.dumps(usage))
        try:
            submission_sha256 = validate_candidate_submission(project, candidate_item, manifest, approval_receipt=receipt)
            if candidate_item.get("logical_id") in {"narrative.package", "storyboard.package", "video.prompt"} and not submission_sha256:
                raise ValueError("旧稿件/未识别结构不能正式确认；仅保留历史读取")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise RevisionControlError(f"正式稿件提交前校验失败：{exc}") from exc
        change["candidate_confirmation"] = receipt
        change["status"] = "commit_ready"
        state = load_project_state(project)
        _append_confirmation(state, receipt)
        return _commit_json_transaction_unlocked(project, {
            project / CONTROL_RELATIVE: control,
            project / MANAGE / "project_state.json": state,
        }, reason="confirm revision candidate")


def _assert_workflow_authorization(project: Path, change: dict[str, Any], entry: dict[str, Any],
                                   state: dict[str, Any]) -> dict[str, Any]:
    from .acceptance_rules import require_workflow_authorization, skill_for_artifact
    binding = change.get("workflow_authorization")
    skill = skill_for_artifact(entry)
    if not isinstance(binding, dict) or binding.get("skill") != skill:
        raise RevisionControlError("自主变更缺少本阶段准确流程授权")
    grant = require_workflow_authorization(project, binding.get("id"), skill, state=state)
    if sha256_json(grant) != binding.get("sha256"):
        raise RevisionControlError("流程授权在变更期间发生变化；重新核定范围后开启变更")
    return binding


def confirm_agent_candidate(project: Path, *, change_id: str, report_path: str) -> dict[str, Any]:
    """Accept the current self-checked revision, without recording human approval."""
    from .revision_store import require_production
    from .acceptance_rules import read_agent_acceptance
    project = project.resolve()
    with project_lock(project):
        require_production(project)
        control = _load_control(project)
        change = _assert_active(control, change_id)
        if change.get("status") not in {"awaiting_review", "awaiting_candidate_confirmation"}:
            raise RevisionControlError("当前变更案不等待自主候选验收")
        manifest = load_manifest(project)
        _assert_manifest_head(change, manifest)
        candidate = change.get("candidate_receipt") or {}
        source, _ = _within_project(project, str(candidate.get("path") or ""))
        item = next((row for row in manifest.get("artifacts", [])
                     if row.get("artifact_id") == candidate.get("artifact_id")), None)
        if (item is None or item.get("status") != "candidate" or item.get("user_approved") is not False
                or item.get("logical_id") != candidate.get("logical_id")
                or item.get("revision") != candidate.get("revision")
                or item.get("checksum") != candidate.get("sha256")
                or project_path(project, item.get("path_or_url", "")) != source
                or sha256_file(source) != candidate.get("sha256")):
            raise RevisionControlError("自主候选与登记的身份、修订、路径或 hash 不一致")
        state = load_project_state(project)
        grant = _assert_workflow_authorization(project, change, item, state)
        acceptance, report = read_agent_acceptance(
            project, item, report_path, state=state, file_digest=sha256_file, read_json_fn=read_json
        )
        if acceptance["authorization_id"] != grant["id"]:
            raise RevisionControlError("自主验收报告不属于本变更流程授权")
        validate_agent_submission(project, {**item, "agent_acceptance": acceptance}, manifest, report)
        change["candidate_acceptance"] = acceptance
        change["review"] = {
            "kind": "revision-agent-self-check", "change_id": change_id, "verdict": "approved",
            "report_ref": acceptance["report_path"], "report_sha256": acceptance["report_sha256"],
            **{key: candidate[key] for key in ("artifact_id", "revision", "sha256")}, "at": utc_now(),
        }
        change["status"] = "commit_ready"
        state["review_report"] = dict(change["review"])
        return _commit_json_transaction_unlocked(project, {
            project / CONTROL_RELATIVE: control,
            project / MANAGE / "project_state.json": state,
        }, reason="accept agent revision candidate")


def record_scoped_confirmation(
    project: Path,
    *,
    change_id: str,
    scope: str,
    approval_ref: str,
    scope_description: str = "",
    scoped_ids: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """登记段落/对白范围的用户确认，但不推进整稿采用。

    逐段审稿的确认必须单独留痕，且永远不能当作整稿凭据：本函数只写确认记录，
    不改变变更案状态，后续整稿仍须走 confirm_candidate。返回已登记的确认记录本身，
    事务凭据见 change_control.json 与 revision_transactions/。
    """
    if scope not in {confirmation_scope.SCOPE_SEGMENT, confirmation_scope.SCOPE_DIALOGUE}:
        raise RevisionControlError("局部确认的 scope 只能是 segment 或 dialogue")
    if not approval_ref.strip():
        raise RevisionControlError("确认记录必须提供 approval_ref")
    receipt = confirmation_scope.new_receipt(
        scope,
        description=scope_description,
        extra={
            "kind": "revision-scoped-confirmation",
            "change_id": change_id,
            "approval_ref": approval_ref,
            "at": utc_now(),
            **(scoped_ids or {}),
        },
    )
    from .revision_store import require_production
    project = project.resolve()
    with project_lock(project):
        require_production(project)
        control = _load_control(project)
        change = _assert_active(control, change_id)
        change.setdefault("scoped_confirmations", []).append(receipt)
        state = load_project_state(project)
        _append_confirmation(state, receipt)
        _commit_json_transaction_unlocked(project, {
            project / CONTROL_RELATIVE: control,
            project / MANAGE / "project_state.json": state,
        }, reason="record scoped confirmation")
        return dict(receipt)


def commit_change(project: Path, *, change_id: str, website_approval=None, chat_approval=None) -> dict[str, Any]:
    from .revision_store import require_production
    from .script_approval import require_script_approval
    project = project.resolve()
    with project_lock(project):
        require_production(project)
        control = _load_control(project)
        change = _assert_active(control, change_id)
        agent_acceptance = change.get("candidate_acceptance")
        if website_approval is None and chat_approval is None:
            if change.get("status") != "commit_ready":
                raise RevisionControlError("当前变更案尚未具备提交条件")
            _assert_review_current(project, change)
            if agent_acceptance is not None and not isinstance(agent_acceptance, dict):
                raise RevisionControlError("自主候选验收依据必须是准确报告指针")
            if agent_acceptance is None and not confirmation_scope.is_whole_artifact(change.get("candidate_confirmation")):
                raise RevisionControlError("只有整稿范围的用户确认才能提交采用")
        elif (change.get("status") not in {"awaiting_review", "awaiting_candidate_confirmation", "commit_ready"}
              or agent_acceptance is not None or change.get("workflow_authorization")):
            raise RevisionControlError("整稿通过须对应已登记候选、等待审核或采用的编导变更案")
        manifest = load_manifest(project)
        _assert_manifest_head(change, manifest)
        candidate = change.get("candidate_receipt") or {}
        source, _ = _within_project(project, str(candidate.get("path") or ""))
        if sha256_file(source) != candidate.get("sha256"):
            raise RevisionControlError("候选文件提交前发生漂移")
        candidate_id = candidate.get("artifact_id")
        candidate_item = next((item for item in manifest.get("artifacts") or [] if item.get("artifact_id") == candidate_id), None)
        if candidate_item is None or candidate_item.get("status") != "candidate" or candidate_item.get("revision_requested"):
            raise RevisionControlError("候选产物登记状态无效")
        state = load_project_state(project)
        approval_ref = getattr(chat_approval or website_approval, "approval_ref", None)
        if agent_acceptance is None:
            try:
                require_script_approval(project, candidate_item, approval_ref, website_approval, chat_approval=chat_approval)
            except ValueError as exc:
                raise RevisionControlError(str(exc)) from exc
        if website_approval is not None or chat_approval is not None:
            if (project_path(project, candidate_item["path_or_url"]) != source
                    or any(candidate[key] != candidate_item[field] for key, field in (
                        ("logical_id", "logical_id"), ("revision", "revision"), ("sha256", "checksum")))):
                raise RevisionControlError("已确认稿件与当前变更案登记的候选不一致")
            now = utc_now()
            if website_approval is not None:
                report_path, relative = _within_project(project, approval_ref)
                change["review"] = {"kind": "revision-review", "change_id": change_id, "verdict": "approved",
                                    "report_ref": relative, "report_sha256": sha256_file(report_path), "at": now,
                                    **{key: candidate[key] for key in ("artifact_id", "revision", "sha256")}}
            receipt = confirmation_scope.new_receipt(
                confirmation_scope.SCOPE_ARTIFACT,
                description="对话中编导稿整版通过" if chat_approval else "审核站编导稿整版通过",
                extra={"kind": "revision-candidate", "change_id": change_id,
                       "artifact_id": candidate_id, "revision": candidate["revision"], "sha256": candidate["sha256"],
                       "approval_ref": approval_ref, "at": now,
                       **(chat_approval.receipt_fields() if chat_approval else {})},
            )
            change["candidate_confirmation"] = receipt
            if website_approval is not None:
                _assert_review_current(project, change)
                state["review_report"] = dict(change["review"])
            _append_confirmation(state, receipt)
        if agent_acceptance is not None:
            from .acceptance_rules import validate_agent_acceptance
            _assert_workflow_authorization(project, change, candidate_item, state)
            if agent_acceptance.get("authorization_id") != change["workflow_authorization"]["id"]:
                raise RevisionControlError("自主候选验收授权与变更授权不一致")
            if candidate_item.get("user_approved") is not False or change.get("candidate_confirmation"):
                raise RevisionControlError("自主验收不得同时制造候选人工确认")
            candidate_item["agent_acceptance"] = agent_acceptance
            acceptance_report = validate_agent_acceptance(
                project, candidate_item, state=state, file_digest=sha256_file, read_json_fn=read_json
            )
            if (candidate_item.get("logical_id") == "narrative.package" and not any(
                    check["id"] == "CREATIVE-DIALOGUE" and check["result"] == "pass"
                    for check in acceptance_report["checks"])):
                raise RevisionControlError("编导代审提交须有同版 CREATIVE-DIALOGUE 通过")
        elif change.get("workflow_authorization"):
            raise RevisionControlError("自主变更缺少本版验收，不用人工确认旁路")
        try:
            if agent_acceptance is not None:
                submission_sha256 = validate_agent_submission(project, candidate_item, manifest, acceptance_report)
            else:
                submission_sha256 = validate_candidate_submission(
                    project, candidate_item, manifest, approval_receipt=change.get("candidate_confirmation"))
            if candidate_item.get("logical_id") in {"narrative.package", "storyboard.package", "video.prompt"} and not submission_sha256:
                raise ValueError("旧稿件/未识别结构不能正式提交；仅保留历史读取")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise RevisionControlError(f"正式稿件采用前校验失败：{exc}") from exc
        logical_id = str(candidate.get("logical_id"))
        unchanged_edges = set()
        if logical_id == "storyboard.package":
            baseline = _current_by_logical(manifest, logical_id, allow_stale=True)
            unchanged_edges = unchanged_director_edges(project, manifest, state, baseline, candidate_item)
        report = mark_impacted_artifacts_stale(
            manifest,
            {logical_id},
            reason=f"前序修订 {change_id}",
            revision=str(candidate_item.get("revision") or ""),
            unchanged_edges=unchanged_edges,
        )
        for item in manifest.get("artifacts") or []:
            if item.get("logical_id") == candidate.get("logical_id") and item.get("artifact_id") != candidate_id and item.get("status") in {"current", "stale"}:
                item["status"] = "superseded"
                item["superseded_at"] = utc_now()
        candidate_item["status"] = "current"
        candidate_item["user_approved"] = agent_acceptance is None
        stale_downstream = sorted(set(report.stale_ids) - {str(candidate.get("logical_id"))})
        state = reconcile_current_artifacts(state, manifest, replacements={
            item["artifact_id"]: candidate_id for item in change["targets"]
            if item["logical_id"] == candidate.get("logical_id")
        })
        # Committing this exact candidate explicitly selects it, even when an
        # upstream revision already removed its stale baseline from task state.
        state["current_artifacts"] = list(dict.fromkeys([*state["current_artifacts"], candidate_id]))
        completed = dict(change)
        completed["status"] = "completed"
        completed["committed_at"] = utc_now()
        completed["stale_downstream"] = stale_downstream
        control["history"].append(completed)
        control["active_change"] = None
        if (chat_approval or website_approval) and sha256_file(source) != (chat_approval or website_approval).sha256:
            raise RevisionControlError("已确认编导稿在提交校验期间发生变化")
        updates = {}
        if candidate_item["type"] == "visual-supplement-image":
            previous_ids = {t["artifact_id"] for t in change["targets"] if t["logical_id"] == logical_id}
            old_paths = {a["path_or_url"] for a in manifest["artifacts"] if a["artifact_id"] in previous_ids}
            sources = {project / s["path"] for s in candidate_item.get("quality_evidence", {}).get("source_files", [])}
            approval = acceptance_report if agent_acceptance is not None else change["candidate_confirmation"]
            usage = approval.get("usage") or {}
            allowed_shots = set(usage.get("source_shot_ids", []))
            for path in (project / "05_分镜").glob("*.json"):
                if path in sources:
                    continue  # Preserve the evidence used to create this image.
                doc = read_json(path)
                if not isinstance(doc, dict):
                    continue
                shots = set(doc.get("source_shot_ids", []))
                if not shots or not shots <= allowed_shots:
                    continue
                for ref in doc.get("existing_references", []):
                    if ref.get("ref_id") in previous_ids and ref.get("path") in old_paths:
                        binding = doc.get("relationship_reference")
                        if isinstance(binding, dict) and binding.get("ref_id") == ref["ref_id"]:
                            binding.update(ref_id=candidate_id, sha256=candidate_item["checksum"])
                        ref.update(ref_id=candidate_id, path=candidate_item["path_or_url"])
                        updates[path] = doc
        return _commit_json_transaction_unlocked(project, {
            **updates,
            project / CONTROL_RELATIVE: control,
            project / MANAGE / "artifact_manifest.json": manifest,
            project / MANAGE / "project_state.json": state,
        }, reason="commit revision candidate")


def cancel_change(project: Path, *, change_id: str, reason: str) -> dict[str, Any]:
    project = project.resolve()
    with project_lock(project):
        control = _load_control(project)
        change = _assert_active(control, change_id)
        if change.get("status") in {"commit_ready", "completed"}:
            raise RevisionControlError("确认提交后不能取消；请建立反向变更案")
        cancelled = dict(change)
        cancelled.update({"status": "cancelled", "cancel_reason": reason, "cancelled_at": utc_now()})
        control["history"].append(cancelled)
        control["active_change"] = None
        return _commit_json_transaction_unlocked(project, {project / CONTROL_RELATIVE: control}, reason="cancel revision change")


def inspect_revision_status(project: Path) -> tuple[dict[str, Any] | None | str, list[dict], list[str]]:
    """Read revision and transaction facts without recovering or writing state."""
    return _store_inspect_revision_status(project, read_json_fn=read_json)
