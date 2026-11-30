import logging
import os
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections
from django.db.models import Q
from django.utils import timezone

from .models import HealthCheck

logger = logging.getLogger(__name__)
_scheduler_thread = None
_scheduler_lock = threading.Lock()


def run_due_health_checks():
    now = timezone.now()
    health_checks = HealthCheck.objects.filter(enabled=True).select_related(
        "service"
    )
    results = []
    for health_check in health_checks:
        if (
            health_check.last_run_at is not None
            and health_check.last_run_at
            + timedelta(seconds=health_check.interval_seconds)
            > now
        ):
            continue

        lock_expires_at = now + timedelta(
            seconds=health_check.timeout_seconds + 60
        )
        claim = HealthCheck.objects.filter(pk=health_check.pk, enabled=True)
        if health_check.last_run_at is None:
            claim = claim.filter(last_run_at__isnull=True)
        else:
            claim = claim.filter(last_run_at=health_check.last_run_at)
        claim = claim.filter(
            Q(run_lock_expires_at__isnull=True)
            | Q(run_lock_expires_at__lte=now)
        )
        if not claim.update(run_lock_expires_at=lock_expires_at):
            continue

        try:
            results.append((health_check, health_check.run()))
        finally:
            HealthCheck.objects.filter(
                pk=health_check.pk,
                run_lock_expires_at=lock_expires_at,
            ).update(run_lock_expires_at=None)
    return results


def _run_scheduler():
    poll_interval = getattr(settings, "HEALTH_CHECK_POLL_INTERVAL", 30)
    if poll_interval < 1:
        raise ValueError("HEALTH_CHECK_POLL_INTERVAL must be at least 1 second.")

    while True:
        close_old_connections()
        try:
            for health_check, result in run_due_health_checks():
                if result.succeeded:
                    logger.info("Health check passed: %s", health_check.service.name)
                else:
                    logger.warning(
                        "Health check failed: %s: %s",
                        health_check.service.name,
                        result.error_message,
                    )
        finally:
            close_old_connections()
        time.sleep(poll_interval)


def _should_start_scheduler():
    if "pytest" in sys.modules:
        return False
    if "runserver" in sys.argv:
        return (
            "--noreload" in sys.argv or os.environ.get("RUN_MAIN") == "true"
        )
    return Path(sys.argv[0]).name not in {"manage.py", "django-admin"}


def start_health_check_scheduler():
    global _scheduler_thread
    if not _should_start_scheduler():
        return

    with _scheduler_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return
        _scheduler_thread = threading.Thread(
            target=_run_scheduler,
            name="health-check-scheduler",
            daemon=True,
        )
        _scheduler_thread.start()
