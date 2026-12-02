"""Byte-bound agent self-checks under an explicit review-to-canvas authorization.

These records are distinct from human confirmation. Validation checks declared
evidence, not the truth of a message, actual inspection, or creative quality.
"""
from __future__ import annotations

import sys
import hashlib
import re
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from .errors import StageContextError
from .io import project_lock, read_json, sha256_file, sha256_json, utc_now


from .acceptance_rules import (
    ASSET_ADOPTION_SKILL,
    AUTHORIZATION_SKILLS,
    CORE_CHECKS,
    ROOT,
    SKILLS,
    WORKFLOW,
    _binding,
    _file,
    _register_authorization,
    _require_authorization,
    _text,
    _unchanged_image_director,
    _valid_skills,
    _validate_report,
    acceptance_binding as _rules_acceptance_binding,
    build_agent_acceptance as _rules_build_agent_acceptance,
    read_agent_acceptance as _rules_read_agent_acceptance,
    register_asset_workflow_authorization,
    register_workflow_authorization,
    require_asset_workflow_authorization,
    require_workflow_authorization,
    skill_for_artifact,
    validate_agent_acceptance as _rules_validate_agent_acceptance,
)


def acceptance_binding(project, entry, *, file_digest=None, read_json_fn=None):
    """Return exact local bytes/direct upstreams for an actual self-check report."""
    return _rules_acceptance_binding(
        project,
        entry,
        file_digest=sha256_file if file_digest is None else file_digest,
        read_json_fn=read_json if read_json_fn is None else read_json_fn,
    )


def build_agent_acceptance(project, entry, report_path, *, state=None, file_digest=None, read_json_fn=None):
    """Validate the actual self-check and return only its immutable pointer."""
    return _rules_build_agent_acceptance(
        project,
        entry,
        report_path,
        state=state,
        file_digest=sha256_file if file_digest is None else file_digest,
        read_json_fn=read_json if read_json_fn is None else read_json_fn,
        repo_root=ROOT,
    )


def read_agent_acceptance(project, entry, report_path, *, state=None, file_digest=None, read_json_fn=None):
    """Return the acceptance pointer and the report validated from those exact bytes."""
    return _rules_read_agent_acceptance(
        project,
        entry,
        report_path,
        state=state,
        file_digest=sha256_file if file_digest is None else file_digest,
        read_json_fn=read_json if read_json_fn is None else read_json_fn,
        repo_root=ROOT,
    )


def validate_agent_acceptance(project, entry, *, state=None, file_digest=None, read_json_fn=None):
    """Recheck immutable evidence for consumption; never produces confirmation."""
    return _rules_validate_agent_acceptance(
        project,
        entry,
        state=state,
        file_digest=sha256_file if file_digest is None else file_digest,
        read_json_fn=read_json if read_json_fn is None else read_json_fn,
        repo_root=ROOT,
    )


def prepare_self_check_template(project, artifact_id, output, *, auto_accept):
    """Choose a writable report path or resume the exact adopted report under the caller's lock."""
    from .artifacts import load_manifest, project_path, require_writable_package_path

    manifest = load_manifest(project)
    entries = manifest['artifacts']
    entry = next((row for row in entries if row['artifact_id'] == artifact_id), None)
    if entry is None:
        raise StageContextError(f'先用 register 登记候选：{artifact_id}')
    target = project_path(project, output)
    if target == project or not target.is_relative_to(project):
        raise StageContextError('自查报告须使用项目内文件路径')
    resume = auto_accept and entry.get('status') == 'current'
    for row in entries:
        pointer = row.get('agent_acceptance')
        bound = pointer.get('report_path') if isinstance(pointer, dict) else None
        if (bound and project_path(project, bound) == target
                and not (resume and row is entry)):
            raise StageContextError(f"自查报告已绑定产物 {row['artifact_id']}，请保留原报告并使用新的报告路径")
    if resume:
        pointer = entry.get('agent_acceptance')
        bound = pointer.get('report_path') if isinstance(pointer, dict) else None
        if not bound:
            raise StageContextError('当前产物缺原自主验收报告；如需重新验收，请开案并使用新修订及新报告路径')
        target = project_path(project, bound)
        result = accept_artifact(SimpleNamespace(project=project, artifact_id=artifact_id, self_check_json=target))
        return entry, target, result
    if auto_accept and (entry.get('status') != 'candidate' or entry.get('user_approved')
                        or 'agent_acceptance' in entry):
        raise StageContextError('请使用可采用的候选；已确认产物返修须开案并使用新修订及新报告路径')
    require_writable_package_path(project, target, manifest=manifest)
    return entry, target, None


def add_patch_arguments(parser):
    parser.add_argument("--revision", required=True)
    parser.add_argument("--patch-json", required=True, help="局部返修 JSON 文件，- 读标准输入")
    parser.add_argument("--from-package")
    parser.add_argument("--artifact-id")
    parser.add_argument("--change-id")
    parser.add_argument("--reason")
    parser.add_argument("--observation")
    parser.add_argument("--auto-accept", action="store_true")


def patch_revision(project, args, logical_id, prefix, build, review):
    """Validate a complete package and atomically publish the authorized revision ledgers."""
    from . import revision_control as rc
    from .artifacts import artifact_is_adopted, load_manifest, project_path, validate_candidate_submission
    from .io import TRANSACTION_ROOT, preview_revision_ledgers
    from .project_state import load_project_state

    rc.ensure_clean_repo_for_external_rework(project)
    if args.auto_accept and not all(str(x or "").strip() for x in (args.reason, args.observation)):
        raise ValueError("--auto-accept 须提供 --reason 和 --observation")
    path = Path(args.patch_json)
    if not path.is_absolute() and not path.is_file():
        path = project / path
    patch = json.load(sys.stdin) if args.patch_json == "-" else read_json(path)
    if not isinstance(patch, dict) or not patch:
        raise ValueError("--patch-json 须为非空对象")
    with project_lock(project):
        manifest = load_manifest(project)
        state = load_project_state(project)
        baseline = rc._current_by_logical(manifest, logical_id, allow_stale=True)
        base_path = project_path(project, baseline["path_or_url"])
        valid = (artifact_is_adopted(baseline, state, project) if baseline["status"] == "current"
                 else baseline.get("agent_acceptance") or baseline.get("user_approved"))
        if not valid or sha256_file(base_path) != baseline.get("checksum"):
            raise ValueError("返修基底缺少有效采用记录或原件字节已变化")
        src = project_path(project, args.from_package) if args.from_package else base_path
        out = project_path(project, args.out)
        if not src.is_relative_to(project) or not out.is_relative_to(project) or out.suffix != ".json":
            raise ValueError("返修包须使用项目内的 JSON 路径")
        artifact_id = args.artifact_id or f"{prefix}-{args.revision}"
        report = out.with_name(out.stem + ".self-check.json")
        owned = [out, report] if args.auto_accept else [out]
        if (out.is_relative_to(project / TRANSACTION_ROOT) or
                out.is_relative_to(project / "00_项目管理/.patch-revision-preview")):
            raise ValueError("返修输出路径与事务目录冲突")
        if any(p.exists() for p in owned) or any(
                entry.get("path_or_url") and project_path(project, entry["path_or_url"]) in owned
                for entry in manifest["artifacts"]):
            raise ValueError("返修输出路径已存在或已登记，请保留原文件并指定新路径")
        if args.revision == baseline["revision"] or any(
                row["artifact_id"] == artifact_id for row in manifest["artifacts"]):
            raise ValueError("返修须指定新的修订和产物 ID")
        base = read_json(src)
        relative = out.relative_to(project).as_posix()
        entry = dict(artifact_id=artifact_id, logical_id=logical_id, type=logical_id,
                     path_or_url=relative, revision=args.revision, status="candidate", user_approved=False)
        with preview_revision_ledgers(project, owned) as (ledgers, write_output):
            if args.auto_accept:
                active = rc.show_change(project)["active_change"]
                skill = skill_for_artifact(entry)
                if active:
                    if (args.change_id and args.change_id != active["change_id"] or
                            [t["artifact_id"] for t in active["targets"]] != [baseline["artifact_id"]]):
                        raise ValueError("待决变更与本次返修不匹配")
                    pending = active.get("candidate_receipt") or {}
                    if pending and pending.get("artifact_id") != artifact_id:
                        raise ValueError("待决变更已有其他候选，请先核对其处置")
                    change_id = active["change_id"]
                    auth = rc._assert_workflow_authorization(project, active, entry, state)["id"]
                else:
                    grants = [g["id"] for g in state.get("workflow_authorizations", [])
                              if g.get("status") == "active" and skill in g.get("skills", [])
                              and g.get("project_path") == str(project)]
                    preferred = (baseline.get("agent_acceptance") or {}).get("authorization_id")
                    if preferred not in grants and len(grants) != 1:
                        raise ValueError("缺少唯一适用的流程授权，请按原授权开启变更")
                    auth = preferred if preferred in grants else grants[0]
                    change_id = args.change_id or f"CHG-{prefix}-{args.revision}"
                    rc.open_change(project, change_id=change_id, tier="T1", logical_ids=[logical_id],
                                   reason=args.reason, authorization_id=auth)
            try:
                payload, deps, observations = build(project, base, patch, args, baseline)
            except (KeyError, TypeError) as exc:
                raise ValueError(f"局部返修字段缺失或类型无效：{exc}") from exc
            write_output(out, payload)
            entry.update(depends_on=deps, checksum=sha256_file(out))
            if not args.auto_accept:
                validate_candidate_submission(project, entry, manifest)
            result = {"package": relative, "artifact_id": artifact_id, "sha256": entry["checksum"],
                      "accepted": False}
            if args.auto_accept:
                rc.record_candidate(project, change_id=change_id, artifact_id=artifact_id,
                                    logical_id=logical_id, artifact_type=logical_id, candidate_path=relative,
                                    revision=args.revision, depends_on=deps, expected_checksum=entry["checksum"])
                reviewed = review(project, artifact_id, auth, report, args.observation, observations, write_output)
                result.update(accepted=reviewed["accepted"], self_check=reviewed["self_check"], change_id=change_id)
            updates = {path: (read_json(staged) if path.suffix == ".json" else staged.read_bytes())
                       for path, staged in ledgers.items()}
            updates.update({path: path.read_bytes() for path in owned})
        rc._commit_json_transaction_unlocked(project, updates, reason=f"patch revision {artifact_id}")
        if args.auto_accept:
            saved = next(row for row in load_manifest(project)["artifacts"] if row["artifact_id"] == artifact_id)
            selected = load_project_state(project)
            if artifact_id not in selected["current_artifacts"] or not artifact_is_adopted(saved, selected, project):
                raise ValueError("返修提交后的正式采用回读未通过")
        return result


def accept_artifact(args):
    """Adopt/select one exact artifact and optionally preflight its saved segment."""
    from . import artifacts as artifact_api, revision_control as revision_api
    from .artifacts import artifact_is_adopted, adopt_initial_agent_artifact, load_manifest, project_path
    from .candidate_test import require_production
    from .project_state import load_project_state
    from .io import read_stage_json
    project = Path(args.project).expanduser().resolve()
    revision_api.ensure_clean_repo_for_external_rework(project)
    report_path = project_path(project, args.self_check_json)
    change_id = getattr(args, 'change_id', None)
    frozen_path = getattr(args, 'preflight_json', None)
    with project_lock(project):
        require_production(project)
        manifest = load_manifest(project)
        matches = [item for item in manifest['artifacts'] if item['artifact_id'] == args.artifact_id]
        if len(matches) != 1:
            raise StageContextError('采用须指定唯一已登记产物 ID')
        entry = matches[0]
        frozen = None
        expected_checksum = None
        if frozen_path:
            frozen = read_stage_json(project_path(project, frozen_path), default=None)
            drafts = frozen.get('drafts') if isinstance(frozen, dict) else None
            sources = frozen.get('source_artifacts') if isinstance(frozen, dict) else None
            if not isinstance(drafts, list) or len(drafts) != 1 or not isinstance(sources, list):
                raise StageContextError('单段预检须有一个草稿及本次采用产物的准确来源')
            bound_sources = [ref for ref in sources if isinstance(ref, dict)
                             and ref.get('artifact_id') == entry['artifact_id']
                             and ref.get('revision') == entry.get('revision')]
            expected_checksum = entry.get('checksum')
            if (not expected_checksum and entry.get('status') == 'candidate'
                    and not change_id and len(bound_sources) == 1):
                # First adoption checks this against the actual bytes before pinning the hash.
                expected_checksum = bound_sources[0].get('sha256')
            if (not isinstance(expected_checksum, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_checksum)
                    or not any(ref.get('sha256') == expected_checksum for ref in bound_sources)):
                raise StageContextError('单段预检须有本次采用产物的准确 ID、revision、sha256 来源')
        if entry.get('status') == 'current':
            # Resuming is an explicit selection of this ID, never a blanket sync
            # of all manifest-current entries or a new approval.
            pointer = entry.get('agent_acceptance') or {}
            if entry.get('user_approved') is not False or project_path(project, pointer.get('report_path', '')) != report_path:
                raise StageContextError('已采用产物的自查报告与本次输入不同')
            if change_id:
                history = revision_api.show_change(project)['history']
                if not any(change.get('change_id') == change_id and change.get('status') == 'completed'
                           and (change.get('candidate_receipt') or {}).get('artifact_id') == entry['artifact_id']
                           for change in history):
                    raise StageContextError('续作变更案与该已采用产物不匹配')
            state = load_project_state(project)
            checked = validate_agent_acceptance(project, entry, state=state)
            artifact_api.validate_agent_submission(project, entry, manifest, checked)
            transaction = None
            if entry['artifact_id'] not in state['current_artifacts']:
                state['current_artifacts'].append(entry['artifact_id'])
                transaction = revision_api._commit_json_transaction_unlocked(project, {
                    project / '00_项目管理/project_state.json': state,
                }, reason='select exact previously agent-adopted artifact')
            adoption = {'resumed': True, 'transaction': transaction}
        elif change_id:
            change = revision_api.show_change(project)['active_change']
            if not change or change['change_id'] != change_id or (change.get('candidate_receipt') or {}).get('artifact_id') != entry['artifact_id']:
                raise StageContextError('修订采用须匹配原活动变更案及准确候选 ID')
            if change['status'] != 'commit_ready':
                revision_api.confirm_agent_candidate(project, change_id=change_id, report_path=str(report_path))
            else:
                acceptance = change.get('candidate_acceptance')
                stored_report = acceptance.get('report_path') if isinstance(acceptance, dict) else None
                if not isinstance(stored_report, str) or not stored_report.strip():
                    raise StageContextError('待提交修订缺少自主验收报告；人工确认请沿原入口提交')
                if project_path(project, stored_report) != report_path:
                    raise StageContextError('待提交修订的自查报告与本次输入不同')
            adoption = {'transaction': revision_api.commit_change(project, change_id=change_id)}
        else:
            adoption = adopt_initial_agent_artifact(
                project, args.artifact_id, report_path, expected_checksum=expected_checksum,
            )
        if 'artifact' not in adoption:
            selected = load_project_state(project)
            adopted = next(item for item in load_manifest(project)['artifacts'] if item['artifact_id'] == args.artifact_id)
            if adopted['artifact_id'] not in selected['current_artifacts'] or not artifact_is_adopted(adopted, selected, project):
                raise StageContextError('采用后 manifest/state 准确回读未通过，不得进入下游')
            adoption['artifact'] = adopted
        if frozen is not None:
            from .canvas_readback import validate_submission
            try:
                preflight = validate_submission(frozen, project, formal_delivery=True, preflight=True)
            except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
                return {'ok': False, 'adoption_completed': True, 'artifact_id': args.artifact_id,
                        'transaction': adoption.get('transaction'), 'preflight': {'ok': False, 'error': str(exc)},
                        'notice': '采用及状态登记已完成；修正原单段计划后续用同一命令，不重新采用或生成'}
            adoption['preflight'] = {key: preflight[key] for key in (
                'ok', 'mode', 'revision', 'frozen_sha256', 'source_segment_ids',
                'target_url', 'target_project_id', 'upload_mapping_pending_nodes', 'face_source_card_slots',
                'native_refresh_binding', 'generation_authorization', 'production_ready',
            ) if key in preflight}
    return {"ok": True, **adoption,
            "notice": "已按流程授权及准确自查采用；未新增逐稿人审，未上传、生成、发布或自动流转"}
