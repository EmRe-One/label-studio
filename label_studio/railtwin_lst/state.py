"""Thread-safe workspace state and bidirectional JSONL <-> Label Studio synchronization."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image

from urllib.parse import quote

from contract import Target
from lst_ls_bridge import label_config_xml, ls_result_to_row_update, row_to_ls_result, row_to_task_data
from lst_runs import dataset_readiness, default_model_dir
from lst_schema import (
    NEW_TARGETS,
    SPLITS,
    TASKS,
    schema_payload,
    source_keys,
    workspace_manifests,
)
from studio_data import (
    annotations,
    digest,
    example_pdf,
    import_examples,
    inside,
    load,
    map_box,
    mark,
    materialize_crops,
    native_training_request,
    page_count,
    page_size,
    pending_crop_count,
    recrop,
    render,
    save,
    store_crop,
)

from railtwin_lst.middleware import ensure_local_user

logger = logging.getLogger(__name__)

TRAINING_DIR = Path(__file__).resolve().parents[3]
_SYNC_LOCAL = threading.local()
PDF_EDITOR_MAX_SIDE = 2800


def _manifest_token(path: Path) -> str:
    norm = os.path.normcase(str(path.resolve()))
    return hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]


def _project_tag(token: str, task: str) -> str:
    return f'railtwin_manifest:{token}:{task}'


def _parse_project_tag(description: str | None) -> tuple[str, str] | None:
    if not description:
        return None
    for line in description.splitlines():
        line = line.strip()
        if line.startswith('railtwin_manifest:'):
            parts = line.split(':')
            if len(parts) == 3:
                return parts[1], parts[2]
    return None


def _scaled_render_dims(pw: float, ph: float, max_side: int = PDF_EDITOR_MAX_SIDE, is_pdf: bool = True) -> tuple[int, int]:
    max_dim = max(float(pw), float(ph), 1.0)
    scale = min(8.0, max_side / max_dim) if is_pdf else min(1.0, max_side / max_dim)
    return max(1, round(pw * scale)), max(1, round(ph * scale))


def _resolve_image_original(dataset_root: Path, item: dict[str, Any]) -> tuple[Path, str, int, list[float] | None] | None:
    origin = item.get('original')
    if origin and origin.get('file'):
        try:
            orig_path = inside(dataset_root, origin['file'])
            if orig_path.is_file():
                sha = str(origin.get('sha256') or orig_path.stem)
                return orig_path, sha, int(origin.get('page', 0)), origin.get('rect')
        except Exception:
            pass
    source_meta = item.get('source')
    if source_meta and source_meta.get('sha256'):
        try:
            cand = inside(dataset_root, f"originals/{source_meta['sha256']}.pdf")
            if cand.is_file():
                return cand, str(source_meta['sha256']), int(source_meta.get('page', 0)), source_meta.get('rect')
        except Exception:
            pass
    return None


def _build_page_meta(dataset_root: Path, row: dict[str, Any], token: str) -> list[dict[str, Any]]:
    meta_list: list[dict[str, Any]] = []
    for item in row.get('images', []):
        resolved = _resolve_image_original(dataset_root, item)
        if not resolved:
            meta_list.append({'use_original': False})
            continue
        orig_path, sha, page, rect = resolved
        try:
            pw, ph = page_size(orig_path, page)
        except Exception:
            meta_list.append({'use_original': False})
            continue
        if not rect or len(rect) != 4:
            crop_rect = [0.0, 0.0, float(pw), float(ph)]
        else:
            crop_rect = [
                max(0.0, min(float(pw), float(rect[0]))),
                max(0.0, min(float(ph), float(rect[1]))),
                max(0.0, min(float(pw), float(rect[2]))),
                max(0.0, min(float(ph), float(rect[3]))),
            ]
            if crop_rect[2] <= crop_rect[0] or crop_rect[3] <= crop_rect[1]:
                crop_rect = [0.0, 0.0, float(pw), float(ph)]
        is_pdf = orig_path.suffix.lower() == '.pdf'
        rdims = _scaled_render_dims(pw, ph, PDF_EDITOR_MAX_SIDE, is_pdf=is_pdf)
        base_url = f"/lst/api/pdf-page/{quote(token, safe='')}/{quote(sha, safe='')}/{int(page)}/"
        meta_list.append(
            {
                'use_original': True,
                'is_pdf': is_pdf,
                'sha256': sha,
                'page': int(page),
                'page_size': [float(pw), float(ph)],
                'rect': crop_rect,
                'render_dims': [int(rdims[0]), int(rdims[1])],
                'url': f'{base_url}?max_side={PDF_EDITOR_MAX_SIDE}',
                'detail_url': base_url,
            }
        )
    return meta_list


def _image_dimensions(dataset_root: Path, row: dict[str, Any]) -> list[tuple[int, int]]:
    dims: list[tuple[int, int]] = []
    for item in row.get('images', []):
        try:
            path = inside(dataset_root, item['file'])
            with Image.open(path) as img:
                dims.append((int(img.width), int(img.height)))
        except Exception:
            dims.append((1000, 1000))
    return dims


class WorkspaceManager:
    """Single-process controller keeping the active RailTwin JSONL manifest and Label Studio DB in lockstep."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.workspace_dir: Path = self._detect_workspace()
        self.manifest_path: Path = self._detect_manifest()
        self.runs_dir: Path = self._detect_runs_dir()
        self.helper_path: Path | None = self._detect_helper()
        self.catalog: list[dict[str, Any]] = self._load_catalog()
        self.rows: list[dict[str, Any]] = []
        self.revision: str = ''
        self.project_ids: dict[str, int] = {}
        self.task_id_by_example: dict[str, int] = {}
        self.example_id_by_task: dict[int, str] = {}
        self.tokens: dict[str, Path] = {}
        self.staged_sources: dict[str, Path] = {}
        self.last_sync_at: float = 0.0
        self.last_sync_error: str | None = None
        self._initialized: bool = False

    def _detect_workspace(self) -> Path:
        env = os.environ.get('RAILTWIN_WORKSPACE')
        if env:
            p = Path(env).resolve()
            if p.is_dir():
                return p
        return TRAINING_DIR

    def _detect_manifest(self) -> Path:
        env = os.environ.get('RAILTWIN_MANIFEST')
        if env:
            return Path(env).resolve()
        try:
            candidates = workspace_manifests(self.workspace_dir)
            if candidates:
                return candidates[0].resolve()
        except Exception:
            pass
        default = TRAINING_DIR / 'data/starter/pilot.jsonl'
        return default.resolve() if default.is_file() else (TRAINING_DIR / 'data/studio/examples.jsonl').resolve()

    def _detect_runs_dir(self) -> Path:
        env = os.environ.get('RAILTWIN_RUNS_DIR')
        if env:
            return Path(env).resolve()
        if self.workspace_dir != TRAINING_DIR:
            return (self.workspace_dir / 'runs').resolve()
        return (TRAINING_DIR / 'runs').resolve()

    def _detect_helper(self) -> Path | None:
        env = os.environ.get('RAILTWIN_HELPER')
        if env and Path(env).is_file():
            return Path(env).resolve()
        exe = 'railtwin.exe' if os.name == 'nt' else 'railtwin'
        for profile in ('debug', 'release'):
            candidate = TRAINING_DIR.parent / 'target' / profile / exe
            if candidate.is_file():
                return candidate.resolve()
        return None

    def _load_catalog(self) -> list[dict[str, Any]]:
        cat_file = os.environ.get('RAILTWIN_CATALOG_FILE')
        if cat_file and Path(cat_file).is_file():
            try:
                data = json.loads(Path(cat_file).read_text(encoding='utf-8'))
                if isinstance(data, list):
                    return data
            except Exception as exc:
                logger.warning('Could not read RAILTWIN_CATALOG_FILE: %s', exc)
        if self.helper_path and self.helper_path.is_file():
            try:
                return native_training_request(self.helper_path, '--training-catalog-json').get('entries', [])
            except Exception as exc:
                logger.info('Catalog fetch from native helper skipped: %s', exc)
        return []

    def reload_catalog(self) -> list[dict[str, Any]]:
        with self._lock:
            self.catalog = self._load_catalog()
            return self.catalog

    def discover_manifests(self) -> list[dict[str, Any]]:
        found: list[Path] = []
        seen: set[str] = set()

        def add(p: Path) -> None:
            try:
                rp = p.resolve()
            except OSError:
                return
            key = os.path.normcase(str(rp))
            if key not in seen and not rp.name.startswith('.'):
                seen.add(key)
                found.append(rp)

        add(self.manifest_path)
        roots = [self.workspace_dir, TRAINING_DIR / 'data', TRAINING_DIR / 'custom-training']
        for root in roots:
            if not root.is_dir():
                continue
            for p in sorted(root.glob('*.jsonl')):
                add(p)
            for p in sorted(root.glob('*/*.jsonl')):
                add(p)

        result = []
        for p in found:
            count = 0
            if p.is_file():
                try:
                    count = sum(1 for line in p.read_text(encoding='utf-8').splitlines() if line.strip())
                except OSError:
                    count = 0
            try:
                rel = str(p.relative_to(TRAINING_DIR.parent))
            except ValueError:
                rel = str(p)
            result.append(
                {
                    'path': str(p),
                    'name': p.name,
                    'display': rel,
                    'exists': p.is_file(),
                    'count': count,
                    'active': os.path.normcase(str(p)) == os.path.normcase(str(self.manifest_path)),
                }
            )
        return result

    def ensure_initialized(self) -> None:
        with self._lock:
            if not self._initialized:
                self.sync_manifest_to_label_studio(force=True)
                self._initialized = True

    def dataset_token(self) -> str:
        token = _manifest_token(self.manifest_path)
        self.tokens[token] = self.manifest_path.parent
        return token

    def resolve_media_path(self, token: str, relpath: str) -> Path:
        root = self.tokens.get(token)
        if root is None:
            if token == self.dataset_token():
                root = self.manifest_path.parent
            else:
                raise ValueError('Unbekanntes Datensatz-Token.')
        return inside(root, relpath)

    def resolve_original_file(self, token: str, sha256: str) -> tuple[Path, Path]:
        """Resolve an original PDF/image file by dataset token and sha256. Returns (file_path, dataset_root)."""
        root = self.tokens.get(token)
        if root is None:
            if token == self.dataset_token():
                root = self.manifest_path.parent
            else:
                raise ValueError('Unbekanntes Datensatz-Token.')
        clean_sha = re.sub(r'[^0-9a-fA-F]', '', str(sha256))
        if not clean_sha:
            raise ValueError('Ungültiger Datei-Hash.')
        pdf_cand = inside(root, f'originals/{clean_sha}.pdf')
        if pdf_cand.is_file():
            return pdf_cand, root
        orig_dir = inside(root, 'originals')
        if orig_dir.is_dir():
            for cand in orig_dir.glob(f'{clean_sha}.*'):
                if cand.is_file():
                    return inside(root, f'originals/{cand.name}'), root
        raise FileNotFoundError(f'Originaldatei {clean_sha[:12]} nicht gefunden.')

    def materialize_pending_crops(self, *, include_drafts: bool = True) -> int:
        """Cut crisp PNG training crops from Original PDFs for all modified/missing Trainingsausschnitte."""
        with self._lock:
            self.ensure_initialized()
            cut_count, new_rev = materialize_crops(self.manifest_path, include_drafts=include_drafts)
            if cut_count > 0:
                self._reload_manifest_from_disk()
                if new_rev:
                    self.revision = new_rev
            return cut_count

    def _reload_manifest_from_disk(self) -> None:
        self.rows, self.revision = load(self.manifest_path)

    def _ensure_projects(self, user) -> dict[str, Any]:
        from projects.models import Project

        token = self.dataset_token()
        stem = self.manifest_path.stem
        org = user.active_organization
        titles = {
            'plan': f'RailTwin · {stem} · Plan (LST-Objekte & Signale)',
            'table': f'RailTwin · {stem} · Tabelle (Signaltabellen)',
            'qa': f'RailTwin · {stem} · Frage & Antwort',
        }
        projects: dict[str, Any] = {}
        for task_type, title in titles.items():
            tag = _project_tag(token, task_type)
            proj = Project.objects.filter(description__contains=tag).first()
            xml = label_config_xml(task_type)
            if proj is None:
                proj = Project.objects.create(
                    title=title,
                    description=f'{tag}\nManifest: {self.manifest_path}',
                    label_config=xml,
                    created_by=user,
                    organization=org,
                    show_instruction=False,
                    show_skip_button=False,
                    enable_empty_annotation=True,
                )
            else:
                changed = False
                if proj.title != title:
                    proj.title = title
                    changed = True
                if proj.label_config != xml:
                    proj.label_config = xml
                    changed = True
                if changed:
                    proj.save()
            projects[task_type] = proj
            self.project_ids[task_type] = proj.id
        return projects

    def sync_manifest_to_label_studio(self, force: bool = False) -> dict[str, Any]:
        """Load JSONL manifest from disk and synchronize Tasks + Annotations into Label Studio."""
        from tasks.models import Annotation, Task

        with self._lock:
            disk_rev = digest(self.manifest_path) if self.manifest_path.is_file() else digest(self.manifest_path) if self.manifest_path.exists() else ''
            if not force and self._initialized and disk_rev == self.revision and self.project_ids:
                return self.state_payload()

            self._reload_manifest_from_disk()
            user = ensure_local_user()
            projects = self._ensure_projects(user)
            token = self.dataset_token()
            dataset_root = self.manifest_path.parent

            rows_by_task: dict[str, list[dict[str, Any]]] = {'plan': [], 'table': [], 'qa': []}
            for row in self.rows:
                t = row.get('target', {}).get('task', 'plan')
                rows_by_task.setdefault(t, []).append(row)

            self.task_id_by_example.clear()
            self.example_id_by_task.clear()

            _SYNC_LOCAL.suppress_writeback = True
            try:
                for task_type, proj in projects.items():
                    existing_tasks: dict[str, Any] = {}
                    for task_obj in Task.objects.filter(project=proj).prefetch_related('annotations'):
                        rid = (task_obj.data or {}).get('railtwin_id')
                        if rid:
                            existing_tasks[str(rid)] = task_obj

                    wanted_ids: set[str] = set()
                    for row in rows_by_task.get(task_type, []):
                        ex_id = row['id']
                        wanted_ids.add(ex_id)
                        page_meta = _build_page_meta(dataset_root, row, token)
                        dims = _image_dimensions(dataset_root, row) if any(not pm.get('use_original') for pm in page_meta) else None
                        task_data = row_to_task_data(row, token, dims, page_meta=page_meta)
                        ls_result = row_to_ls_result(row, dims, page_meta=page_meta)

                        task_obj = existing_tasks.get(ex_id)
                        if task_obj is None:
                            task_obj = Task.objects.create(
                                project=proj,
                                data=task_data,
                                is_labeled=True,
                                total_annotations=1,
                            )
                            Annotation.objects.create(
                                task=task_obj,
                                project=proj,
                                completed_by=user,
                                result=ls_result,
                                was_cancelled=False,
                            )
                        else:
                            if task_obj.data != task_data:
                                task_obj.data = task_data
                                task_obj.save(update_fields=['data', 'updated_at'])
                            ann = task_obj.annotations.filter(was_cancelled=False).order_by('-updated_at', '-id').first()
                            if ann is None:
                                Annotation.objects.create(
                                    task=task_obj,
                                    project=proj,
                                    completed_by=user,
                                    result=ls_result,
                                    was_cancelled=False,
                                )
                            elif ann.result != ls_result:
                                ann.result = ls_result
                                ann.save(update_fields=['result', 'updated_at'])

                        self.task_id_by_example[ex_id] = task_obj.id
                        self.example_id_by_task[task_obj.id] = ex_id

                    # Remove stale tasks deleted from this manifest/task
                    stale_pks = [t.id for rid, t in existing_tasks.items() if rid not in wanted_ids]
                    if stale_pks:
                        Task.objects.filter(id__in=stale_pks).delete()
            finally:
                _SYNC_LOCAL.suppress_writeback = False

            self.last_sync_at = time.time()
            self.last_sync_error = None
            return self.state_payload()

    def _upsert_single_row_in_ls(self, row: dict[str, Any], old_task_type: str | None = None) -> int:
        from tasks.models import Annotation, Task

        user = ensure_local_user()
        projects = self._ensure_projects(user)
        task_type = row['target']['task']
        proj = projects[task_type]
        token = self.dataset_token()
        dataset_root = self.manifest_path.parent
        page_meta = _build_page_meta(dataset_root, row, token)
        dims = _image_dimensions(dataset_root, row) if any(not pm.get('use_original') for pm in page_meta) else None
        task_data = row_to_task_data(row, token, dims, page_meta=page_meta)
        ls_result = row_to_ls_result(row, dims, page_meta=page_meta)
        ex_id = row['id']

        _SYNC_LOCAL.suppress_writeback = True
        try:
            if old_task_type and old_task_type != task_type:
                old_tid = self.task_id_by_example.pop(ex_id, None)
                if old_tid:
                    self.example_id_by_task.pop(old_tid, None)
                    Task.objects.filter(id=old_tid).delete()

            tid = self.task_id_by_example.get(ex_id)
            task_obj = Task.objects.filter(id=tid, project=proj).first() if tid else None
            if task_obj is None:
                # Search by railtwin_id inside project
                for candidate in Task.objects.filter(project=proj):
                    if (candidate.data or {}).get('railtwin_id') == ex_id:
                        task_obj = candidate
                        break
            if task_obj is None:
                task_obj = Task.objects.create(
                    project=proj,
                    data=task_data,
                    is_labeled=True,
                    total_annotations=1,
                )
                Annotation.objects.create(
                    task=task_obj,
                    project=proj,
                    completed_by=user,
                    result=ls_result,
                    was_cancelled=False,
                )
            else:
                task_obj.data = task_data
                task_obj.save(update_fields=['data', 'updated_at'])
                ann = task_obj.annotations.filter(was_cancelled=False).order_by('-updated_at', '-id').first()
                if ann is None:
                    Annotation.objects.create(
                        task=task_obj,
                        project=proj,
                        completed_by=user,
                        result=ls_result,
                        was_cancelled=False,
                    )
                else:
                    ann.result = ls_result
                    ann.save(update_fields=['result', 'updated_at'])

            self.task_id_by_example[ex_id] = task_obj.id
            self.example_id_by_task[task_obj.id] = ex_id
            return task_obj.id
        finally:
            _SYNC_LOCAL.suppress_writeback = False

    def _delete_row_in_ls(self, example_id: str) -> None:
        from tasks.models import Task

        _SYNC_LOCAL.suppress_writeback = True
        try:
            tid = self.task_id_by_example.pop(example_id, None)
            if tid:
                self.example_id_by_task.pop(tid, None)
                Task.objects.filter(id=tid).delete()
        finally:
            _SYNC_LOCAL.suppress_writeback = False

    def _save_rows(self, new_rows: list[dict[str, Any]]) -> None:
        if not new_rows:
            self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
            self.manifest_path.write_bytes(b'')
            self.rows = []
            self.revision = load(self.manifest_path)[1]
            return
        self.revision = save(self.manifest_path, new_rows, self.revision)
        self.rows = new_rows

    def handle_ls_annotation_saved(self, annotation) -> None:
        """Called by Django post_save signal whenever an Annotation is created/updated in Label Studio."""
        if getattr(_SYNC_LOCAL, 'suppress_writeback', False):
            return
        if annotation.was_cancelled:
            return
        task_obj = annotation.task
        if not task_obj or not task_obj.project:
            return
        parsed = _parse_project_tag(task_obj.project.description)
        if not parsed:
            return
        token, _task_type = parsed
        with self._lock:
            if token != self.dataset_token():
                return
            ex_id = (task_obj.data or {}).get('railtwin_id')
            if not ex_id:
                return
            idx = next((i for i, r in enumerate(self.rows) if r['id'] == ex_id), None)
            if idx is None:
                return
            try:
                dataset_root = self.manifest_path.parent
                page_meta = _build_page_meta(dataset_root, self.rows[idx], token)
                updated_row = ls_result_to_row_update(
                    self.rows[idx],
                    annotation.result or [],
                    page_meta=page_meta,
                )
                new_rows = deepcopy(self.rows)
                new_rows[idx] = updated_row
                self._save_rows(new_rows)
                self.last_sync_at = time.time()
                self.last_sync_error = None
                # Keep Task.data summary & pdf_pages crop rect up-to-date
                new_page_meta = _build_page_meta(dataset_root, updated_row, token)
                dims = _image_dimensions(dataset_root, updated_row) if any(not pm.get('use_original') for pm in new_page_meta) else None
                new_data = row_to_task_data(updated_row, token, dims, page_meta=new_page_meta)
                if task_obj.data != new_data:
                    _SYNC_LOCAL.suppress_writeback = True
                    try:
                        task_obj.data = new_data
                        task_obj.save(update_fields=['data', 'updated_at'])
                    finally:
                        _SYNC_LOCAL.suppress_writeback = False
            except Exception as exc:
                self.last_sync_error = f'Synchronisierung für »{ex_id}« fehlgeschlagen: {exc}'
                logger.warning('RailTwin writeback failed for %s: %s', ex_id, exc)

    def handle_ls_annotation_deleted(self, annotation) -> None:
        if getattr(_SYNC_LOCAL, 'suppress_writeback', False):
            return
        # Deleting an annotation inside Label Studio resets target labels if no other annotation exists
        task_obj = getattr(annotation, 'task', None)
        if not task_obj or not task_obj.project:
            return
        parsed = _parse_project_tag(task_obj.project.description)
        if not parsed:
            return
        token, _ = parsed
        with self._lock:
            if token != self.dataset_token():
                return
            remaining = task_obj.annotations.filter(was_cancelled=False).order_by('-updated_at', '-id').first()
            if remaining is not None:
                self.handle_ls_annotation_saved(remaining)

    def next_example_id(self, prefix: str = 'ausschnitt') -> str:
        clean = re.sub(r'[^a-zA-Z0-9_-]+', '-', prefix.strip()).strip('-').lower() or 'beispiel'
        existing = {r['id'] for r in self.rows}
        for n in range(1, 10000):
            candidate = f'{clean}-{n:02d}'
            if candidate not in existing:
                return candidate
        return f'{clean}-{uuid4().hex[:6]}'

    def open_manifest(self, path_str: str, create: bool = False) -> dict[str, Any]:
        with self._lock:
            target = Path(path_str).expanduser()
            if not target.is_absolute():
                target = (self.workspace_dir / target).resolve()
            else:
                target = target.resolve()
            if target.suffix.lower() != '.jsonl':
                target = target.with_suffix('.jsonl')
            if create and target.exists():
                raise ValueError(f'Datei existiert bereits: {target}')
            if not create and not target.exists():
                raise ValueError(f'Datensatz nicht gefunden: {target}')
            if create:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'')
            self.manifest_path = target
            self._initialized = True
            return self.sync_manifest_to_label_studio(force=True)

    def get_example(self, example_id: str) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            row = next((r for r in self.rows if r['id'] == example_id), None)
            if row is None:
                raise KeyError(f'Beispiel »{example_id}« nicht gefunden.')
            return self._serialize_example_detail(row)

    def get_example_by_task_id(self, task_id: int) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            ex_id = self.example_id_by_task.get(task_id)
            if not ex_id:
                from tasks.models import Task

                task_obj = Task.objects.filter(id=task_id).first()
                if task_obj and task_obj.data:
                    ex_id = task_obj.data.get('railtwin_id')
            if not ex_id:
                raise KeyError(f'Task #{task_id} gehört nicht zum aktiven RailTwin-Datensatz.')
            return self.get_example(ex_id)

    def _serialize_example_detail(self, row: dict[str, Any]) -> dict[str, Any]:
        token = self.dataset_token()
        task_type = row['target']['task']
        tid = self.task_id_by_example.get(row['id'])
        pid = self.project_ids.get(task_type)
        page_meta = _build_page_meta(self.manifest_path.parent, row, token)
        images_info = []
        cat_ref = row.get('catalog_reference') or {}
        for idx, img in enumerate(row.get('images', [])):
            url = f'/lst/api/media/{token}/{img["file"].replace(chr(92), "/")}'
            origin = img.get('original')
            source_meta = img.get('source')
            pm = page_meta[idx] if idx < len(page_meta) else {'use_original': False}
            src_id = None
            origin_path = None
            origin_page = 0
            origin_rect = None
            has_original = False

            if origin and origin.get('file'):
                try:
                    origin_path = inside(self.manifest_path.parent, origin['file'])
                    if origin_path.is_file():
                        src_id = self.register_source(origin_path)
                        has_original = True
                        origin_page = int(origin.get('page', 0))
                        origin_rect = origin.get('rect')
                except Exception:
                    src_id = None
                    origin_path = None
            if src_id is None and source_meta and source_meta.get('sha256'):
                try:
                    cand = inside(self.manifest_path.parent, f"originals/{source_meta['sha256']}.pdf")
                    if cand.is_file():
                        origin_path = cand
                        src_id = self.register_source(cand)
                        has_original = True
                        origin_page = int(source_meta.get('page', 0))
                        origin_rect = source_meta.get('rect')
                except Exception:
                    src_id = None
                    origin_path = None
            if src_id is None:
                try:
                    img_path = inside(self.manifest_path.parent, img['file'])
                    if img_path.is_file():
                        origin_path = img_path
                        src_id = self.register_source(img_path)
                except Exception:
                    src_id = None
                    origin_path = None

            display_source_name = (
                cat_ref.get('edition')
                or cat_ref.get('title')
                or (row.get('group') or '')
                or (origin_path.name if origin_path else Path(img['file']).name)
            )
            images_info.append(
                {
                    'index': idx,
                    'file': img['file'],
                    'url': url,
                    'sha256': img.get('sha256'),
                    'has_original': has_original,
                    'use_original': bool(pm.get('use_original')),
                    'has_source_pdf': 'source' in img,
                    'original_is_pdf': bool(origin_path and origin_path.suffix.lower() == '.pdf'),
                    'original_filename': origin_path.name if origin_path else Path(img['file']).name,
                    'display_source_name': str(display_source_name),
                    'original_page': origin_page,
                    'original_rect': pm.get('rect') if pm.get('use_original') else origin_rect,
                    'page_size': pm.get('page_size'),
                    'pdf_page_url': pm.get('url'),
                    'detail_url': pm.get('detail_url'),
                    'crop_stale': bool(img.get('crop_stale', False)),
                    'source_id': src_id,
                }
            )
        return {
            'row': deepcopy(row),
            'task_id': tid,
            'project_id': pid,
            'ls_url': f'/projects/{pid}/data?task={tid}' if pid and tid else (f'/projects/{pid}/data' if pid else '/projects/'),
            'images_info': images_info,
            'annotation_count': len(annotations(row['target'])),
        }

    def update_example_meta(
        self,
        example_id: str,
        *,
        group: str | None = None,
        split: str | None = None,
        task: str | None = None,
        needs_review: bool | None = None,
        question: str | None = None,
        sync_group_split: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            idx = next((i for i, r in enumerate(self.rows) if r['id'] == example_id), None)
            if idx is None:
                raise KeyError(f'Beispiel »{example_id}« nicht gefunden.')
            new_rows = deepcopy(self.rows)
            row = new_rows[idx]
            old_task = row['target']['task']

            if group is not None:
                clean_group = group.strip()
                if not clean_group:
                    raise ValueError('Quellgruppe darf nicht leer sein.')
                row['group'] = clean_group
            if split is not None:
                if split not in SPLITS:
                    raise ValueError(f'Ungültige Aufteilung: {split}')
                row['split'] = split
            if needs_review is not None:
                if needs_review:
                    row['needs_review'] = True
                else:
                    row.pop('needs_review', None)
            if question is not None:
                row['question'] = question
            if task is not None and task != old_task:
                if task not in TASKS:
                    raise ValueError(f'Ungültige Aufgabe: {task}')
                row['target'] = {'task': task, **deepcopy(NEW_TARGETS[task])}

            # Enforce split consistency across all rows sharing source_keys
            target_keys = source_keys(row)
            target_split = row['split']
            conflicting = [
                i
                for i, r in enumerate(new_rows)
                if i != idx and (source_keys(r) & target_keys) and r['split'] != target_split
            ]
            synced_ids: list[str] = []
            if conflicting:
                if not sync_group_split:
                    raise ValueError(
                        f'{len(conflicting)} weitere(s) Beispiel(e) teilen dieselbe Quellgruppe/Originaldatei '
                        f'und müssen gemeinsam auf »{SPLITS[target_split]}« umgestellt werden.'
                    )
                for ci in conflicting:
                    new_rows[ci]['split'] = target_split
                    synced_ids.append(new_rows[ci]['id'])

            self._save_rows(new_rows)
            self._upsert_single_row_in_ls(new_rows[idx], old_task_type=old_task)
            for ci in conflicting:
                self._upsert_single_row_in_ls(new_rows[ci])

            detail = self._serialize_example_detail(new_rows[idx])
            detail['synced_split_ids'] = synced_ids
            return detail

    def update_example_target(
        self,
        example_id: str,
        target: dict[str, Any],
        question: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            idx = next((i for i, r in enumerate(self.rows) if r['id'] == example_id), None)
            if idx is None:
                raise KeyError(f'Beispiel »{example_id}« nicht gefunden.')
            Target.validate_python(target)
            new_rows = deepcopy(self.rows)
            old_task = new_rows[idx]['target']['task']
            new_rows[idx]['target'] = target
            if question is not None:
                new_rows[idx]['question'] = question
            self._save_rows(new_rows)
            self._upsert_single_row_in_ls(new_rows[idx], old_task_type=old_task)
            return self._serialize_example_detail(new_rows[idx])

    def delete_example(self, example_id: str) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            idx = next((i for i, r in enumerate(self.rows) if r['id'] == example_id), None)
            if idx is None:
                raise KeyError(f'Beispiel »{example_id}« nicht gefunden.')
            new_rows = deepcopy(self.rows)
            new_rows.pop(idx)
            self._save_rows(new_rows)
            self._delete_row_in_ls(example_id)
            return self.state_payload()

    def assign_last_group_to_test(self) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            if not self.rows:
                raise ValueError('Der Datensatz enthält noch keine Beispiele.')
            new_rows = deepcopy(self.rows)
            last_keys = source_keys(new_rows[-1])
            linked = [idx for idx, r in enumerate(new_rows) if source_keys(r) & last_keys]
            if len(linked) == len(new_rows):
                raise ValueError(
                    'Alle vorhandenen Beispiele stammen aus derselben Originaldatei bzw. Quellgruppe. '
                    'Bitte lade für das Testbeispiel eine zweite PDF-Datei oder ein separates Bild hoch.'
                )
            for idx in linked:
                new_rows[idx]['split'] = 'test'
            self._save_rows(new_rows)
            for idx in linked:
                self._upsert_single_row_in_ls(new_rows[idx])
            return {
                'group': new_rows[-1].get('group', ''),
                'count': len(linked),
                'moved_count': len(linked),
                'moved_ids': [new_rows[idx]['id'] for idx in linked],
                'readiness': dataset_readiness(self.rows),
                'state': self.state_payload(),
            }

    def register_source(self, path: Path) -> str:
        resolved = path.resolve()
        sid = hashlib.sha256(os.path.normcase(str(resolved)).encode('utf-8')).hexdigest()[:16]
        self.staged_sources[sid] = resolved
        return sid

    def get_source_path(self, source_id: str) -> Path:
        path = self.staged_sources.get(source_id)
        if not path or not path.is_file():
            raise FileNotFoundError('Quelldatei nicht gefunden. Bitte erneut hochladen oder auswählen.')
        return path

    def stage_upload(self, filename: str, raw_bytes: bytes) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            suffix = Path(filename).suffix.lower() or '.bin'
            allowed = {'.pdf', '.png', '.jpg', '.jpeg', '.tif', '.tiff', '.webp', '.bmp'}
            if suffix not in allowed:
                raise ValueError(f'Nicht unterstütztes Dateiformat: {suffix}')
            staging_dir = self.manifest_path.parent / '.uploads'
            staging_dir.mkdir(parents=True, exist_ok=True)
            safe_stem = re.sub(r'[^a-zA-Z0-9_.-]+', '_', Path(filename).stem).strip('._') or 'upload'
            file_hash = hashlib.sha256(raw_bytes).hexdigest()[:12]
            dest = staging_dir / f'{safe_stem}-{file_hash}{suffix}'
            if not dest.exists():
                dest.write_bytes(raw_bytes)
            sid = self.register_source(dest)
            pages = page_count(dest)
            _, size = render(dest, 0, limit=256)
            return {
                'source_id': sid,
                'filename': filename,
                'stem': Path(filename).stem,
                'pages': pages,
                'page_size': [float(size[0]), float(size[1])],
                'is_pdf': suffix == '.pdf',
            }

    def apply_snip(
        self,
        *,
        source_id: str,
        page: int,
        rect: list[float],
        mode: str = 'new',
        example_id: str | None = None,
        image_index: int = 0,
        task: str = 'plan',
        group: str | None = None,
        split: str | None = None,
        question: str = '',
    ) -> dict[str, Any]:
        """Crop a PDF/image source via studio_data.store_crop / recrop and save + sync to Label Studio."""
        with self._lock:
            self.ensure_initialized()
            src_path = self.get_source_path(source_id)
            root = self.manifest_path.parent
            item = store_crop(root, src_path, int(page), [float(v) for v in rect])

            if mode == 'new':
                if task not in TASKS:
                    raise ValueError(f'Ungültige Aufgabe: {task}')
                clean_group = (group or '').strip() or re.sub(r'-[0-9a-f]{12}$', '', src_path.stem)
                ex_id = (example_id or '').strip() or self.next_example_id(clean_group)
                if any(r['id'] == ex_id for r in self.rows):
                    ex_id = self.next_example_id(ex_id)
                # Inherit split if same source group or original PDF already exists
                new_keys = {('group', clean_group), ('file', item['sha256'].lower())}
                if 'original' in item:
                    new_keys.add(('file', item['original']['sha256'].lower()))
                inherited_split = next(
                    (r['split'] for r in self.rows if source_keys(r) & new_keys),
                    split if split in SPLITS else 'train',
                )
                row = {
                    'id': ex_id,
                    'group': clean_group,
                    'split': inherited_split,
                    'provenance': 'reviewed',
                    'question': question.strip() if task == 'qa' else '',
                    'images': [item],
                    'target': {'task': task, **deepcopy(NEW_TARGETS[task])},
                }
                if task == 'qa' and not row['question']:
                    row['question'] = 'Welche Angabe ist in diesem Ausschnitt belegt?'
                new_rows = [*deepcopy(self.rows), row]
                self._save_rows(new_rows)
                self._upsert_single_row_in_ls(row)
                return self._serialize_example_detail(row)

            if not example_id:
                raise ValueError('Beispiel-ID fehlt.')
            idx = next((i for i, r in enumerate(self.rows) if r['id'] == example_id), None)
            if idx is None:
                raise KeyError(f'Beispiel »{example_id}« nicht gefunden.')
            new_rows = deepcopy(self.rows)
            row = new_rows[idx]

            if mode == 'add_image':
                if len(row['images']) >= 4:
                    raise ValueError('Ein Beispiel darf höchstens 4 Bilder enthalten.')
                row['images'].append(item)
                self._save_rows(new_rows)
                self._upsert_single_row_in_ls(row)
                return self._serialize_example_detail(row)

            if mode == 'replace':
                if not (0 <= image_index < len(row['images'])):
                    raise ValueError('Ungültiger Bildindex.')
                old_item = row['images'][image_index]
                origin = old_item.get('original')
                has_boxes_on_img = any(
                    mark(row['target'], e)['image'] == image_index for e in annotations(row['target'])
                )
                if origin and has_boxes_on_img and int(origin.get('page', 0)) != int(page):
                    raise ValueError(
                        'Die PDF-Seite kann nicht gewechselt werden, solange auf diesem Bild bereits Labels liegen. '
                        'Bitte bleibe auf derselben Seite oder lege einen neuen Ausschnitt an.'
                    )
                if origin and origin.get('rect'):
                    old_rect = origin['rect']
                else:
                    old_path = inside(root, old_item['file'])
                    with Image.open(old_path) as im:
                        old_rect = [0, 0, im.width, im.height]
                edited = recrop(row, image_index, item, old_rect, item['original']['rect'])
                new_rows[idx] = edited
                self._save_rows(new_rows)
                self._upsert_single_row_in_ls(edited)
                return self._serialize_example_detail(edited)

            raise ValueError(f'Unbekannter Snipping-Modus: {mode}')

    def reset_image_full_page(self, example_id: str, image_index: int = 0) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            idx = next((i for i, r in enumerate(self.rows) if r['id'] == example_id), None)
            if idx is None:
                raise KeyError(f'Beispiel »{example_id}« nicht gefunden.')
            row = deepcopy(self.rows[idx])
            if not (0 <= image_index < len(row['images'])):
                raise ValueError('Ungültiger Bildindex.')
            item = row['images'][image_index]
            origin = item.get('original')
            if not origin:
                raise ValueError('Für dieses Bild ist keine separate Originaldatei hinterlegt.')
            root = self.manifest_path.parent
            path = inside(root, origin['file'])
            if digest(path) != origin['sha256']:
                raise ValueError('Die Originaldatei wurde verändert.')
            page = int(origin.get('page', 0))
            pw, ph = page_size(path, page)
            full_rect = [0.0, 0.0, round(float(pw), 2), round(float(ph), 2)]
            old_rect = origin.get('rect') or full_rect
            updated_item = deepcopy(item)
            updated_item['original']['rect'] = full_rect
            updated_item['crop_stale'] = True
            edited = recrop(row, image_index, updated_item, old_rect, full_rect)
            new_rows = deepcopy(self.rows)
            new_rows[idx] = edited
            self._save_rows(new_rows)
            self._upsert_single_row_in_ls(edited)
            return self._serialize_example_detail(edited)

    def remove_image(self, example_id: str, image_index: int) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            idx = next((i for i, r in enumerate(self.rows) if r['id'] == example_id), None)
            if idx is None:
                raise KeyError(f'Beispiel »{example_id}« nicht gefunden.')
            new_rows = deepcopy(self.rows)
            row = new_rows[idx]
            if len(row['images']) <= 1:
                raise ValueError('Das letzte Bild eines Beispiels kann nicht entfernt werden.')
            if not (0 <= image_index < len(row['images'])):
                raise ValueError('Ungültiger Bildindex.')
            t = row['target']
            if any(mark(t, e)['image'] == image_index for e in annotations(t)):
                raise ValueError(
                    'Bitte zuerst die zugehörigen Labels auf diesem Bild entfernen oder auf ein anderes Bild umlegen.'
                )
            row['images'].pop(image_index)
            for e in annotations(t):
                ev = mark(t, e)
                if ev['image'] > image_index:
                    ev['image'] -= 1
            self._save_rows(new_rows)
            self._upsert_single_row_in_ls(row)
            return self._serialize_example_detail(row)

    def import_catalog_indices(self, indices: list[int]) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            refs = [self.catalog[i] for i in indices if 0 <= i < len(self.catalog)]
            if not refs:
                raise ValueError('Bitte mindestens ein Signal aus der Wissensdatenbank auswählen.')
            rows, revision, first, errors = import_examples(self.manifest_path, self.rows, self.revision, refs)
            imported_count = 0
            drafts = 0
            if first is not None:
                self.rows, self.revision = rows, revision
                imported_count = len(rows) - first
                drafts = sum(bool(r.get('needs_review')) for r in rows[first:])
                self.sync_manifest_to_label_studio(force=True)
            return {
                'imported': imported_count,
                'drafts': drafts,
                'warnings': errors,
                'state': self.state_payload(),
            }

    def import_project_file(self, project_path: str, include_drafts: bool = False) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            if not self.helper_path or not self.helper_path.is_file():
                raise ValueError(
                    'RailTwin-Hilfsprogramm (railtwin.exe) wurde nicht gefunden. '
                    'Bitte RailTwin LST bauen oder das Studio direkt aus RailTwin LST öffnen.'
                )
            project = Path(project_path).expanduser().resolve()
            if not project.is_file():
                raise ValueError(f'Projektdatei nicht gefunden: {project}')
            group = 'projekt-' + hashlib.sha256(os.path.normcase(str(project)).encode()).hexdigest()[:24]
            payload = native_training_request(self.helper_path, '--training-project-json', project)
            refs = [ref for ref in payload.get('entries', []) if include_drafts or ref.get('verified')]
            warnings = list(payload.get('warnings', []))
            rows, revision, first, errors = import_examples(self.manifest_path, self.rows, self.revision, refs, group)
            imported_count = 0
            drafts = 0
            if first is not None:
                self.rows, self.revision = rows, revision
                imported_count = len(rows) - first
                drafts = sum(bool(r.get('needs_review')) for r in rows[first:])
                self.sync_manifest_to_label_studio(force=True)
            return {
                'imported': imported_count,
                'drafts': drafts,
                'warnings': [*warnings, *errors],
                'state': self.state_payload(),
            }

    def state_payload(self) -> dict[str, Any]:
        token = self.dataset_token()
        rows_summary = []
        for row in self.rows:
            task_type = row['target']['task']
            tid = self.task_id_by_example.get(row['id'])
            pid = self.project_ids.get(task_type)
            first_img = ''
            if row.get('images'):
                img0 = row['images'][0]
                origin0 = img0.get('original')
                if (
                    img0.get('crop_stale')
                    and origin0
                    and origin0.get('sha256')
                    and origin0.get('rect')
                    and len(origin0['rect']) == 4
                ):
                    box_s = ','.join(f'{float(v):.2f}' for v in origin0['rect'])
                    first_img = (
                        f"/lst/api/pdf-page/{quote(token, safe='')}/{quote(str(origin0['sha256']), safe='')}/"
                        f"{int(origin0.get('page', 0))}/?box={box_s}&max_side=360"
                    )
                else:
                    first_img = f'/lst/api/media/{token}/{img0["file"].replace(chr(92), "/")}'
            rows_summary.append(
                {
                    'id': row['id'],
                    'task': task_type,
                    'task_label': TASKS.get(task_type, task_type),
                    'group': row.get('group', ''),
                    'split': row.get('split', 'train'),
                    'split_label': SPLITS.get(row.get('split', 'train'), row.get('split', 'train')),
                    'provenance': row.get('provenance', 'reviewed'),
                    'needs_review': bool(row.get('needs_review', False)),
                    'image_count': len(row.get('images', [])),
                    'annotation_count': len(annotations(row['target'])),
                    'crop_stale': any(bool(im.get('crop_stale')) for im in row.get('images', [])),
                    'thumb_url': first_img,
                    'catalog_title': (row.get('catalog_reference') or {}).get('title'),
                    'question': row.get('question', ''),
                    'task_id': tid,
                    'project_id': pid,
                    'ls_url': f'/projects/{pid}/data?task={tid}' if pid and tid else (f'/projects/{pid}/data' if pid else '/projects/'),
                }
            )
        return {
            'workspace_dir': str(self.workspace_dir),
            'manifest_path': str(self.manifest_path),
            'manifest_name': self.manifest_path.name,
            'revision': self.revision,
            'runs_dir': str(self.runs_dir),
            'default_model_dir': str(default_model_dir()),
            'helper_available': bool(self.helper_path and self.helper_path.is_file()),
            'helper_path': str(self.helper_path) if self.helper_path else None,
            'catalog_count': len(self.catalog),
            'projects': dict(self.project_ids),
            'readiness': dataset_readiness(self.rows),
            'pending_crops': pending_crop_count(self.rows, self.manifest_path.parent),
            'rows': rows_summary,
            'datasets': self.discover_manifests(),
            'last_sync_at': self.last_sync_at,
            'last_sync_error': self.last_sync_error,
            'schema': schema_payload(),
        }


_MANAGER: WorkspaceManager | None = None
_MANAGER_LOCK = threading.Lock()


def get_manager() -> WorkspaceManager:
    global _MANAGER
    if _MANAGER is None:
        with _MANAGER_LOCK:
            if _MANAGER is None:
                _MANAGER = WorkspaceManager()
    return _MANAGER


def on_annotation_saved(sender, instance, **kwargs):
    try:
        get_manager().handle_ls_annotation_saved(instance)
    except Exception as exc:
        logger.debug('RailTwin annotation post_save error: %s', exc)


def on_annotation_deleted(sender, instance, **kwargs):
    try:
        get_manager().handle_ls_annotation_deleted(instance)
    except Exception as exc:
        logger.debug('RailTwin annotation post_delete error: %s', exc)
