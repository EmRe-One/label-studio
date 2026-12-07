"""Automatic local single-user login middleware for RailTwin LST Training Studio."""

from __future__ import annotations

import logging
import os
import time

from django.contrib.auth import login
from django.db import OperationalError, ProgrammingError
from django.utils.deprecation import MiddlewareMixin

logger = logging.getLogger(__name__)

RAILTWIN_LOCAL_EMAIL = 'railtwin@localhost'
RAILTWIN_ORG_TITLE = 'RailTwin LST'


def ensure_local_user():
    """Ensure the local RailTwin studio user and organization exist and return the user."""
    from organizations.models import Organization
    from users.models import User

    user = User.objects.filter(email=RAILTWIN_LOCAL_EMAIL).first()
    if user is None:
        user = User.objects.create_user(
            email=RAILTWIN_LOCAL_EMAIL,
            password=os.environ.get('RAILTWIN_LOCAL_PASSWORD', 'railtwin-local-studio'),
            username='railtwin',
            first_name='RailTwin',
            last_name='LST',
        )
        user.is_staff = True
        user.is_superuser = True
        user.save()

    org = Organization.objects.first()
    if org is None:
        org = Organization.create_organization(created_by=user, title=RAILTWIN_ORG_TITLE)
    if not org.has_user(user):
        org.add_user(user)
    if user.active_organization_id != org.id:
        user.active_organization = org
        user.save(update_fields=['active_organization'])
    return user


class RailTwinAutoLoginMiddleware(MiddlewareMixin):
    """Automatically authenticates local RailTwin LST studio sessions so users never hit a login wall."""

    def process_request(self, request):
        if os.environ.get('RAILTWIN_AUTO_LOGIN', '1') != '1':
            return None
        if request.path.startswith('/health') or request.path.startswith('/static/'):
            return None
        if getattr(request, 'user', None) and request.user.is_authenticated:
            if getattr(request.user, 'active_organization_id', None) is None:
                try:
                    ensure_local_user()
                except Exception:
                    pass
            if hasattr(request, 'session'):
                request.session['last_login'] = time.time()
                request.session['keep_me_logged_in'] = True
            return None
        try:
            user = ensure_local_user()
            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            if hasattr(request, 'session'):
                request.session['last_login'] = time.time()
                request.session['keep_me_logged_in'] = True
                if user.active_organization_id:
                    request.session['organization_pk'] = user.active_organization_id
        except (OperationalError, ProgrammingError):
            # Database migrations might still be running
            return None
        except Exception as exc:
            logger.warning('RailTwin auto-login skipped: %s', exc)
        return None
