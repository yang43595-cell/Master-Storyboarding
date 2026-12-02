"""Read the current production decisions from the existing project request."""

import json
import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .redframe_workspace import DEFAULT_CANVAS_FILE, _canvas_id, _ident, validated_canvas_file
from .product_reference_pack import product_catalog, resolve_product_pack, validate_selection


REQUEST_PATH = Path("00_项目管理/project_request.json")
REDFRAME_MODEL = "Seedance 2.5"
CREATIVE_WORKFLOW = "creative"
RECREATION_WORKFLOW = "depth-guided-recreation"
PENDING_WORKFLOW = "pending"
RECREATION_ENTRY = f"skills/{RECREATION_WORKFLOW}/SKILL.md"
RECREATION_METHOD = f"skills/{RECREATION_WORKFLOW}/modules/recreation-method.md"
PRODUCT_MODES = {"none", "retain", "replace", "insert"}
IMAGE_PROVIDERS = {"imagegen", "dreamina", "chatgpt", "redframe"}
IMAGE_SCOPES = ("required_asset_outputs", "required_assets_and_supplements")
CANVAS_COMPLETION_STATUSES = ("进行中", "定稿")
CANVAS_VARIANT_KEYS = frozenset({"canvas_file", "variant_of_canvas", "variant_canvas_confirmed"})


def canvas_file_kwargs(filename):
    """Keep legacy calls and hashed plans identical when targeting the default file."""
    return {"canvas_file": filename} if filename and filename != DEFAULT_CANVAS_FILE else {}


def validate_canvas_target(canvas):
    filename = validated_canvas_file(canvas.get("canvas_file"))
    if "variant_of_canvas" in canvas:
        origin = canvas["variant_of_canvas"]
        if not isinstance(origin, dict) or filename == validated_canvas_file(origin.get("canvas_file")):
            raise ValueError("变体画布文件不能与源画布相同")
        if not origin.get("target_url") or not origin.get("target_project_id"):
            raise ValueError("源画布须提供 target_url 和 target_project_id")
        if canvas.get("variant_canvas_confirmed") is True:
            if _canvas_id(canvas.get("target_url") or "") == _canvas_id(origin["target_url"]):
                raise ValueError("变体画布 canvasId 不能与源画布相同")
            if canvas.get("target_project_id") != origin.get("target_project_id"):
                raise ValueError("变体画布须位于同一红帧项目")
    return filename


def resolve_canvas_file(canvas):
    if "variant_of_canvas" in canvas and canvas.get("variant_canvas_confirmed") is not True:
        raise ValueError("变体画布尚未登记，先在红帧点 + 新增画布再 set-canvas --target-url --canvas-file")
    return validate_canvas_target(canvas)


def canvas_target_identity(canvas):
    """The full identity used by native Redframe receipts."""
    filename = resolve_canvas_file(canvas)
    _canvas_id(canvas["target_url"])
    _ident(canvas["target_project_id"])
    return {"target_url": canvas["target_url"], "target_project_id": canvas["target_project_id"],
            "canvas_file": filename}


CANVAS_TITLE_METADATA_KEYS = frozenset({"canvas_title", "completion_status", "content_summary", "category"})

_CREATOR_MASK_ID = "creator-polishing-mask-2"
_CREATOR_MASK_NAMES = {
    "造物者温泉酸面膜",
    "造物者温泉酸抛光面膜",
    "造物者温泉酸抛光面膜2.0",
    "造物者温泉酸抛光面膜 2.0",
}
_DEFAULT_PRODUCT_CATEGORIES = {
    _CREATOR_MASK_ID: "碳酸",
}


def normalize_redframe_image_model(raw_model: Any) -> tuple[str, str]:
    value = raw_model.strip() if isinstance(raw_model, str) else ""
    if value.startswith("["):
        try:
            value = json.dumps(json.loads(value), separators=(",", ":"))
        except ValueError:
            pass
    for label, version, aliases in (
        ("Doubao Seedream 5.5", "5-5-261028", ("Seedream 5.5",)),
        ("Doubao Seedream 5.0 Pro", "5-0-pro-260428", ("Seedream 5.0 Pro", "Seedream 5.0")),
    ):
        code = f'["volcengineArkVideo","doubao-seedream-{version}"]'
        if value in (label, code, *aliases):
            return label, code
    raise ValueError(f"不支持的生图模型：{raw_model}")


def check_supplement_generation_readiness(kickoff: dict | None) -> dict[str, Any]:
    kickoff = kickoff or {}
    canvas = kickoff["canvas"] if isinstance(kickoff.get("canvas"), dict) else {}
    grant = kickoff["image_generation"] if isinstance(kickoff.get("image_generation"), dict) else {}
    blocked = []
    if canvas.get("platform") != "redframe":
        blocked.append("canvas.platform")
    for key, validate in (("target_url", _canvas_id), ("target_project_id", _ident), ("canvas_title", parse_canvas_title)):
        try:
            validate(canvas.get(key) or "")
        except (ValueError, TypeError, AttributeError):
            blocked.append(f"canvas.{key}")
    for key, expected in (("provider", "redframe"), ("scope", "required_assets_and_supplements"),
                          ("fee_scope", "existing_quota")):
        if grant.get(key) != expected:
            blocked.append(f"image_generation.{key}")
    if grant.get("reference_upload_authorized") is not True:
        blocked.append("image_generation.reference_upload_authorized")
    if not _text(grant.get("authorization_ref")):
        blocked.append("image_generation.authorization_ref")
    try:
        canonical, _ = normalize_redframe_image_model(grant.get("model"))
    except ValueError:
        canonical = None
        blocked.append("image_generation.model")
    return {"ready": not blocked, "provider": grant.get("provider"), "canonical_model": canonical,
            "scope": grant.get("scope"), "missing_or_blocked": blocked,
            "fix_hint": "按项目已获授权的范围，用 set-canvas 或 kickoff 核对并补齐所列字段。" if blocked else ""}


def default_product_category(product):
    if not isinstance(product, dict):
        return None
    if _text(product.get("category")):
        return product["category"].strip()
    if product.get("mode") == "none":
        return "无产品"
    raw_id = product.get("product_id")
    if isinstance(raw_id, str):
        norm_id = _CREATOR_MASK_ID if raw_id.strip() in _CREATOR_MASK_NAMES else raw_id.strip()
        if norm_id in _DEFAULT_PRODUCT_CATEGORIES:
            return _DEFAULT_PRODUCT_CATEGORIES[norm_id]
    return None


def parse_canvas_title(title):
    msg = '画布标题须采用“完成状况（进行中/定稿）/内容概括/品类”三段格式（如“进行中/都在看我/碳酸”或“定稿/都在看我/碳酸”）'
    if not isinstance(title, str) or not title.strip() or "\r" in title or "\n" in title:
        raise ValueError(msg)
    raw_parts = title.strip().split("/")
    if len(raw_parts) != 3:
        raise ValueError(msg)
    parts = [part.strip() for part in raw_parts]
    if not all(parts) or parts[0] not in CANVAS_COMPLETION_STATUSES:
        raise ValueError(msg)
    return {
        "completion_status": parts[0],
        "content_summary": parts[1],
        "category": parts[2],
        "canvas_title": f"{parts[0]}/{parts[1]}/{parts[2]}",
    }


def format_canvas_title(*, completion_status="进行中", content_summary, category):
    for part in (completion_status, content_summary, category):
        if not isinstance(part, str) or not part.strip() or "/" in part or "\r" in part or "\n" in part:
            raise ValueError(
                '画布标题各段不能为空且不能含“/”或换行，须采用“完成状况（进行中/定稿）/内容概括/品类”格式（如“进行中/都在看我/碳酸”）'
            )
    return parse_canvas_title(f"{completion_status.strip()}/{content_summary.strip()}/{category.strip()}")["canvas_title"]


def require_canvas_title(canvas):
    raw = (canvas or {}).get("canvas_title") if isinstance(canvas, dict) else None
    if not _text(raw):
        raise ValueError(
            '缺少红帧画布标题（kickoff.canvas.canvas_title）：拆解视频后须根据视频内容开头定下标题，'
            '格式为“完成状况（进行中/定稿）/内容概括/品类”（如“进行中/都在看我/碳酸”或“定稿/都在看我/碳酸”）；'
            '请先运行 stage_context_cli.py set-canvas --project "<项目>" --canvas-title "进行中/<内容概括>/<品类>"'
        )
    return parse_canvas_title(raw)["canvas_title"]


def _normalize_product_id(record):
    value = record.get("product_id")
    if isinstance(value, str) and value.strip() in _CREATOR_MASK_NAMES:
        return {**record, "product_id": _CREATOR_MASK_ID}
    return record


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def production_workflow(kickoff):
    creation = (kickoff or {}).get("creation")
    workflow = creation.get("workflow", CREATIVE_WORKFLOW) if isinstance(creation, dict) else CREATIVE_WORKFLOW
    if workflow not in (CREATIVE_WORKFLOW, RECREATION_WORKFLOW, PENDING_WORKFLOW):
        raise ValueError("creation.workflow 须选 creative、depth-guided-recreation 或 pending")
    return workflow


def requires_dialogue_source(kickoff):
    """Whether the kickoff identifies a source-based script, even for a reshoot."""
    kickoff = kickoff or {}
    creation = kickoff.get("creation") or {}
    if not isinstance(creation, dict):
        creation = {}
    if production_workflow(kickoff) in {RECREATION_WORKFLOW, PENDING_WORKFLOW}:
        return True
    for record in (creation, kickoff):
        if any(record.get(key) for key in ("original_video", "source_video", "reference_video", "source_film")):
            return True
        origin = next((record[key] for key in ("story_origin", "story_source", "story_mode", "source_mode")
                       if record.get(key)), None)
        if record.get("is_original") is False or (
                origin and str(origin).strip().lower() not in {"original", "original_story", "原创", "纯原创"}):
            return True
        for key in ("creative_scope", "reference_scope"):
            scope = str(record.get(key) or "")
            scope = re.sub(r"(?:不(?:使用|参考|依据|做)?|无)(?:任何)?(?:对标|原片|复刻)", "", scope)
            if re.search(r"对标|原片|复刻|非纯?原创|改编|recreat|adaptation|benchmark|non[-_ ]original", scope, re.I):
                return True
            if key == "reference_scope" and re.search(r"original_video|source_video|source_film|\.(?:mp4|mov|mkv)\b", scope, re.I):
                return True
    return False


def _positive_seconds(value):
    if type(value) not in (int, float) or value <= 0:
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def product_demo_timing_advisory(kickoff):
    """Compare a confirmed target window with a referenced estimate."""
    if not kickoff or kickoff["product"].get("product_usage") != "real_use":
        return None
    creation = kickoff.get("creation")
    if not isinstance(creation, dict):
        return None
    timing = creation.get("product_demo_timing")
    if not isinstance(timing, dict):
        return None

    window = _positive_seconds(timing.get("target_seconds"))
    if window is None or not _text(timing.get("decision_ref")):
        return None

    report = {"window_seconds": window, "window_source": "confirmed"}
    estimate = _positive_seconds(timing.get("estimated_minimum_seconds"))
    basis = timing.get("estimate_basis")
    if estimate is None or not _text(basis):
        return {**report, "status": "unchecked", "reason": "missing_estimate_or_basis"}

    conflict = estimate > window and not math.isclose(estimate, window, rel_tol=0, abs_tol=1e-6)
    return {**report, "status": "conflict" if conflict else "fits",
            "estimated_minimum_seconds": estimate, "estimate_basis": basis.strip(),
            "shortfall_seconds": round(estimate - window, 6) if conflict else 0}


def load_project_request(project):
    path = Path(project) / REQUEST_PATH
    try:
        request = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取项目需求：{path}") from exc
    if not isinstance(request, dict):
        raise ValueError(f"项目需求必须是 JSON 对象：{path}")
    return request


def load_kickoff(project):
    request = load_project_request(project)
    if "kickoff" not in request:
        return None
    return validate_kickoff(request["kickoff"])


def validate_kickoff(kickoff, *, for_registration=False):
    if not isinstance(kickoff, dict) or not _text(kickoff.get("decision_ref")):
        raise ValueError("开工决定须登记 decision_ref")
    production_workflow(kickoff)
    product = kickoff.get("product")
    if not isinstance(product, dict) or not _text(product.get("mode")) or product["mode"] not in PRODUCT_MODES:
        raise ValueError("开工产品须明确选择 none / retain / replace / insert")
    promotion_fields = {"promotion_copy", "promotion_decision_ref", "promotion_dialogue"}
    if promotion_fields & product.keys():
        if product["mode"] == "none" or not all(
            _text(product.get(key)) for key in ("promotion_copy", "promotion_decision_ref")
        ):
            raise ValueError("活动口径须登记对应产品、promotion_copy 和 promotion_decision_ref")
        if "promotion_dialogue" in product and not _text(product["promotion_dialogue"]):
            raise ValueError("promotion_dialogue 须为用户确认的完整口播原文")
    if product["mode"] == "none":
        if "product_id" in product or "product_usage" in product:
            raise ValueError("无广告项目不能同时选定广告产品或用法")
    elif not _text(product.get("product_id")) or product.get("product_usage") not in ("display", "real_use"):
        raise ValueError("有广告时须登记准确 product_id 和 product_usage")
    else:
        product = _normalize_product_id(product)
    if for_registration:
        if product["mode"] != "none" and not {"reference_pack_revision", "reference_pack_sha256"} & product.keys():
            selected = next((item for item in product_catalog() if item["product_id"] == product["product_id"]), None)
            if selected:
                versions = selected["versions"]
                if len(versions) != 1:
                    raise ValueError("该商品有多个参考包版本，须指定准确 reference_pack_revision")
                product = {**product, "reference_pack_revision": versions[0]["revision"]}
        pack = resolve_product_pack(product, for_registration=True)
        if pack:
            product = {**product, "reference_pack_sha256": pack["manifest_sha256"]}
    else:
        validate_selection(product)
    kickoff = {**kickoff, "product": product}
    canvas = kickoff.get("canvas")
    if for_registration and isinstance(canvas, dict) and canvas.get("platform") == "redframe":
        canvas = {"aspect_ratio": "9:16", "resolution": "480p", **canvas, "model": REDFRAME_MODEL}
        kickoff = {**kickoff, "canvas": canvas}
    if "canvas" in kickoff:
        if not isinstance(canvas, dict) or not all(_text(canvas.get(key)) for key in (
            "platform", "model", "aspect_ratio", "resolution"
        )):
            raise ValueError("画布须登记平台、模型、画幅和分辨率")
        validate_canvas_target(canvas)
        if canvas.get("target_url") is not None:
            url = urlsplit(canvas["target_url"] if _text(canvas["target_url"]) else "")
            if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password:
                raise ValueError("画布 target_url 必须是准确 HTTP(S) 地址")
        if canvas.get("target_project_id") is not None and not _text(canvas["target_project_id"]):
            raise ValueError("画布项目 ID 无效")
        if canvas.get("target_url") is None and canvas.get("create_new") is not True:
            raise ValueError("须登记准确画布地址或明确新建")
        if canvas["platform"] == "xiaoyunque" and canvas["resolution"].lower() != "480p":
            raise ValueError("小云雀画布须采用 480p")
        if for_registration and canvas.get("canvas_title") is None and _text(canvas.get("content_summary")):
            cat = canvas.get("category") or default_product_category(product)
            if not _text(cat):
                raise ValueError("根据开头内容自动拼装画布标题时须提供品类（canvas.category）")
            status = canvas.get("completion_status") or "进行中"
            canvas = {
                **canvas,
                "canvas_title": format_canvas_title(
                    completion_status=status,
                    content_summary=canvas["content_summary"],
                    category=cat,
                ),
            }
            kickoff = {**kickoff, "canvas": canvas}
        if canvas.get("canvas_title") is not None:
            parsed_title = parse_canvas_title(canvas["canvas_title"])
            for sub_key in ("completion_status", "content_summary", "category"):
                if canvas.get(sub_key) is not None and (
                    not _text(canvas.get(sub_key)) or canvas[sub_key].strip() != parsed_title[sub_key]
                ):
                    raise ValueError(f"canvas.{sub_key} 与 canvas.canvas_title 不一致")
            if for_registration:
                canvas = {**canvas, "canvas_title": parsed_title["canvas_title"]}
                kickoff = {**kickoff, "canvas": canvas}
    generation = kickoff.get("image_generation")
    if generation is not None:
        if not isinstance(generation, dict):
            raise ValueError("生图授权须为 JSON 对象")
        if for_registration and generation.get("provider") == "redframe" and not {"outputs", "scope"} & generation.keys():
            generation = {**generation, "scope": "required_assets_and_supplements"}
            kickoff["image_generation"] = generation
        outputs = generation.get("outputs")
        if "outputs" in generation:
            scope_valid = ("scope" not in generation and isinstance(outputs, dict) and bool(outputs)
                           and all(_text(ast) and isinstance(keys, list) and keys
                                   and all(_text(key) for key in keys) for ast, keys in outputs.items()))
        else:
            scope_valid = generation.get("scope") in IMAGE_SCOPES
        if (not scope_valid
                or not _text(generation.get("provider")) or generation["provider"] not in IMAGE_PROVIDERS
                or not _text(generation.get("model"))
                or not _text(generation.get("authorization_ref"))
                or generation.get("reference_upload_authorized") is not True
                or generation.get("fee_scope") != "existing_quota"):
            raise ValueError("生图授权须登记工具、模型、参考上传、既有额度、获准范围与授权依据")
    return kickoff


def bind_stage_request(request, kickoff):
    if "kickoff" in request and request["kickoff"] != kickoff:
        raise ValueError("开工决定须来自项目需求记录")
    request = _normalize_product_id(request)
    if kickoff is None:
        return request
    product = kickoff["product"]
    for key in ("product_id", "product_usage"):
        if key in request and request[key] != product.get(key):
            raise ValueError(f"阶段请求的 {key} 与项目开工决定冲突")
    return {**request, "kickoff": kickoff,
            **{key: product[key] for key in ("product_id", "product_usage") if key in product}}


def grant_covers_asset(grant, ast_id, output_id):
    """Check scope after the caller validates the current AST and output."""
    return grant is not None and (
        grant.get("scope") in IMAGE_SCOPES or output_id in grant.get("outputs", {}).get(ast_id, [])
    )


def kickoff_project(project, answers=None):
    from .errors import StageContextError
    from .io import project_lock, read_stage_json, write_json
    from .revision_store import require_production
    project = project.resolve(strict=True)
    if not project.is_dir():
        raise StageContextError("开工决定必须从业务项目目录读取")
    if answers is not None:
        answers = validate_kickoff(answers, for_registration=True)
        with project_lock(project):
            require_production(project)
            path = project / REQUEST_PATH
            request = read_stage_json(path, default={})
            if not isinstance(request, dict):
                raise StageContextError("项目需求必须是 JSON 对象")
            previous = request.get("kickoff")
            registered = (previous.get("canvas") or {}) if isinstance(previous, dict) else {}
            if "variant_of_canvas" in registered:
                binding = CANVAS_VARIANT_KEYS | {"target_url", "target_project_id"}
                if any((answers.get("canvas") or {}).get(k) != registered.get(k) for k in binding):
                    raise StageContextError("变体开工须保留当前画布登记，修改目标请用 set-canvas")
            existing = previous.get("product") if isinstance(previous, dict) else None
            selected = answers["product"]
            if "reference_pack_revision" in selected:
                choice = next((item for item in product_catalog()
                               if item["product_id"] == selected["product_id"]), None)
                current = {item["revision"] for item in (choice or {}).get("versions", [])}
                lock_fields = ("product_id", "reference_pack_revision", "reference_pack_sha256")
                if (choice and selected["reference_pack_revision"] not in current
                        and any((existing or {}).get(key) != selected[key] for key in lock_fields)):
                    raise StageContextError("历史产品包仅供已有同版本锁定的项目续用；请从当前版本选择")
            if (isinstance(existing, dict) and existing.get("reference_pack_sha256")
                    and selected.get("reference_pack_sha256")
                    and (existing.get("product_id"), existing.get("reference_pack_revision"))
                    == (selected["product_id"], selected["reference_pack_revision"])
                    and existing["reference_pack_sha256"] != selected["reference_pack_sha256"]):
                raise StageContextError("已有项目锁定的同一参考包版本字节已变化，请还原文件或选择新版本")
            write_json(path, {**request, "kickoff": answers})
    kickoff = load_kickoff(project)
    result = {"ok": kickoff is not None, "path": str(project / REQUEST_PATH), "kickoff": kickoff,
              "workflow": production_workflow(kickoff)}
    if kickoff is None:
        result["product_choices"] = product_catalog()
        result["product_choice_prompt"] = "请用户选择本项目使用哪款产品、提供其他准确商品，或明确无产品"
    if (timing := product_demo_timing_advisory(kickoff)) is not None:
        result["product_demo_timing"] = timing
    if kickoff and not kickoff.get("image_generation"):
        result["image_generation_missing"] = (
            "开工单还没登记生图授权（image_generation）：编导采用后资产阶段只能盘点和复用，不能出图。"
            "用户已同意缺图用现有额度生成时，现在就在开工 JSON 补 image_generation："
            "provider（redframe/imagegen/dreamina/chatgpt）、model、scope（required_asset_outputs 或 "
            "required_assets_and_supplements）、authorization_ref（用户原话位置）、"
            "reference_upload_authorized: true、fee_scope: existing_quota")
    if (
        kickoff
        and isinstance(kickoff.get("canvas"), dict)
        and kickoff["canvas"].get("platform") == "redframe"
        and not kickoff["canvas"].get("canvas_title")
    ):
        result["canvas_title_missing"] = (
            "红帧画布尚未登记标题（canvas.canvas_title）：拆解视频后须根据视频内容开头定下标题，"
            "格式为“完成状况（进行中/定稿）/内容概括/品类”（如“进行中/都在看我/碳酸”），"
            "写入画布前请用 stage_context_cli.py set-canvas --canvas-title 补齐"
        )
    if kickoff and (pack := resolve_product_pack(kickoff["product"])):
        compact_refs = [
            {key: item[key] for key in ("id", "path", "role", "usages", "coverage", "action_key") if key in item}
            for item in pack.get("references", [])
        ]
        result["product_reference_pack"] = {**pack, "references": compact_refs}
    return result
