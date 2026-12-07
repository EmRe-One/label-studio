"""Django AppConfig for RailTwin LST Label Studio integration."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from django.apps import AppConfig

logger = logging.getLogger(__name__)


def _ensure_training_on_path() -> Path:
    # .../training/label-studio/label_studio/railtwin_lst/apps.py -> .../training
    training_dir = Path(__file__).resolve().parents[3]
    training_str = str(training_dir)
    if training_str not in sys.path:
        sys.path.insert(0, training_str)
    return training_dir


class RailTwinLstConfig(AppConfig):
    default_auto_field = 'django.db.models.AutoField'
    name = 'railtwin_lst'
    verbose_name = 'RailTwin LST Trainingsstudio'

    def ready(self):
        _ensure_training_on_path()
        from django.db.models.signals import post_delete, post_save
        from tasks.models import Annotation

        from railtwin_lst.state import on_annotation_deleted, on_annotation_saved

        post_save.connect(
            on_annotation_saved,
            sender=Annotation,
            dispatch_uid='railtwin_lst_on_annotation_saved',
        )
        post_delete.connect(
            on_annotation_deleted,
            sender=Annotation,
            dispatch_uid='railtwin_lst_on_annotation_deleted',
        )
