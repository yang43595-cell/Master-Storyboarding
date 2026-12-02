#!/usr/bin/env python3
"""Lean CLI for project status, kickoff, workflow authorization, artifact adoption, revision control, and handoff."""
from __future__ import annotations

import argparse
from datetime import date
import json
import shlex
import sys
from pathlib import Path

from urllib.parse import parse_qs, urlsplit

if __package__:
    from .core import project_variant, stage_context as context
    from .core.acceptance_rules import _valid_skills
    from .core.io import TRANSACTION_ROOT, project_lock, recover_transactions, write_json
    from .core.project_kickoff import (
        CANVAS_COMPLETION_STATUSES,
        check_supplement_generation_readiness,
        default_product_category,
        format_canvas_title,
        parse_canvas_title, validate_canvas_target,
    )
    from .core.project_state import validate_project_state
    from .core.production_handoff import _asset_readiness
    from .core.stage_handoff import _confirmed_handoff_inputs, handoff, status
else:
    from core import project_variant, stage_context as context
    from core.acceptance_rules import _valid_skills
    from core.io import TRANSACTION_ROOT, project_lock, recover_transactions, write_json
    from core.project_kickoff import (
        CANVAS_COMPLETION_STATUSES,
        check_supplement_generation_readiness,
        default_product_category,
        format_canvas_title,
        parse_canvas_title, validate_canvas_target,
    )
    from core.project_state import validate_project_state
    from core.production_handoff import _asset_readiness
    from core.stage_handoff import _confirmed_handoff_inputs, handoff, status


def __getattr__(name):
    return getattr(context, name)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)

    state_cmd = commands.add_parser("status", help="只读查看项目状态与续跑阻塞")
    state_cmd.add_argument("--project", required=True)

    doc_cmd = commands.add_parser("doctor", help="一键全链路体检：账实差异、Schema兼容、资产就绪、画布配置与可执行修复命令")
    doc_cmd.add_argument("--project", required=True)

    recover = commands.add_parser("recover-tx", help="在项目锁内恢复已决定的修订事务并关闭未决定的事务")
    recover.add_argument("--project", required=True, type=Path)

    fork = commands.add_parser("fork-variant", help="预览或派生定稿变体")
    fork.add_argument("--source", type=Path, required=True)
    fork.add_argument("--mapping", type=Path, required=True)
    fork.add_argument("--label")
    fork.add_argument("--dest", type=Path)
    fork.add_argument("--canvas-file", default="画布2.json")
    fork.add_argument("--preview", action="store_true")

    canvas_cmd = commands.add_parser("set-canvas", help="登记或更新项目红帧画布地址、三段画布标题与模型规格")
    canvas_cmd.add_argument("--project", required=True)
    canvas_cmd.add_argument("--target-url", help="画布完整 URL；已登记画布仅更新标题或完成状态时可省略")
    canvas_cmd.add_argument("--target-project-id")
    canvas_cmd.add_argument("--canvas-title", help="三段画布标题：完成状况（进行中/定稿）/内容概括/品类，如 进行中/都在看我/碳酸")
    canvas_cmd.add_argument("--completion-status", choices=CANVAS_COMPLETION_STATUSES, help="画布完成状况：进行中 或 定稿")
    canvas_cmd.add_argument("--content-summary", help="拆解视频后根据视频内容开头提炼的内容概括，如 都在看我")
    canvas_cmd.add_argument("--category", help="产品品类简称，如 碳酸（造物者温泉酸面膜默认自动填 碳酸）")
    canvas_cmd.add_argument("--canvas-file")
    canvas_cmd.add_argument("--platform")
    canvas_cmd.add_argument("--model")
    canvas_cmd.add_argument("--aspect-ratio")
    canvas_cmd.add_argument("--resolution")

    authorization = commands.add_parser("authorize-workflow", help="登记已有准确业务流程授权；不确认产物或生成")
    authorization.add_argument("--project", required=True)
    authorization.add_argument("--authorization-id", required=True)
    authorization.add_argument("--authorization-ref", required=True)
    authorization.add_argument("--skill", action="append", required=True)

    change = commands.add_parser("open-change", help="为已采用的一项产物登记内容返修")
    change.add_argument("--project", required=True)
    change.add_argument("--change-id", required=True)
    change.add_argument("--target-logical-id", required=True)
    change.add_argument("--reason", required=True)
    change.add_argument("--authorization-id")

    acceptance = commands.add_parser("accept-artifact", help="凭流程授权及准确自查采用已登记候选")
    acceptance.add_argument("--project", required=True)
    acceptance.add_argument("--artifact-id", required=True)
    acceptance.add_argument("--self-check-json", required=True)
    acceptance.add_argument("--change-id")
    acceptance.add_argument("--preflight-json")

    adopt = commands.add_parser("adopt-package", help="登记并确认初次平台无关正式稿件")
    adopt.add_argument("--project", required=True)
    adopt.add_argument("--artifact-id", required=True)
    adopt.add_argument("--logical-id", choices=("narrative.package", "storyboard.package", "video.prompt"), required=True)
    adopt.add_argument("--path", required=True)
    adopt.add_argument("--revision", required=True)
    adopt.add_argument("--approval-ref", required=True)
    adopt.add_argument("--scope-description", default="")
    adopt.add_argument("--depends-on", action="append", default=[])

    chat = commands.add_parser("confirm-script-in-chat", help="以用户对准确版本的整稿对话确认正式采用编导稿")
    chat.add_argument("--project", required=True)
    chat.add_argument("--artifact-id", required=True)
    chat.add_argument("--path", required=True)
    chat.add_argument("--revision", required=True)
    chat.add_argument("--sha256", required=True)
    chat.add_argument("--confirmation-json", required=True)
    chat.add_argument("--change-id")

    revise = commands.add_parser("request-script-revision", help="登记用户对准确待审编导稿的打回意见")
    revise.add_argument("--project", required=True, type=Path)
    revise.add_argument("--artifact-id", required=True)
    revise.add_argument("--quote", required=True)
    revise.add_argument("--review-ref", required=True)

    testing = commands.add_parser("candidate-test", help="显式配置独立候选试跑；绝不登记用户产物确认")
    testing.add_argument("--project", required=True)
    testing.add_argument("--run-id", required=True)
    testing.add_argument("--authorization-ref", required=True)
    testing.add_argument("--input-artifact", action="append", default=[])
    testing.add_argument("--usage-contract-json")
    testing.add_argument("--skill")

    kickoff = commands.add_parser("kickoff", help="核对或登记现有项目需求中的开工决定")
    kickoff.add_argument("--project", required=True, type=Path)
    kickoff.add_argument("--answers-json", type=Path)
    kickoff.add_argument("--authorization-id")
    kickoff.add_argument("--authorize-skill", action="append", default=[])
    kickoff.add_argument("--authorization-ref")

    handoff_cmd = commands.add_parser("handoff", help="生成或读取阶段交接卡")
    handoff_cmd.add_argument("--candidate-test", action="store_true")
    handoff_cmd.add_argument("--project", required=True)
    handoff_cmd.add_argument("--to-skill")
    handoff_cmd.add_argument("--from-skill")
    handoff_cmd.add_argument("--authorization-id")
    handoff_cmd.add_argument("--objective")
    handoff_cmd.add_argument("--stop-at")
    handoff_cmd.add_argument("--request-json")
    handoff_cmd.add_argument("--batch-receipt")
    handoff_cmd.add_argument("--receive-batch", action="store_true")
    handoff_cmd.add_argument("--context-id")

    prompt_input = commands.add_parser("recreation-prompt-input", help="只读提取深度复刻写词的本段源文、对白、接缝和参考")
    prompt_input.add_argument("--project", type=Path, required=True)
    prompt_input.add_argument("--segment-id", action="append", required=True)

    check = commands.add_parser("validate")
    check.add_argument("--kind", choices=sorted(context.LIMITS), required=True)
    check.add_argument("--path", required=True)
    return root


def _extract_project_id(url: str) -> str | None:
    parts = urlsplit(url)
    for query_str in (parts.query, parts.fragment.split("?", 1)[1] if "?" in parts.fragment else ""):
        qs = parse_qs(query_str)
        if qs.get("projectId") and qs["projectId"][0].strip():
            return qs["projectId"][0].strip()
    return None


def _resolve_requested_canvas_title(args: argparse.Namespace, old_canvas: dict, product: dict | None) -> str | None:
    explicit = args.canvas_title.strip() if args.canvas_title is not None else None
    has_parts = any(v is not None for v in (args.completion_status, args.content_summary, args.category))
    if explicit is not None:
        try:
            parsed = parse_canvas_title(explicit)
        except ValueError as exc:
            raise context.StageContextError(str(exc)) from exc
        if (args.completion_status and args.completion_status != parsed["completion_status"]) or (
            args.content_summary and args.content_summary.strip() != parsed["content_summary"]
        ) or (args.category and args.category.strip() != parsed["category"]):
            raise context.StageContextError("--canvas-title 与分项参数（--completion-status/--content-summary/--category）不一致")
        return parsed["canvas_title"]
    if not has_parts:
        return old_canvas.get("canvas_title")
    prior = {}
    if old_canvas.get("canvas_title"):
        try:
            prior = parse_canvas_title(old_canvas["canvas_title"])
        except ValueError:
            prior = {}
    status_val = args.completion_status or prior.get("completion_status") or old_canvas.get("completion_status") or "进行中"
    summary_val = (
        args.content_summary.strip()
        if args.content_summary is not None
        else (prior.get("content_summary") or old_canvas.get("content_summary"))
    )
    cat_val = (
        args.category.strip()
        if args.category is not None
        else (prior.get("category") or old_canvas.get("category") or default_product_category(product))
    )
    if not summary_val:
        raise context.StageContextError("设置画布标题须提供 --canvas-title 或 --content-summary（根据视频开头内容提炼）")
    if not cat_val:
        raise context.StageContextError("设置画布标题须提供品类（--category，或先在 kickoff 选定支持默认品类的商品）")
    try:
        return format_canvas_title(completion_status=status_val, content_summary=summary_val, category=cat_val)
    except ValueError as exc:
        raise context.StageContextError(str(exc)) from exc


def cmd_fork_variant(args):
    try:
        source = args.source.expanduser().resolve(strict=True)
        mapping = json.loads(args.mapping.read_text(encoding="utf-8-sig"))
        if not isinstance(mapping, dict):
            raise ValueError("mapping 须为 JSON 对象")
        label = args.label or mapping.get("label")
        if not isinstance(label, str) or not label.strip() or Path(label).name != label or chr(92) in label:
            raise ValueError("label 须为单个名称")
        dest = args.dest or source.with_name(f"{source.name}_变体_{label}_{date.today():%Y%m%d}")
        if args.preview:
            return {"preview": True, "label": label, "dest": str(dest),
                    **project_variant.preview_variant(source, mapping, canvas_file=args.canvas_file)}
        return project_variant.fork_variant(source, mapping, dest, label=label, canvas_file=args.canvas_file)
    except (ValueError, OSError) as exc:
        raise context.StageContextError(str(exc)) from exc


def cmd_set_canvas(args: argparse.Namespace) -> dict:
    project = Path(args.project).expanduser().resolve(strict=True)
    context.require_production(project)
    req_path = project / "00_项目管理/project_request.json"
    with project_lock(project):
        try:
            req = context.load_project_request(project)
            kickoff = req.get("kickoff")
            if not isinstance(kickoff, dict):
                raise ValueError("缺有效开工决定")
            context.validate_kickoff({key: value for key, value in kickoff.items() if key != "canvas"})
        except ValueError as exc:
            raise context.StageContextError(f"{exc}；请先运行 kickoff --project {shlex.quote(str(project))} --answers-json <开工决定JSON>") from exc
        kickoff = dict(kickoff)
        old_canvas = dict(kickoff.get("canvas") or {})
        url = args.target_url.strip() if args.target_url is not None else (old_canvas.get("target_url") or "")
        if not url and old_canvas.get("create_new") is not True:
            raise context.StageContextError("请提供 --target-url，或先在已有画布配置上更新画布标题")
        pid = args.target_project_id or (_extract_project_id(url) if url else None)
        if not pid and (old_canvas.get("target_url") == url or old_canvas.get("variant_of_canvas")):
            pid = old_canvas.get("target_project_id")
        if url and not pid:
            raise context.StageContextError("请提供画布实际工作区的 --target-project-id；canvasId 不能定位工作区")
        canvas_title = _resolve_requested_canvas_title(args, old_canvas, kickoff.get("product"))
        next_canvas = {
            **{k: v for k, v in old_canvas.items() if k not in ("completion_status", "content_summary", "category")},
            "platform": args.platform if args.platform is not None else old_canvas.get("platform", "redframe"),
            "model": args.model if args.model is not None else old_canvas.get("model", "Seedance 2.5"),
            "aspect_ratio": args.aspect_ratio if args.aspect_ratio is not None else old_canvas.get("aspect_ratio", "9:16"),
            "resolution": args.resolution if args.resolution is not None else old_canvas.get("resolution", "480p"),
        }
        if url:
            next_canvas["target_url"] = url
        if pid:
            next_canvas["target_project_id"] = pid
        if canvas_title is not None:
            next_canvas["canvas_title"] = canvas_title
        if args.canvas_file is not None:
            next_canvas["canvas_file"] = args.canvas_file
        if old_canvas.get("variant_of_canvas") and (
            old_canvas.get("variant_canvas_confirmed") is not True
            or any(next_canvas.get(k) != old_canvas.get(k) for k in ("target_url", "canvas_file"))
        ):
            if not args.canvas_file or not args.target_url:
                raise context.StageContextError("登记变体须同时提供 --target-url 和 --canvas-file")
            next_canvas["variant_canvas_confirmed"] = True
        try:
            validate_canvas_target(next_canvas)
        except ValueError as exc:
            raise context.StageContextError(str(exc)) from exc
        kickoff["canvas"] = next_canvas
        try:
            kickoff = context.validate_kickoff(kickoff)
        except ValueError as exc:
            raise context.StageContextError(str(exc)) from exc
        req["kickoff"] = kickoff
        write_json(req_path, req)
    return {"ok": True, "path": str(req_path), "canvas": kickoff["canvas"]}


def cmd_kickoff(args: argparse.Namespace) -> dict:
    try:
        answers = context._json_input(args.answers_json) if args.answers_json else None
        if args.authorization_id is None and not args.authorize_skill and args.authorization_ref is None:
            return context.kickoff_project(args.project, answers)
        if not (args.authorization_id and args.authorization_id.strip() and args.authorize_skill):
            raise ValueError("同一步登记流程授权须同时提供 --authorization-id 和 --authorize-skill")
        if not _valid_skills(args.authorize_skill):
            raise ValueError("流程授权需要准确 ID、用户依据与允许的下游阶段")
        project = args.project.expanduser().resolve(strict=True)
        if not project.is_dir():
            raise ValueError(f"项目目录不存在：{project}")
        with project_lock(project):
            context.require_production(project)
            pending = answers if answers is not None else context.load_kickoff(project)
            auth_ref = args.authorization_ref
            if auth_ref is None and isinstance(pending, dict):
                auth_ref = pending.get("decision_ref")
            if not isinstance(auth_ref, str) or not auth_ref.strip():
                raise ValueError("登记流程授权须提供 --authorization-ref 或已登记的 kickoff.decision_ref")
            state = context._state(project)
            validate_project_state(state)
            if any(item.get("id") == args.authorization_id for item in state["workflow_authorizations"]):
                raise ValueError("流程授权 ID 已存在；不得覆盖旧授权")
            result = context.kickoff_project(project, answers)
            result["authorization"] = context.register_workflow_authorization(
                project,
                authorization_id=args.authorization_id,
                authorization_ref=auth_ref,
                skills=args.authorize_skill,
            )
            return result
    except (OSError, ValueError) as exc:
        raise context.StageContextError(str(exc)) from exc


def cmd_recover_tx(args: argparse.Namespace) -> dict:
    try:
        project = args.project.expanduser().resolve(strict=True)
        if not project.is_dir():
            raise ValueError(f"项目目录不存在：{project}")
        outcomes = recover_transactions(project)
    except (OSError, ValueError) as exc:
        raise context.StageContextError(str(exc)) from exc
    return {"ok": True, "project": str(project), "transactions": outcomes}


def cmd_doctor(args: argparse.Namespace) -> dict:
    st = status(args)
    project = Path(args.project).expanduser().resolve()
    kickoff = None
    kickoff_err = None
    try:
        kickoff = context.load_kickoff(project)
    except Exception as exc:
        kickoff_err = str(exc)
    workflow = context.production_workflow(kickoff) if isinstance(kickoff, dict) else "unknown"
    canvas = (kickoff or {}).get("canvas") if isinstance(kickoff, dict) else None
    canvas_ok = bool(isinstance(canvas, dict) and (canvas.get("target_url") or canvas.get("create_new") is True))
    canvas_title = canvas.get("canvas_title") if isinstance(canvas, dict) else None
    canvas_title_ok = False
    if isinstance(canvas_title, str) and canvas_title.strip():
        try:
            parse_canvas_title(canvas_title)
            canvas_title_ok = True
        except ValueError:
            canvas_title_ok = False

    fixes: list[str] = []
    if not kickoff:
        if kickoff_err:
            fixes.append(f"修复开工配置错误（{kickoff_err}）：检查 00_项目管理/project_request.json")
        fixes.append(
            f".venv/bin/python scripts/stage_context_cli.py kickoff --project {shlex.quote(str(project))} "
            "--answers-json '<开工决定JSON>'"
        )
    elif not canvas_ok:
        fixes.append(
            f".venv/bin/python scripts/stage_context_cli.py set-canvas --project '{project}' "
            "--target-url '<红帧画布URL>' --target-project-id '<工作区项目ID>' --canvas-title '进行中/<视频开头内容概括>/<品类>'"
        )
    elif isinstance(canvas, dict) and canvas.get("platform") == "redframe" and not canvas_title_ok:
        cat_hint = default_product_category((kickoff or {}).get("product")) or "<品类>"
        fixes.append(
            f".venv/bin/python scripts/stage_context_cli.py set-canvas --project '{project}' "
            f"--canvas-title '进行中/<视频开头内容概括>/{cat_hint}'"
        )
    if (any(row["state"] not in ("committed", "aborted") for row in st.get("transactions") or [])
            or any(str(project / TRANSACTION_ROOT) in blocker for blocker in st.get("blockers") or [])):
        fixes.append(f".venv/bin/python scripts/stage_context_cli.py recover-tx --project {shlex.quote(str(project))}")

    cur_by_lid = {a["logical_id"]: a for a in (st.get("artifacts") or []) if a.get("status") == "current" and a.get("exists")}
    asset_diag: dict = {"ready_count": 0, "waiting_assets": {}, "working_set_overrides": []}
    master_root = project / "04_资产/母版"
    if master_root.is_dir():
        for mp in sorted(master_root.glob("*/visual-asset-manifest.json")):
            try:
                mdoc = json.loads(mp.read_text(encoding="utf-8"))
                if mdoc.get("manifest_role") == "working_set" or mdoc.get("status") == "working_set":
                    asset_diag["working_set_overrides"].append(mp.parent.name)
            except Exception:
                pass
    if "narrative.package" in cur_by_lid:
        try:
            nar = json.loads(Path(cur_by_lid["narrative.package"]["path"]).read_text(encoding="utf-8"))
            _, ready_map, waiting_map = _asset_readiness(project, nar)
            asset_diag["ready_count"] = len(ready_map)
            asset_diag["waiting_assets"] = waiting_map
            if waiting_map:
                fixes.append(f"PYTHONPATH=scripts .venv/bin/python scripts/asset_stage_cli.py outline --project '{project}'")
        except Exception as exc:
            asset_diag["error"] = str(exc)

    storyboard_diag: dict | None = None
    if "storyboard.package" in cur_by_lid:
        sb_entry = cur_by_lid["storyboard.package"]
        try:
            sb = json.loads(Path(sb_entry["path"]).read_text(encoding="utf-8"))
            sv = str(sb.get("schema_version") or "legacy")
            legacy_shots = [
                sh.get("shot_id")
                for sc in (sb.get("scenes") or [])
                for sh in (sc.get("shots") or [])
                if "action" not in sh or "take" in sh
            ]
            storyboard_diag = {
                "artifact_id": sb_entry["artifact_id"],
                "schema_version": sv,
                "v5_compatible": sv == "5.0" and not legacy_shots,
                "legacy_shot_count": len(legacy_shots),
            }
            if not storyboard_diag["v5_compatible"]:
                fixes.append(f"导演包 {sb_entry['artifact_id']} 为旧版 {sv}（含 {len(legacy_shots)} 个旧结构镜头），须用 director_package.py init/put-scene 升级至 5.0")
        except Exception as exc:
            storyboard_diag = {"error": str(exc)}

    for step in st.get("next_actions") or []:
        candidate_ids = step.get("candidate_ids")
        if candidate_ids and step.get("action") in {"director", "video"}:
            fixes.append(f"候选 {', '.join(candidate_ids)} 尚未采用，完成整稿自查后用准确候选 ID 及本版报告办理采用")
    for blk in st.get("blockers") or []:
        if "自查未绑定现行检查清单字节" in blk:
            fixes.append("现行检查清单已更新。待采用候选按现行清单自查并使用新的报告路径；已采用稿保留原自查报告，开案并用 init --from-package 另存新修订，再用新报告办理采用")
        elif "自查未绑定本版产物" in blk:
            fixes.append("自查与稿件修订、字节或上游绑定不一致。核对准确稿件和上游；待采用候选按本版自查，已采用稿开案另存新修订并使用新的报告路径，保留原报告")

    recreation_files = {
        rel: (project / rel).is_file()
        for rel in ("01_原始资料/复刻分段.json", "06_视频/复刻视频提示词.json", "06_视频/红帧分组稿_1比1.json", "06_视频/画布交付回执.json")
    }
    extra = {}
    if canvas and canvas.get("variant_of_canvas"):
        confirmed = canvas.get("variant_canvas_confirmed") is True
        hint = (f".venv/bin/python scripts/stage_context_cli.py set-canvas --project '{project}' "
                f"--target-url '<新增画布URL>' --canvas-file '{canvas['canvas_file']}'")
        seeded = (project / project_variant.SEED_RECEIPT).is_file()
        if confirmed:
            hint = None if project_variant.seed_receipt_matches(project, canvas) else f".venv/bin/python scripts/redframe_variant_canvas.py seed --project '{project}'"
        extra["variant_diagnostics"] = dict(confirmed=confirmed, canvas_file=canvas["canvas_file"],
                                            seed_receipt_exists=seeded, fix_hint=hint)
        if hint:
            fixes.append(hint)
    return {
        **st, **extra,
        "workflow": workflow,
        "canvas_configured": canvas_ok,
        "canvas_title": canvas_title,
        "canvas_title_configured": canvas_title_ok,
        "supplement_generation": check_supplement_generation_readiness(kickoff),
        "asset_diagnostics": asset_diag,
        "storyboard_diagnostics": storyboard_diag,
        "recreation_files": recreation_files if (workflow == "depth-guided-recreation" or any(recreation_files.values())) else None,
        "actionable_fixes": list(dict.fromkeys(fixes)),
    }


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    handlers = {
        "status": status,
        "doctor": cmd_doctor,
        "recover-tx": cmd_recover_tx,
        "kickoff": cmd_kickoff,
        "fork-variant": cmd_fork_variant,
        "set-canvas": cmd_set_canvas,
        "authorize-workflow": context.authorize_workflow,
        "accept-artifact": context.accept_artifact,
        "adopt-package": context.adopt_package,
        "confirm-script-in-chat": context.confirm_script_in_chat,
        "handoff": handoff,
    }
    if args.command in handlers:
        result = handlers[args.command](args)
    elif args.command == "request-script-revision":
        if __package__:
            from .core.revision_control import request_script_revision
        else:
            from core.revision_control import request_script_revision
        try:
            result = request_script_revision(
                args.project, artifact_id=args.artifact_id, quote=args.quote, review_ref=args.review_ref)
        except (OSError, ValueError) as exc:
            raise context.StageContextError(str(exc)) from exc
    elif args.command == "open-change":
        project = Path(args.project).resolve()
        context.require_production(project)
        if not all(value.strip() for value in (args.change_id, args.reason, args.target_logical_id)):
            raise context.StageContextError("变更案须有编号、准确目标及本次修改内容")
        result = context.open_change(
            project, change_id=args.change_id, tier="T1",
            logical_ids=[args.target_logical_id], reason=args.reason,
            authorization_id=args.authorization_id,
        )
        result.update(change_id=args.change_id, target_logical_id=args.target_logical_id)
    elif args.command == "candidate-test":
        usage_contract = None
        if args.usage_contract_json:
            usage_contract = context._read_json(Path(args.usage_contract_json), default=None)
            context.validate_usage_contract(usage_contract)
        result = context.configure_test(
            Path(args.project), args.run_id, args.authorization_ref,
            args.input_artifact, current_stage=args.skill, usage_contract=usage_contract,
        )
    elif args.command == "recreation-prompt-input":
        try:
            result = context.recreation_prompt_context(args.project.resolve(strict=True), args.segment_id)
        except (KeyError, TypeError) as exc:
            raise context.StageContextError(f"局部写词输入结构不完整：{exc}") from exc
    else:
        result = context.validate_text(args.kind, Path(args.path).expanduser().resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", True) else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except context.StageContextError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2) from exc
