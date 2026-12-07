"""Views and REST API endpoints for RailTwin LST Label Studio."""

from __future__ import annotations

import io
import json
import mimetypes
from pathlib import Path

from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from lst_runs import cancel_run, default_model_dir, launch, list_runs, run_detail
from studio_data import page_count, render as render_source, render_cached_page, render_pdf_detail

from railtwin_lst.state import get_manager


def _json_body(request) -> dict:
    if not request.body:
        return {}
    try:
        data = json.loads(request.body.decode('utf-8'))
        return data if isinstance(data, dict) else {}
    except ValueError as exc:
        raise ValueError('Ungültige JSON-Anfrage.') from exc


def _error(exc: Exception, status: int = 400) -> JsonResponse:
    return JsonResponse({'ok': False, 'error': str(exc)}, status=status)


# ---------------------------------------------------------------------------
# HTML Studio Pages
# ---------------------------------------------------------------------------

def studio_home(request):
    mgr = get_manager()
    mgr.ensure_initialized()
    return render(
        request,
        'railtwin_lst/hub.html',
        {
            'active_tab': 'hub',
            'page_title': 'RailTwin LST · Trainingsstudio',
        },
    )


def studio_snipping(request):
    mgr = get_manager()
    mgr.ensure_initialized()
    return render(
        request,
        'railtwin_lst/snipping.html',
        {
            'active_tab': 'snipping',
            'page_title': 'PDF / Bild Snipping · RailTwin LST',
            'initial_example_id': request.GET.get('example', ''),
            'initial_image_index': request.GET.get('image', '0'),
            'initial_mode': request.GET.get('mode', 'new'),
        },
    )


def studio_training(request):
    mgr = get_manager()
    mgr.ensure_initialized()
    return render(
        request,
        'railtwin_lst/training.html',
        {
            'active_tab': 'training',
            'page_title': 'Training & Auswertung · RailTwin LST',
        },
    )


def studio_help(request):
    mgr = get_manager()
    mgr.ensure_initialized()
    return render(
        request,
        'railtwin_lst/help.html',
        {
            'active_tab': 'help',
            'page_title': 'Anleitung & Handhabung · RailTwin LST',
        },
    )


# ---------------------------------------------------------------------------
# REST API: Workspace, Manifests, Examples & Inspector
# ---------------------------------------------------------------------------

@require_GET
def api_state(request):
    try:
        mgr = get_manager()
        mgr.ensure_initialized()
        return JsonResponse({'ok': True, **mgr.state_payload()})
    except Exception as exc:
        return _error(exc, status=500)


@csrf_exempt
@require_POST
def api_manifest_open(request):
    try:
        body = _json_body(request)
        path = (body.get('path') or '').strip()
        create = bool(body.get('create', False))
        if not path:
            raise ValueError('Bitte einen Pfad für die JSONL-Datei angeben.')
        state = get_manager().open_manifest(path, create=create)
        return JsonResponse({'ok': True, **state})
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_POST
def api_manifest_sync(request):
    try:
        state = get_manager().sync_manifest_to_label_studio(force=True)
        return JsonResponse({'ok': True, **state})
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_http_methods(['GET', 'PATCH', 'PUT', 'DELETE'])
def api_example_detail(request, example_id: str):
    mgr = get_manager()
    try:
        if request.method == 'GET':
            return JsonResponse({'ok': True, **mgr.get_example(example_id)})
        if request.method == 'DELETE':
            state = mgr.delete_example(example_id)
            return JsonResponse({'ok': True, **state})
        body = _json_body(request)
        detail = mgr.update_example_meta(
            example_id,
            group=body.get('group') if 'group' in body else None,
            split=body.get('split') if 'split' in body else None,
            task=body.get('task') if 'task' in body else None,
            needs_review=body.get('needs_review') if 'needs_review' in body else None,
            question=body.get('question') if 'question' in body else None,
            sync_group_split=bool(body.get('sync_group_split', True)),
        )
        return JsonResponse({'ok': True, **detail})
    except KeyError as exc:
        return _error(exc, status=404)
    except Exception as exc:
        return _error(exc)


@require_GET
def api_example_by_task(request, task_id: int):
    try:
        detail = get_manager().get_example_by_task_id(task_id)
        return JsonResponse({'ok': True, **detail})
    except KeyError as exc:
        return _error(exc, status=404)
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_POST
def api_example_approve(request, example_id: str):
    try:
        detail = get_manager().update_example_meta(example_id, needs_review=False)
        return JsonResponse({'ok': True, **detail})
    except KeyError as exc:
        return _error(exc, status=404)
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_POST
def api_example_target(request, example_id: str):
    try:
        body = _json_body(request)
        target = body.get('target')
        if not isinstance(target, dict):
            raise ValueError('Zielstruktur (target) fehlt.')
        question = body.get('question') if 'question' in body else None
        detail = get_manager().update_example_target(example_id, target, question=question)
        return JsonResponse({'ok': True, **detail})
    except KeyError as exc:
        return _error(exc, status=404)
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_POST
def api_example_reset_full_page(request, example_id: str):
    try:
        body = _json_body(request)
        image_index = int(body.get('image_index', 0))
        detail = get_manager().reset_image_full_page(example_id, image_index=image_index)
        return JsonResponse({'ok': True, **detail})
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_POST
def api_example_remove_image(request, example_id: str):
    try:
        body = _json_body(request)
        image_index = int(body.get('image_index', 0))
        detail = get_manager().remove_image(example_id, image_index=image_index)
        return JsonResponse({'ok': True, **detail})
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_POST
def api_assign_last_test(request):
    try:
        res = get_manager().assign_last_group_to_test()
        return JsonResponse({'ok': True, **res})
    except Exception as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# REST API: PDF/Image Upload, Vector Render & Snipping
# ---------------------------------------------------------------------------

@csrf_exempt
@require_POST
def api_upload_source(request):
    try:
        uploaded = request.FILES.get('file')
        if not uploaded:
            raise ValueError('Keine Datei hochgeladen.')
        info = get_manager().stage_upload(uploaded.name, uploaded.read())
        return JsonResponse({'ok': True, **info})
    except Exception as exc:
        return _error(exc)


@require_GET
def api_source_info(request, source_id: str):
    try:
        path = get_manager().get_source_path(source_id)
        pages = page_count(path)
        page = max(0, min(pages - 1, int(request.GET.get('page', 0))))
        _, size = render_source(path, page, limit=256)
        return JsonResponse(
            {
                'ok': True,
                'source_id': source_id,
                'filename': path.name,
                'pages': pages,
                'page': page,
                'page_size': [float(size[0]), float(size[1])],
                'is_pdf': path.suffix.lower() == '.pdf',
            }
        )
    except Exception as exc:
        return _error(exc, status=404)


@require_GET
def api_source_page_image(request, source_id: str, page: int):
    try:
        path = get_manager().get_source_path(source_id)
        max_side = max(256, min(3200, int(request.GET.get('max_side', 1800))))
        box_param = request.GET.get('box')
        if box_param and path.suffix.lower() == '.pdf':
            parts = [float(x) for x in box_param.split(',')]
            if len(parts) != 4:
                raise ValueError('box erwartet 4 Werte.')
            img, _size = render_source(path, page, parts, limit=max_side, max_pdf_scale=float('inf'))
        else:
            img, _size = render_source(path, page, limit=max_side)
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        resp = HttpResponse(buf.getvalue(), content_type='image/png')
        resp['Cache-Control'] = 'private, max-age=300'
        return resp
    except Exception as exc:
        return _error(exc, status=404)


@csrf_exempt
@require_POST
def api_snip_apply(request):
    try:
        body = _json_body(request)
        source_id = str(body.get('source_id') or '').strip()
        if not source_id:
            raise ValueError('source_id fehlt.')
        page = int(body.get('page', 0))
        rect = body.get('rect')
        if not isinstance(rect, list) or len(rect) != 4:
            raise ValueError('Ausschnitt (rect) muss 4 Koordinaten [l, t, r, b] enthalten.')
        detail = get_manager().apply_snip(
            source_id=source_id,
            page=page,
            rect=rect,
            mode=str(body.get('mode', 'new')),
            example_id=body.get('example_id'),
            image_index=int(body.get('image_index', 0)),
            task=str(body.get('task', 'plan')),
            group=body.get('group'),
            split=body.get('split'),
            question=str(body.get('question') or ''),
        )
        return JsonResponse({'ok': True, **detail})
    except Exception as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# REST API: Knowledge Base Catalog & .rtlst Project Import
# ---------------------------------------------------------------------------

@require_GET
def api_catalog_list(request):
    mgr = get_manager()
    mgr.ensure_initialized()
    if request.GET.get('reload') == '1':
        mgr.reload_catalog()
    entries = [
        {
            'index': idx,
            'id': item.get('id', ''),
            'title': item.get('title', ''),
            'edition': item.get('edition', ''),
            'page': int(item.get('page', 0)),
            'verified': bool(item.get('verified', False)),
            'enabled': bool(item.get('enabled', True)),
        }
        for idx, item in enumerate(mgr.catalog)
    ]
    return JsonResponse({'ok': True, 'entries': entries, 'count': len(entries)})


@csrf_exempt
@require_POST
def api_catalog_import(request):
    try:
        body = _json_body(request)
        indices = [int(i) for i in (body.get('indices') or [])]
        res = get_manager().import_catalog_indices(indices)
        return JsonResponse({'ok': True, **res})
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_POST
def api_project_import(request):
    try:
        body = _json_body(request)
        path = (body.get('path') or '').strip()
        if not path:
            raise ValueError('Bitte den Pfad zu einer .rtlst-Projektdatei angeben.')
        include_drafts = bool(body.get('include_drafts', False))
        res = get_manager().import_project_file(path, include_drafts=include_drafts)
        return JsonResponse({'ok': True, **res})
    except Exception as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# REST API: Dataset Media & Original-PDF Page Serving
# ---------------------------------------------------------------------------

@require_GET
def api_media(request, token: str, relpath: str):
    try:
        path = get_manager().resolve_media_path(token, relpath)
        if not path.is_file():
            return HttpResponse(status=404)
        content_type, _ = mimetypes.guess_type(str(path))
        resp = FileResponse(path.open('rb'), content_type=content_type or 'application/octet-stream')
        resp['Cache-Control'] = 'private, max-age=60'
        return resp
    except Exception as exc:
        return _error(exc, status=404)


@require_GET
def api_pdf_page(request, token: str, sha256: str, page: int):
    """Serve full Original PDF/image page (disk-cached) or a vector-sharp detail tile when ?box= is given."""
    try:
        path, root = get_manager().resolve_original_file(token, sha256)
        max_side = max(256, min(4096, int(request.GET.get('max_side', 2800))))
        box_param = request.GET.get('box')
        if box_param:
            parts = [float(x) for x in box_param.split(',')]
            if len(parts) != 4:
                raise ValueError('box erwartet 4 Werte [l, t, r, b].')
            img, _size = render_source(
                path,
                int(page),
                parts,
                limit=max_side,
                max_pdf_scale=float('inf') if path.suffix.lower() == '.pdf' else 8,
            )
            buf = io.BytesIO()
            img.save(buf, format='PNG')
            resp = HttpResponse(buf.getvalue(), content_type='image/png')
            resp['Cache-Control'] = 'private, max-age=3600'
            return resp
        cached_png = render_cached_page(root / '.pdf-page-cache', path, sha256, int(page), max_side)
        resp = FileResponse(cached_png.open('rb'), content_type='image/png')
        resp['Cache-Control'] = 'private, max-age=86400'
        return resp
    except Exception as exc:
        return _error(exc, status=404)


@csrf_exempt
@require_POST
def api_materialize_crops(request):
    try:
        mgr = get_manager()
        cut_count = mgr.materialize_pending_crops(include_drafts=True)
        return JsonResponse({'ok': True, 'cut_count': cut_count, 'state': mgr.state_payload()})
    except Exception as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# REST API: QLoRA Training & Evaluation Runs
# ---------------------------------------------------------------------------

@require_GET
def api_runs_list(request):
    mgr = get_manager()
    mgr.ensure_initialized()
    runs, busy = list_runs(mgr.runs_dir)
    state = mgr.state_payload()
    return JsonResponse(
        {
            'ok': True,
            'runs': runs,
            'busy': busy,
            'runs_dir': str(mgr.runs_dir),
            'default_model_dir': str(default_model_dir()),
            'manifest_revision': mgr.revision,
            'readiness': state['readiness'],
            'pending_crops': state.get('pending_crops', 0),
        }
    )


@require_GET
def api_run_detail(request, name: str):
    mgr = get_manager()
    mgr.ensure_initialized()
    try:
        detail = run_detail(mgr.runs_dir, name)
        # Annotate answer IDs with Label Studio links if they exist in current manifest
        ls_links = {}
        for ex_id in detail.get('answers', {}):
            tid = mgr.task_id_by_example.get(ex_id)
            row = next((r for r in mgr.rows if r['id'] == ex_id), None)
            if tid and row:
                pid = mgr.project_ids.get(row['target']['task'])
                if pid:
                    ls_links[ex_id] = f'/projects/{pid}/data?task={tid}'
        detail['ls_links'] = ls_links
        detail['matches_manifest'] = bool(detail.get('manifest_sha256') and detail.get('manifest_sha256') == mgr.revision)
        return JsonResponse({'ok': True, **detail})
    except Exception as exc:
        return _error(exc, status=404)


@csrf_exempt
@require_POST
def api_run_start(request):
    mgr = get_manager()
    mgr.ensure_initialized()
    try:
        body = _json_body(request)
        model_str = (body.get('model') or str(default_model_dir())).strip()
        raw_steps = body.get('max_steps')
        steps = None
        if raw_steps is not None and str(raw_steps).strip() != '':
            steps = int(raw_steps)
            if steps < 1:
                raise ValueError('Max. Schritte muss leer oder eine positive ganze Zahl sein.')
        readiness = mgr.state_payload()['readiness']
        if not readiness['ready']:
            raise ValueError(readiness['message'])
        # Automatically cut crisp PNG snippets from Original PDFs for all modified Trainingsausschnitte
        cut_count = mgr.materialize_pending_crops(include_drafts=False)
        name, _proc = launch(
            mgr.manifest_path,
            mgr.revision,
            Path(model_str).expanduser().resolve(),
            mgr.runs_dir,
            steps,
        )
        return JsonResponse({'ok': True, 'name': name, 'materialized_crops': cut_count})
    except Exception as exc:
        return _error(exc)


@csrf_exempt
@require_POST
def api_run_cancel(request, name: str):
    mgr = get_manager()
    mgr.ensure_initialized()
    stopped = cancel_run(mgr.runs_dir, name)
    return JsonResponse({'ok': True, 'stopped': stopped})
