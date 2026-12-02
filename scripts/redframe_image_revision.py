"""Resume a single Redframe candidate from its existing production request and sources."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys

from PIL import Image

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.core.io import file_lock, read_json, sha256_file, write_bytes, write_json
from scripts.core.project_kickoff import (
    grant_covers_asset,
    normalize_redframe_image_model,
    load_kickoff,
    parse_canvas_title,
    require_canvas_title, resolve_canvas_file,
    resolve_product_pack,
)
from scripts.core.redframe_image_ui import (ImageUIError, _canvas_id, _ident, _one, image_browser_session,
                                             image_resume_step, project_receipt_sources as _project_receipt_sources)
from scripts.core.redframe_workspace import _image_output_path
from scripts.core.revision_store import require_production

def _resolve_model(raw_model):
    return normalize_redframe_image_model(raw_model)[1]


def _setting_matches(actual, expected, key):
    if actual == expected:
        return True
    if key == 'model':
        try:
            return json.loads(actual) == json.loads(expected)
        except (ValueError, TypeError):
            return False
    return False


def _model_option_text(model_value):
    text = str(model_value)
    if '5-0' in text or '5.0' in text:
        return 'Seedream 5.0'
    if '5-5' in text or '5.5' in text:
        return 'Seedream 5.5'
    raise ValueError(f'无法匹配红帧模型下拉项：{model_value}')


def project_path(project, filename):
    path = (project / filename).resolve()
    if not path.is_relative_to(project):
        raise ValueError(f'候选和回执须在项目内：{filename}')
    return path


def _image_targets(spec):
    if "target" not in spec:
        targets = spec.get("image_targets")
    elif "image_targets" not in spec or spec["image_targets"] == [spec["target"]]:
        targets = [spec["target"]]
    else:
        raise ValueError("单图请求的 target 与 image_targets 不一致")
    if not isinstance(targets, list) or not targets or any(
            not isinstance(target, str) or not target.strip() or target != target.strip() for target in targets):
        raise ValueError("请求须提供 target 或有效的 image_targets")
    return targets


def _single_target(spec):
    targets = _image_targets(spec)
    if len(targets) != 1:
        raise ValueError("本入口每次只接收一项生图目标")
    return targets[0]


def _request_ownership(project, plan):
    return project_path(project, Path("00_项目管理/执行上下文/单图返修") / (plan["request_sha256"] + ".json"))


def _owned_receipt(project, ownership, supplied):
    if not ownership.is_file():
        return supplied
    receipt = project_path(project, read_json(ownership)["receipt"])
    if not receipt.is_file():
        raise ValueError(f"已登记候选回执缺失，先恢复原文件：{receipt}")
    return receipt


def _bind_receipt(project, ownership, path, receipt):
    if not ownership.exists():
        write_json(path, receipt)
        write_json(ownership, {"receipt": path.relative_to(project).as_posix()})


@contextmanager
def _locked_receipt(project, ownership, supplied):
    # Requests with the same hash always lock the same authoritative receipt.
    with file_lock(ownership.with_suffix(".lock")):
        path = _owned_receipt(project, ownership, supplied)
        with file_lock(path.with_suffix(".lock")):
            yield path


def revision_plan(project, previous, request):
    require_production(project)
    old = read_json(previous)
    raw = request.read_bytes()
    request_sha = hashlib.sha256(raw).hexdigest()
    if request_sha == old.get('request_sha256'):
        raise ValueError('返修须提供独立的新请求，原请求通过原回执续作')
    spec = json.loads(raw)
    target = _single_target(spec)
    ast, _, output = target.partition('@')
    if ast != old['target'].partition('@')[0]:
        raise ValueError('单图返修须属于同一资产或分镜补图请求')
    submit = old['image_submission']
    node = _ident(submit['node_id'])
    kickoff = load_kickoff(project)
    canvas, grant = kickoff['canvas'], kickoff['image_generation']
    if (canvas['platform'] != 'redframe' or grant['provider'] != 'redframe'
            or submit['project_id'] != canvas['target_project_id']
            or submit['canvas_id'] != _canvas_id(canvas['target_url'])):
        raise ValueError('原回执与本项目登记的红帧画布不符')
    asset = target.startswith('AST-')
    if (asset and not grant_covers_asset(grant, ast, output)
            or not asset and grant.get('scope') != 'required_assets_and_supplements'):
        raise ValueError('当前生图授权未覆盖本输出')
    settings = submit['settings']
    requested_model = (spec.get('settings') or {}).get('model')
    approved_model = _resolve_model(grant.get('model'))
    if (settings['count'] != 1 or _resolve_model(settings['model']) != approved_model
            or requested_model and _resolve_model(requested_model) != approved_model):
        raise ValueError('单图返修须沿用原图单张参数，且模型须符合当前生图授权')
    available = dict(submit['sources'])
    if old.get('file') and old.get('image_result', {}).get('node_id') == node:
        previous_sha = old['file']['sha256']
        rejected = not asset and any(row.get('visual_status') == 'failed' and row.get('sha256') == previous_sha
                       for row in old.get('items', []))
        if not rejected:
            available[node] = previous_sha
    sources = {}
    pack = _selected_pack(kickoff)
    for filename in spec['source_files']:
        sha = sha256_file(_resolve_create_source(project, pack, filename))
        matches = [i for i, checksum in available.items() if checksum == sha]
        if len(matches) != 1 or matches[0] in sources:
            raise ValueError(f'本轮参考须能唯一复用原回执源卡或原成图：{filename}')
        sources[_ident(matches[0])] = sha
    scene = next((row for row in spec.get('scenes', []) if
                  f"{row['asset_id']}@{row['output_id']}" == target), {})
    prompt = scene.get('prompt') or spec.get('prompt') or spec['brief']
    roles = spec.get('source_roles', ['参考范围见正文。'] if len(sources) == 1 else [])
    if (not prompt.strip() or len(roles) != len(sources)
            or not all(isinstance(role, str) and role.strip() for role in roles)):
        raise ValueError('本图须有准确提示词，多参考须按 source_files 顺序给 source_roles')
    source_assets = {}
    for ident, checksum in sources.items():
        source = (old.get('sources') or {}).get(ident) if isinstance(old.get('sources'), dict) else None
        if isinstance(source, dict) and source.get('asset_id'):
            source_assets[ident] = [source['asset_id'], source.get('output_kind')]
        if ident == node and asset:
            source_assets[ident] = [ast, old.get('output_kind')]
        if scene.get('source', {}).get('sha256') == checksum and scene['source'].get('asset_id'):
            source_assets[ident] = [scene['source']['asset_id'], scene['source'].get('output_kind')]
    return dict(target=target, old_target=old['target'], previous_target=spec.get('previous_target'),
                source_assets=source_assets,
                output_kind=spec.get('output_kind') or spec.get('image_output_kinds', {}).get(target) or old.get('output_kind'),
                canvas_file=resolve_canvas_file(canvas), project_id=submit['project_id'], canvas_url=canvas['target_url'], original_node=node,
                request_sha256=request_sha, sources=sources, source_roles=roles,
                prompt=prompt, settings=settings)


def check_preparation(project, request, plan, actor_id, task_id, context_id):
    require_production(project)
    if not Path(request).is_file() or sha256_file(request) != plan['request_sha256']:
        raise ValueError('单图请求文件缺失或字节已变化')


def new_card_point(ui, original_node):
    locator = ui.focus(original_node)
    box = locator.bounding_box()
    point = ui.page.evaluate("""box => {
      const origin = [box.x + box.width + 50, box.y];
      const width = Math.max(160, box.width), height = Math.max(140, box.height);
      const occupied = [...document.querySelectorAll('.vue-flow__node')].map(n=>n.getBoundingClientRect());
      const points = [];
      for (let y=100; y<innerHeight-180; y+=80) for (let x=100; x<innerWidth-220; x+=100) {
        if (x+width < innerWidth-35 && y+height < innerHeight-55 &&
            !occupied.some(r=>r.left<x+width && r.right>x && r.top<y+height && r.bottom>y) &&
            [[0,0],[width,0],[0,height],[width,height]].every(([dx,dy]) =>
            document.elementFromPoint(x+dx,y+dy)?.classList.contains('vue-flow__pane')))
          points.push([x,y]);
      }
      return points.sort((a,b)=>Math.hypot(a[0]-origin[0],a[1]-origin[1])-
        Math.hypot(b[0]-origin[0],b[1]-origin[1]))[0];
    }""", box)
    if not point:
        raise ValueError('本视口没有可核实的候选空位')
    return point


def _scan_empty_point(ui, width=180, height=160):
    viewport = getattr(ui.page, 'viewport_size', None) or {}
    vw, vh = viewport.get('width'), viewport.get('height')
    point = ui.page.evaluate("""({width, height, vw, vh}) => {
      const occupied = [...document.querySelectorAll('.vue-flow__node')].map(n => n.getBoundingClientRect());
      const limitX = (vw ? Math.min(innerWidth, vw) : innerWidth) - 35 - width;
      const limitY = (vh ? Math.min(innerHeight, vh) : innerHeight) - 55 - height;
      for (let y = 80; y <= limitY; y += 60) {
        for (let x = 80; x <= limitX; x += 80) {
          if (!occupied.some(r => r.left < x + width && r.right > x && r.top < y + height && r.bottom > y) &&
              [[0, 0], [width, 0], [0, height], [width, height]].every(([dx, dy]) =>
                document.elementFromPoint(x + dx, y + dy)?.classList.contains('vue-flow__pane'))) {
            return [x, y];
          }
        }
      }
      return null;
    }""", {'width': width, 'height': height, 'vw': vw, 'vh': vh})
    if point and vw and vh and (not 0 < point[0] < vw or not 0 < point[1] < vh):
        return None
    return point


def viewport_empty_point(ui, width=180, height=160):
    point = _scan_empty_point(ui, width=width, height=height)
    if point is not None:
        return point
    if callable(getattr(ui, 'fit_view', None)):
        ui.fit_view()
    else:
        ui._click(ui.page.get_by_role('button', name='适应视图', exact=True), 'fit canvas')
    point = _scan_empty_point(ui, width=width, height=height)
    if not point:
        raise ValueError('本视口没有可核实的候选空位')
    return point


def configure(ui, node, settings):
    current = _one(ui.workspace.read_canvas()['nodes'], node)['data']
    for key in ('model', 'ratio', 'size'):
        if _setting_matches(current.get(key), settings[key], key):
            continue
        host = ui.focus(node)
        if key == 'model':
            host.get_by_role('combobox', name='生成模型').click()
            ui.page.get_by_role('option').filter(has_text=_model_option_text(settings['model'])).click()
        else:
            host.get_by_role('button', name='选择图片比例和分辨率', exact=True).click()
            ui.page.get_by_role('button', name=settings[key], exact=True).click()
        ui._wait_canvas(lambda graph: True if _setting_matches(
            _one(graph['nodes'], node)['data'].get(key), settings[key], key
        ) else None, '保存成图参数 ' + key, timeout=60)
        if key != 'model':
            ui.page.keyboard.press('Escape')


def _resume_locked_node(ui, project, canvas_id, receipt, save, pick_point, recovered_node):
    with file_lock(project / '00_项目管理/执行上下文/红帧建卡' / (canvas_id + '.lock'), timeout_seconds=100):
        if 'previous_node_ids' in receipt and not receipt.get('node_id'):
            created = ui.find_new_nodes(receipt['previous_node_ids'], generation=True)
            ids = [row['id'] for row in created]
            if not recovered_node or recovered_node not in ids:
                raise ValueError(f'建卡结果待核，原画布新增图片节点 {ids}；核实归属后用 --recover-node 接续')
            candidate = next(row['data'] for row in created if row['id'] == recovered_node)
            if candidate.get('prompt') or (candidate.get('outputs') or {}).get('image', {}).get('value'):
                raise ValueError('待找回的节点已有其他正文或图片')
            receipt['node_id'] = recovered_node
            save()
        point = (0, 0) if receipt.get('node_id') else pick_point()
        return ui.resume_image_node(receipt, lambda _: save(), *point)


def _finalize_image_output(ui, project, receipt, save, destination, *, output_kind):
    if not receipt.get('image_result'):
        receipt['image_result'] = ui.query(receipt, timeout=180)
        save()
    result = ui.finish_asset_image(project, receipt, save, output_kind=output_kind)
    ui.page.reload(wait_until='domcontentloaded')
    ui.assert_target()
    node = _one(ui.workspace.read_canvas()['nodes'], result['node_id'])
    if _image_output_path(node) != result['output']:
        raise ValueError('刷新后未找到这次提交的原图')
    # The origin and node-owned output URL have been checked by assert_target/_image_output_path.
    data = ui.page.evaluate("""async ({directory,path}) => {
      const res = await fetch('/api/workspaces/files/read?'+new URLSearchParams({directory,path}),
        {credentials:'same-origin',cache:'no-store',redirect:'error',signal:AbortSignal.timeout(45000)});
      if (!res.ok) throw Error('image read '+res.status);
      const blob=await res.blob();
      return await new Promise((ok,fail)=>{const r=new FileReader();
        r.onload=()=>ok(r.result.split(',')[1]);r.onerror=fail;r.readAsDataURL(blob);});
    }""", dict(directory=ui.workspace.directory, path=result['output']))
    raw = base64.b64decode(data, validate=True)
    with Image.open(BytesIO(raw)) as im:
        im.load()
        suffix = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp'}[im.format]
        path = project_path(project, destination.with_suffix(suffix))
        checksum = hashlib.sha256(raw).hexdigest()
        if path.exists():
            if sha256_file(path) != checksum:
                raise ValueError(f'已有其他候选占用路径：{path}')
        else:
            write_bytes(path, raw)
        receipt['file'] = dict(path=path.relative_to(project).as_posix(),
                               sha256=checksum, dimensions=list(im.size))
    receipt['canvas_verified_phase'] = 'after_refresh'
    save()


def _write_configure_submit(ui, node, parts, settings, sources, receipt, save):
    try:
        body = ui.write_prompt(node, parts)
    except ImageUIError as exc:
        if exc.operation != 'focus image prompt':
            raise
        # No submission has occurred. Refresh and rebind only this node's editor.
        ui.page.reload(wait_until='domcontentloaded')
        body = ui.write_prompt(node, parts)
    configure(ui, node, settings)
    ui.submit_once(node, settings=settings, sources=sources, prompt=body,
                   receipt=receipt, save_receipt=lambda _: save())


def run_revision(ui, project, plan, receipt, save, destination, *, recovered_node=None):
    if not receipt.get('image_submission'):
        # _new_node identifies its own newly persisted card against a before-ID snapshot.
        # Only that small critical section needs serialization across distinct candidates.
        canvas_id = _canvas_id(plan['canvas_url'])
        node = _resume_locked_node(ui, project, canvas_id, receipt, save,
                                   lambda: new_card_point(ui, plan['original_node']), recovered_node)
        ui.rename(node, destination.stem)
        parts = [plan['prompt']]
        for i, (source, role) in enumerate(zip(plan['sources'], plan['source_roles']), 1):
            if source in plan['source_assets']:
                ast, kind = plan['source_assets'][source]
                ui.ensure_asset_card(project, ast, kind, source, plan['sources'][source], receipt, save)
            ui.connect(source, node)
            parts.append(dict(index=i, source_id=source, text=role))
        _write_configure_submit(ui, node, parts, plan['settings'], plan['sources'], receipt, save)
    _finalize_image_output(ui, project, receipt, save, destination, output_kind=plan['output_kind'])


def existing_receipt(path, plan, binding):
    if not path.exists():
        if plan['target'] != plan['old_target'] and plan['previous_target'] != plan['old_target']:
            raise ValueError('更换输出编号须在本次请求明确绑定 previous_target')
        return dict(target=plan['target'], request_sha256=plan['request_sha256'],
                    revision=binding, output_kind=plan['output_kind'])
    receipt = read_json(path)
    if receipt.get('mode') == 'create':
        raise ValueError('此回执属于首次生图请求，请沿原入口续作')
    if receipt.get('revision') == binding:
        if (not receipt.get('image_submission') and plan['target'] != plan['old_target']
                and plan['previous_target'] != plan['old_target']):
            raise ValueError('更换输出编号须在本次请求明确绑定 previous_target')
        return receipt
    # Existing production receipts predate the revision command. A recorded submission
    # bound to these exact inputs can be recovered, never submitted again.
    submission = receipt.get('image_submission') or {}
    if ('revision' not in receipt and receipt.get('target') == plan['target']
            and receipt.get('request_sha256') == plan['request_sha256']
            and submission.get('canvas_id') == _canvas_id(plan['canvas_url'])
            and submission.get('project_id') == plan['project_id']
            and submission.get('settings') == plan['settings']
            and list((submission.get('sources') or {}).items()) == list(plan['sources'].items())
            and submission.get('node_id') == receipt.get('node_id') and receipt.get('node_id')):
        return receipt
    raise ValueError('该回执已属于其他请求或建卡归属尚待核实；请核对原单图回执')


def prepare_request(argv):
    """Derive a separately named one-target request while retaining the exact prior sources."""
    parser = argparse.ArgumentParser(description='沿上一版单图回执仅改提示词，另存本轮制作请求')
    for name in ('project', 'previous', 'request'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--from-request', type=Path, help='旧回执同目录找不到唯一同哈希制作请求时指定')
    edit = parser.add_mutually_exclusive_group(required=True)
    edit.add_argument('--replace', nargs=2, metavar=('原句', '新句'))
    edit.add_argument('--new-prompt', help='本图完整修订后的提示词')
    args = parser.parse_args(argv)
    root = args.project.resolve(strict=True)
    require_production(root)
    previous = project_path(root, args.previous)
    destination = project_path(root, args.request)
    old = read_json(previous)
    candidates = ([project_path(root, args.from_request)] if args.from_request else
                  sorted(previous.parent.glob('*制作请求*.json')))
    matches = [p for p in candidates if p.is_file() and sha256_file(p) == old.get('request_sha256')]
    if len(matches) != 1:
        raise ValueError('旧回执未唯一对应制作请求；用 --from-request 指向同字节原请求')
    source = matches[0]
    if destination.suffix != '.json' or destination in {previous, source}:
        raise ValueError('新请求须另存为项目内 JSON')
    spec = read_json(source)
    target = old['target']
    targets = _image_targets(spec)
    if targets.count(target) != 1:
        raise ValueError('旧请求未唯一列出本图目标')
    scenes = [r for r in spec.get('scenes', []) if f"{r['asset_id']}@{r['output_id']}" == target]
    if len(targets) > 1:
        if len(scenes) != 1 or 'source' not in scenes[0] or spec.get('source_roles'):
            raise ValueError('多目标请求缺少该图独立提示词或原件职责；请指定单图制作请求')
        record = scenes[0]['source']
        local = (root / record['path']).resolve()
        suffix = Path(record['path']).parts
        files = [f for f in spec['source_files'] if (root / f).resolve() == local or
                 (Path(f).is_absolute() and not Path(record['path']).is_absolute()
                  and Path(f).parts[-len(suffix):] == suffix)]
        if len(files) != 1 or sha256_file(local) != record['sha256']:
            raise ValueError('同批中本图对应的参考原件不唯一或已换版')
        spec.update(image_targets=[target], source_files=[record['path']], scenes=scenes)
        if 'image_output_kinds' in spec:
            spec['image_output_kinds'] = {target: spec['image_output_kinds'][target]}
    if spec.get('scenes') and len(scenes) != 1:
        raise ValueError('本图场景提示词不唯一')
    row = scenes[0] if scenes else spec
    key = 'prompt' if 'prompt' in row else 'brief'
    before = row[key]
    if args.replace:
        needle, replacement = args.replace
        if not needle or before.count(needle) != 1:
            raise ValueError('原句未唯一命中本图提示词，未写入新请求')
        revised = before.replace(needle, replacement, 1)
    else:
        revised = args.new_prompt
    if not revised.strip() or revised == before:
        raise ValueError('需要有实际改动的提示词')
    row[key] = revised
    # 'brief' is often a round-wide orchestration note. The new request only concerns one image.
    if row is not spec:
        spec['brief'] = revised
    spec['previous_target'] = target
    spec.pop('output_path', None)  # revisions have a separate candidate destination
    spec.pop('decision_ref', None)  # the prior feedback is not approval of this change
    with file_lock(destination.with_suffix('.lock')):
        if destination.exists() and read_json(destination) != spec:
            raise ValueError('新请求路径已被另一版占用；请另存，不覆盖已有版本')
        if not destination.exists():
            write_json(destination, spec)
    return dict(target=target, request=str(destination), source=str(source), submits=0)


def _resolve_create_source(project, pack, filename):
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError('参考图路径不能为空')
    raw_path = Path(filename)
    local = (project / raw_path).resolve()
    if local.is_relative_to(project) and local.is_file():
        return local
    if pack:
        allowed = {Path(ref['path']).resolve() for ref in pack.get('references', []) if isinstance(ref.get('path'), str)}
        pack_dir = Path(pack['manifest_path']).resolve().parent
        repo_root = Path(__file__).resolve().parents[1]
        candidates = ([raw_path.resolve()] if raw_path.is_absolute()
                      else [(pack_dir / raw_path).resolve(), (repo_root / raw_path).resolve()])
        for cand in candidates:
            if cand.is_file() and cand in allowed:
                return cand
    raise ValueError(f'参考图须在项目内或已绑定产品包内且存在：{filename}')


def _resolve_source_asset(spec, filename, checksum, index):
    sa = spec.get('source_assets')
    val = sa[index] if isinstance(sa, list) and index < len(sa) else (
        sa.get(filename) or sa.get(checksum) if isinstance(sa, dict) else None
    )
    if isinstance(val, (list, tuple)) and len(val) == 2 and val[0]:
        return (val[0], val[1])
    if isinstance(val, dict) and val.get('asset_id'):
        return (val['asset_id'], val.get('output_kind'))
    return None


def _selected_pack(kickoff):
    product = kickoff.get('product') if isinstance(kickoff.get('product'), dict) else None
    return (resolve_product_pack(product)
            if product and product.get('mode', 'none') != 'none' and 'reference_pack_revision' in product else None)


def create_plan(project, request, output_arg=None):
    require_production(project)
    raw = request.read_bytes()
    spec = json.loads(raw)
    target = _single_target(spec)
    if spec.get('previous_target'):
        raise ValueError('已绑定 previous_target 的请求须走单图返修入口')
    ast, _, output = target.partition('@')
    kickoff = load_kickoff(project) or {}
    canvas, grant = kickoff.get('canvas') or {}, kickoff.get('image_generation') or {}
    if canvas.get('platform') != 'redframe' or grant.get('provider') != 'redframe':
        raise ValueError('项目开工单缺少红帧画布或生图授权')
    project_id = _ident(canvas.get('target_project_id'))
    canvas_url = canvas.get('target_url')
    canvas_id = _canvas_id(canvas_url)
    canvas_title = require_canvas_title(canvas)
    asset = target.startswith('AST-')
    if (asset and not grant_covers_asset(grant, ast, output)
            or not asset and grant.get('scope') != 'required_assets_and_supplements'):
        raise ValueError('当前生图授权未覆盖本输出')
    raw_output = output_arg if output_arg is not None else spec.get('output_path')
    if not raw_output:
        raise ValueError('须通过 --output 或请求中的 output_path 指定项目内目标成图路径')
    destination = project_path(project, Path(raw_output))
    if destination.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}:
        raise ValueError('成图路径须为项目内图片')
    raw_settings = spec.get('settings') if isinstance(spec.get('settings'), dict) else {}
    approved_model = _resolve_model(grant.get('model'))
    if raw_settings.get('model') and _resolve_model(raw_settings['model']) != approved_model:
        raise ValueError('请求生图模型与项目授权不符')
    output_kind = spec.get('output_kind') or (spec.get('image_output_kinds') or {}).get(target)
    default_ratio = {"大头照": "3:4", "服装": "4:3", "服装三视图": "4:3"}.get(output_kind)
    settings = dict(
        model=approved_model,
        ratio=raw_settings.get('ratio') or spec.get('ratio') or spec.get('aspect_ratio') or default_ratio or canvas.get('aspect_ratio') or '9:16',
        size=raw_settings.get('size') or spec.get('size') or '2K',
        count=raw_settings.get('count', 1),
    )
    if (not isinstance(settings['ratio'], str) or not settings['ratio'].strip()
            or not isinstance(settings['size'], str) or not settings['size'].strip()
            or type(settings['count']) is not int or settings['count'] != 1):
        raise ValueError('生图参数 ratio / size / count 无效')
    scene = next((row for row in spec.get('scenes', [])
                  if f"{row.get('asset_id')}@{row.get('output_id')}" == target), {})
    prompt = scene.get('prompt') or spec.get('prompt') or spec.get('brief') or ''
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError('单图创建请求缺少生成提示词')
    raw_files = spec.get('source_files', [])
    if not isinstance(raw_files, list):
        raise ValueError('source_files 须为路径列表')
    pack = _selected_pack(kickoff)
    entries = []
    for idx, filename in enumerate(raw_files):
        src_path = _resolve_create_source(project, pack, filename)
        checksum = sha256_file(src_path)
        entries.append(dict(raw=filename, path=src_path, sha256=checksum,
                            asset=_resolve_source_asset(spec, filename, checksum, idx)))
    roles = ([] if not entries else
             spec.get('source_roles', ['参考范围见正文。']) if len(entries) == 1 else
             spec.get('source_roles', []))
    if len(roles) != len(entries) or not all(isinstance(r, str) and r.strip() for r in roles):
        raise ValueError('多参考图须按 source_files 顺序提供 source_roles')
    return dict(
        target=target, output_path=destination.relative_to(project).as_posix(), destination=destination,
        output_kind=output_kind,
        canvas_file=resolve_canvas_file(canvas), project_id=project_id, canvas_id=canvas_id, canvas_url=canvas_url, canvas_title=canvas_title,
        request_sha256=hashlib.sha256(raw).hexdigest(), spec=spec,
        source_entries=entries, source_roles=roles, prompt=prompt, settings=settings,
    )


def _match_source_node(entry, idx, spec, known_sha_map, canvas_nodes):
    sn = spec.get('source_node_ids')
    cand = None
    if isinstance(sn, list) and idx < len(sn) and isinstance(sn[idx], str):
        cand = sn[idx]
    elif isinstance(sn, dict):
        cand = sn.get(entry['sha256']) or sn.get(entry['raw']) or sn.get(str(entry['path']))
        if not cand:
            cand = next((k for k, v in sn.items() if v == entry['sha256']), None)
    if not cand:
        cand = known_sha_map.get(entry['sha256'])
    if cand and cand in canvas_nodes:
        node_type = canvas_nodes[cand].get('type')
        if node_type in (None, 'remote-imageNode', 'remote-imageGenerationNode'):
            return cand
    return None


def run_create(ui, project, plan, receipt, save, *, recovered_node=None):
    if not receipt.get('image_submission'):
        canvas_nodes = {n['id']: n for n in ui.workspace.read_canvas().get('nodes', [])
                        if isinstance(n, dict) and n.get('id')}
        known_sha = _project_receipt_sources(project, plan['canvas_id'], receipt)
        sources = {}
        for idx, entry in enumerate(plan['source_entries']):
            src_id = _match_source_node(entry, idx, plan['spec'], known_sha, canvas_nodes)
            if not src_id or src_id in sources:
                x, y = viewport_empty_point(ui)
                src_id = ui.upload_source(entry['path'], x, y)
                ui.rename(src_id, entry['path'].stem)
                receipt.setdefault('uploaded_sources', {})[entry['sha256']] = src_id
                save()
            if entry['asset']:
                ast, kind = entry['asset']
                ui.ensure_asset_card(project, ast, kind, src_id, entry['sha256'], receipt, save)
            sources[src_id] = entry['sha256']

        def pick_card_point():
            if sources:
                try:
                    return new_card_point(ui, list(sources)[-1])
                except (ValueError, ImageUIError, AttributeError, TypeError):
                    pass
            return viewport_empty_point(ui)

        node = _resume_locked_node(ui, project, plan['canvas_id'], receipt, save, pick_card_point, recovered_node)
        ui.rename(node, plan['destination'].stem)
        parts = [plan['prompt']]
        for i, (source, role) in enumerate(zip(sources, plan['source_roles']), 1):
            ui.connect(source, node)
            parts.append(dict(index=i, source_id=source, text=role))
        _write_configure_submit(ui, node, parts, plan['settings'], sources, receipt, save)
    _finalize_image_output(ui, project, receipt, save, plan['destination'], output_kind=plan['output_kind'])


def create_cli(argv, *, host_browser=None):
    parser = argparse.ArgumentParser(description='首次在红帧生新图；未传 --apply 时仅做本地预检')
    for name in ('project', 'request', 'receipt'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--output', type=Path, help='项目内目标成图路径')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--recover-node', help='已在原画布核实归属的新节点，仅用于上次建卡未知')
    args = parser.parse_args(argv)
    project = args.project.resolve(strict=True)
    request, receipt_path = [project_path(project, arg) for arg in (args.request, args.receipt)]
    if receipt_path == request or receipt_path.suffix != '.json':
        raise ValueError('请提供独立的候选回执 JSON 路径')
    plan = create_plan(project, request, args.output)
    ownership = _request_ownership(project, plan)
    if not args.apply:
        receipt_path = _owned_receipt(project, ownership, receipt_path)
        if receipt_path.exists():
            recorded = _existing_create_receipt(receipt_path, plan)
            plan["output_path"] = recorded.get("output_path", plan["output_path"])
        return dict(ok=True, mode='preflight', target=plan['target'], output_path=plan['output_path'],
                    canvas_title=plan['canvas_title'],
                    source_count=len(plan['source_entries']), settings=plan['settings'])
    with _locked_receipt(project, ownership, receipt_path) as receipt_path:
        if sha256_file(request) != plan['request_sha256']:
            raise ValueError('单图请求文件字节已变化')
        receipt = _existing_create_receipt(receipt_path, plan)
        plan['destination'] = project_path(project, receipt.get('output_path', plan['output_path']))
        _bind_receipt(project, ownership, receipt_path, receipt)
        if image_resume_step(project, receipt) != 'review_local_file':
            if host_browser is None:
                sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
                from headless_edge import task_browser as host_browser
            with image_browser_session(host_browser, project_id=plan['project_id'], canvas_url=plan['canvas_url'],
                                       canvas_file=plan.get('canvas_file')) as ui:
                receipt['canvas_title'] = ui.ensure_canvas_title(plan['canvas_title'])
                run_create(ui, project, plan, receipt, lambda: write_json(receipt_path, receipt),
                           recovered_node=args.recover_node)
        return dict(ok=True, mode='apply', target=receipt['target'], receipt=str(receipt_path),
                    file=receipt['file'], next_step='review_local_file')


def _existing_create_receipt(path, plan):
    if not path.exists():
        return dict(target=plan['target'], request_sha256=plan['request_sha256'],
                    output_kind=plan['output_kind'], output_path=plan['output_path'],
                    mode='create', canvas_title=plan['canvas_title'])
    receipt = read_json(path)
    if (receipt.get('mode') != 'create' or receipt.get('target') != plan['target']
            or receipt.get('request_sha256') != plan['request_sha256']):
        raise ValueError('该回执已属于其他请求；请使用独立的回执路径')
    receipt.setdefault('output_path', (receipt.get('file') or {}).get('path', plan['output_path']))
    return receipt


def main(argv=None, *, host_browser=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['prepare-request']:
        return prepare_request(argv[1:])
    if argv[:1] == ['create']:
        return create_cli(argv[1:], host_browser=host_browser)
    parser = argparse.ArgumentParser(description='核对单图返修；--apply 沿原画布运行一张并保存候选')
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--previous', required=True, type=Path, help='上一版单图红帧回执')
    parser.add_argument('--request', required=True, type=Path, help='本轮单图制作请求')
    parser.add_argument('--receipt', required=True, type=Path, help='本轮单图候选的独立回执')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--recover-node', help='已在原画布核实归属的新节点，仅用于上次建卡未知')
    parser.add_argument('--actor-id')
    parser.add_argument('--task-id')
    parser.add_argument('--context-id')
    args = parser.parse_args(argv)
    project = args.project.resolve(strict=True)
    request, prior, path = [project_path(project, arg) for arg in (args.request, args.previous, args.receipt)]
    if len({request, prior, path}) != 3 or path.suffix != '.json':
        raise ValueError('请提供独立的候选回执 JSON 路径')
    plan = revision_plan(project, prior, request)
    binding = {key: plan[key] for key in ('target', 'request_sha256', 'original_node', 'sources', 'settings')}
    ownership = _request_ownership(project, plan)
    if not args.apply:
        path = _owned_receipt(project, ownership, path)
        receipt = existing_receipt(path, plan, binding)
        return dict(target=plan['target'], sources=plan['sources'], settings=plan['settings'],
                    request_sha256=plan['request_sha256'], next_step=image_resume_step(project, receipt),
                    submits=0)
    with _locked_receipt(project, ownership, path) as path:
        if sha256_file(request) != plan['request_sha256']:
            raise ValueError('单图请求文件字节已变化')
        receipt = existing_receipt(path, plan, binding)
        if image_resume_step(project, receipt) != 'review_local_file':
            if not receipt.get('image_submission'):
                if not args.actor_id or not args.task_id:
                    raise ValueError('首次提交须沿用本轮 prepare 的 actor-id 和 task-id')
                check_preparation(project, request, plan, args.actor_id, args.task_id, args.context_id)
            _bind_receipt(project, ownership, path, receipt)
            if host_browser is None:
                sys.path.insert(0, str(Path.home() / '.local/share/codex-headless-browser'))
                from headless_edge import task_browser as host_browser
            with image_browser_session(host_browser, project_id=plan['project_id'], canvas_url=plan['canvas_url'],
                                       canvas_file=plan.get('canvas_file')) as ui:
                kickoff_canvas = (load_kickoff(project) or {}).get('canvas') or {}
                if kickoff_canvas.get('canvas_title') and hasattr(ui, 'ensure_canvas_title'):
                    receipt['canvas_title'] = ui.ensure_canvas_title(
                        parse_canvas_title(kickoff_canvas['canvas_title'])['canvas_title']
                    )
                run_revision(ui, project, plan, receipt, lambda: write_json(path, receipt),
                             path.with_name(path.stem + '_候选.png'), recovered_node=args.recover_node)
        _bind_receipt(project, ownership, path, receipt)
        return dict(target=receipt['target'], receipt=str(path), file=receipt['file'], next_step='review_local_file')


if __name__ == '__main__':
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except (OSError, ValueError, KeyError, RuntimeError, ImportError) as exc:
        sys.exit(str(exc))
