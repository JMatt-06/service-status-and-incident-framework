import time
import urllib.error
import urllib.request
from typing import ClassVar

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone


class Service(models.Model):
    class Status(models.TextChoices):
        OPERATIONAL = "operational", "Operational"
        DEGRADED = "degraded", "Degraded"
        UNAVAILABLE = "unavailable", "Unavailable"

    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True)
    description = models.TextField(blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="owned_services",
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.OPERATIONAL
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        status_is_saved = update_fields is None or "status" in update_fields
        with transaction.atomic():
            previous_status = None
            if self.pk is not None and status_is_saved:
                previous_status = (
                    type(self)
                    .objects.filter(pk=self.pk)
                    .values_list("status", flat=True)
                    .first()
                )
            super().save(*args, **kwargs)
            if (
                previous_status is not None
                and previous_status != self.status
                and self.status in (self.Status.DEGRADED, self.Status.UNAVAILABLE)
            ):
                subscriber_ids = Subscription.objects.filter(
                    service_id=self.pk
                ).values_list("user_id", flat=True)
                ServiceNotification.objects.bulk_create(
                    [
                        ServiceNotification(
                            user_id=user_id,
                            service_id=self.pk,
                            status=self.status,
                        )
                        for user_id in subscriber_ids
                    ]
                )

    def update_status_from_health_check(self, result):
        if result.succeeded:
            self.status = self.Status.OPERATIONAL
            active_health_check_incidents = self.incidents.filter(
                detection_source=Incident.DetectionSource.HEALTH_CHECK,
                health_check=self.health_check,
                status__in=[
                    Incident.Status.OPEN,
                    Incident.Status.INVESTIGATING,
                ],
            )
            for incident in active_health_check_incidents:
                if incident.status == Incident.Status.OPEN:
                    incident.transition_to(Incident.Status.INVESTIGATING)
                    incident.save(update_fields=["status"])
                incident.transition_to(Incident.Status.RESOLVED)
                incident.save(update_fields=["status", "resolved_at"])
        else:
            consecutive_failures = 0
            for previous_result in self.health_check.results.all():
                if previous_result.pk == result.pk:
                    continue
                if previous_result.succeeded:
                    break
                consecutive_failures += 1
            consecutive_failures += 1
            self.status = (
                self.Status.UNAVAILABLE
                if consecutive_failures >= self.health_check.failure_threshold
                else self.Status.DEGRADED
            )
            active_incident_exists = (
                self.incidents.filter(
                    detection_source=Incident.DetectionSource.HEALTH_CHECK,
                    health_check=self.health_check,
                )
                .exclude(
                    status__in=[
                        Incident.Status.RESOLVED,
                        Incident.Status.CLOSED,
                    ]
                )
                .exists()
            )
            if not active_incident_exists:
                incident = Incident.objects.create(
                    title=f"{self.name} health check failed",
                    description=(
                        "This incident was created automatically after a health "
                        f"check failed for {self.name}. "
                        f"Error: {result.error_message or 'Health check failed'}"
                    ),
                    status=Incident.Status.OPEN,
                    created_by=self.owner,
                    detection_source=Incident.DetectionSource.HEALTH_CHECK,
                    health_check=self.health_check,
                )
                incident.affected_services.add(self)
        self.save(update_fields=["status", "updated_at"])


class HealthCheck(models.Model):
    service = models.OneToOneField(
        Service, on_delete=models.CASCADE, related_name="health_check"
    )
    url = models.URLField()
    interval_seconds = models.PositiveIntegerField(default=300)
    timeout_seconds = models.PositiveIntegerField(default=10)
    failure_threshold = models.PositiveIntegerField(default=3)
    enabled = models.BooleanField(default=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    run_lock_expires_at = models.DateTimeField(null=True, blank=True, editable=False)

    def __str__(self):
        return f"Health check for {self.service}"

    def run(self):
        started_at = time.monotonic()
        succeeded = False
        response_time_ms = None
        error_message = ""
        try:
            with urllib.request.urlopen(
                self.url, timeout=self.timeout_seconds
            ) as response:
                response_time_ms = round((time.monotonic() - started_at) * 1000)
                succeeded = 200 <= response.status < 400
                if not succeeded:
                    error_message = f"HTTP {response.status}"
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            response_time_ms = round((time.monotonic() - started_at) * 1000)
            error_message = str(error)

        result = HealthCheckResult.objects.create(
            health_check=self,
            succeeded=succeeded,
            response_time_ms=response_time_ms,
            error_message=error_message,
        )
        self.last_run_at = result.checked_at
        self.save(update_fields=["last_run_at"])
        self.service.update_status_from_health_check(result)
        return result


class HealthCheckResult(models.Model):
    health_check = models.ForeignKey(
        HealthCheck, on_delete=models.CASCADE, related_name="results"
    )
    succeeded = models.BooleanField()
    response_time_ms = models.PositiveIntegerField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    checked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["-checked_at"]


class Incident(models.Model):
    class DetectionSource(models.TextChoices):
        MANUAL = "manual", "Manual"
        HEALTH_CHECK = "health_check", "Health check"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        INVESTIGATING = "investigating", "Investigating"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    STATUS_TRANSITIONS: ClassVar[dict[str, tuple[str, ...]]] = {
        Status.OPEN: (Status.INVESTIGATING,),
        Status.INVESTIGATING: (Status.RESOLVED,),
        Status.RESOLVED: (Status.CLOSED,),
        Status.CLOSED: (),
    }

    title = models.CharField(max_length=200)
    description = models.TextField()
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.OPEN
    )
    post_mortem_summary = models.TextField(blank=True)
    detection_source = models.CharField(
        max_length=20,
        choices=DetectionSource.choices,
        default=DetectionSource.MANUAL,
    )
    health_check = models.ForeignKey(
        "HealthCheck",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="incidents",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_incidents",
    )
    affected_services = models.ManyToManyField(Service, related_name="incidents")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    def transition_to(self, new_status):
        if new_status not in self.Status.values:
            raise ValidationError({"status": "Invalid incident status."})
        if new_status == self.status:
            return
        if new_status not in self.STATUS_TRANSITIONS.get(self.status, ()):
            raise ValidationError(
                {
                    "status": (
                        f"Incidents cannot move directly from "
                        f"{self.get_status_display()} to "
                        f"{self.Status(new_status).label}."
                    )
                }
            )
        if new_status == self.Status.CLOSED and not self.post_mortem_summary.strip():
            raise ValidationError(
                {
                    "post_mortem_summary": (
                        "A post-mortem summary is required to close an incident."
                    )
                }
            )
        self.status = new_status
        if new_status == self.Status.RESOLVED:
            self.resolved_at = timezone.now()
        elif new_status == self.Status.CLOSED:
            self.closed_at = timezone.now()

    def clean(self):
        if self.pk:
            previous_status = type(self).objects.only("status").get(pk=self.pk).status
            if previous_status != self.status:
                previous_status_label = self.Status(previous_status).label
                next_status_label = self.Status(self.status).label
                if self.status not in self.STATUS_TRANSITIONS.get(previous_status, ()):
                    raise ValidationError(
                        {
                            "status": (
                                "Incidents cannot move directly from "
                                f"{previous_status_label} to {next_status_label}."
                            )
                        }
                    )
        if self.status == self.Status.CLOSED and not self.post_mortem_summary.strip():
            raise ValidationError(
                {
                    "post_mortem_summary": "A post-mortem summary is required to close an incident."
                }
            )

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            update_fields.add("updated_at")
            kwargs["update_fields"] = update_fields

        if self.pk:
            previous = type(self).objects.only("status").filter(pk=self.pk).first()
            if previous is not None and previous.status != self.status:
                new_status = self.status
                self.status = previous.status
                self.transition_to(new_status)
                if kwargs.get("update_fields") is not None:
                    kwargs["update_fields"].update(
                        {"status", "resolved_at", "closed_at"}
                    )
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title


class Subscription(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscriptions"
    )
    service = models.ForeignKey(
        Service, on_delete=models.CASCADE, related_name="subscriptions"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar[list[models.UniqueConstraint]] = [
            models.UniqueConstraint(
                fields=["user", "service"], name="unique_user_service_subscription"
            )
        ]


class ServiceNotification(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="service_notifications",
    )
    service = models.ForeignKey(
        Service, on_delete=models.CASCADE, related_name="notifications"
    )
    status = models.CharField(max_length=20, choices=Service.Status.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["-created_at"]
