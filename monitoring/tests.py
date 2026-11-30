from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    HealthCheck,
    HealthCheckResult,
    Incident,
    Service,
    ServiceNotification,
    Subscription,
)


class MonitoringModelTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="password")
        self.regular_user = User.objects.create_user(
            username="user", password="password"
        )
        self.owner.groups.add(Group.objects.get(name="Service Owners"))
        self.service = Service.objects.create(name="API", slug="api", owner=self.owner)

    def test_service_owner_can_register_service(self):
        self.client.login(username="owner", password="password")
        response = self.client.post(
            reverse("service-create"),
            {"name": "Web", "description": "Frontend"},
        )
        self.assertRedirects(response, reverse("status"))
        self.assertTrue(Service.objects.filter(slug="web", owner=self.owner).exists())
        response = self.client.post(
            reverse("service-create"),
            {"name": "Web", "description": "Frontend duplicate"},
        )
        self.assertRedirects(response, reverse("status"))
        self.assertTrue(
            Service.objects.filter(slug="web-2", owner=self.owner).exists()
        )

    def test_regular_user_cannot_register_service(self):
        self.client.login(username="user", password="password")
        response = self.client.post(
            reverse("service-create"), {"name": "Web"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Service.objects.filter(slug="web").exists())

    def test_signing_out_returns_to_sign_in_page(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("logout"))
        self.assertRedirects(response, reverse("login"))
        self.assertContains(self.client.get(reverse("login")), "Create an account")

    def test_visitor_can_create_account_and_register_service(self):
        response = self.client.post(
            reverse("account-create"),
            {
                "username": "new-owner",
                "password1": "a-strong-password-123",
                "password2": "a-strong-password-123",
                "account_type": "admin",
            },
        )
        self.assertRedirects(response, reverse("status"))
        new_owner = User.objects.get(username="new-owner")
        self.assertTrue(new_owner.groups.filter(name="Service Owners").exists())
        self.assertEqual(int(self.client.session["_auth_user_id"]), new_owner.id)

        response = self.client.post(
            reverse("service-create"),
            {"name": "Web", "description": "Frontend"},
        )
        self.assertRedirects(response, reverse("status"))
        self.assertTrue(Service.objects.filter(slug="web", owner=new_owner).exists())

    def test_account_creation_rejects_mismatched_passwords(self):
        response = self.client.post(
            reverse("account-create"),
            {
                "username": "new-user",
                "password1": "a-strong-password-123",
                "password2": "a-different-password-456",
                "account_type": "subscriber",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="new-user").exists())

    def test_visitor_can_create_subscriber_account(self):
        response = self.client.post(
            reverse("account-create"),
            {
                "username": "subscriber",
                "password1": "a-strong-password-123",
                "password2": "a-strong-password-123",
                "account_type": "subscriber",
            },
        )

        self.assertRedirects(response, reverse("status"))
        subscriber = User.objects.get(username="subscriber")
        self.assertFalse(subscriber.groups.filter(name="Service Owners").exists())
        status_response = self.client.get(reverse("status"))
        self.assertContains(status_response, "Subscriber")
        self.assertContains(status_response, "Subscribe to updates")

    def test_service_owner_can_configure_health_check(self):
        self.client.login(username="owner", password="password")
        response = self.client.post(
            reverse("health-check-configure", args=[self.service.id]),
            {
                "url": "https://api.example.com/health",
                "interval_seconds": 60,
                "timeout_seconds": 5,
                "failure_threshold": 2,
                "enabled": "on",
            },
        )
        self.assertRedirects(response, reverse("status"))
        health_check = HealthCheck.objects.get(service=self.service)
        self.assertEqual(health_check.url, "https://api.example.com/health")
        self.assertEqual(health_check.interval_seconds, 60)
        self.assertEqual(health_check.timeout_seconds, 5)
        self.assertEqual(health_check.failure_threshold, 2)
        self.assertTrue(health_check.enabled)

    def test_service_owner_cannot_configure_another_owners_health_check(self):
        other_owner = User.objects.create_user(
            username="other-owner", password="password"
        )
        other_owner.groups.add(Group.objects.get(name="Service Owners"))
        other_service = Service.objects.create(
            name="Other API", slug="other-api", owner=other_owner
        )

        self.client.login(username="owner", password="password")
        response = self.client.post(
            reverse("health-check-configure", args=[other_service.id]),
            {
                "url": "https://api.example.com/health",
                "interval_seconds": 60,
                "timeout_seconds": 5,
                "failure_threshold": 2,
                "enabled": "on",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(HealthCheck.objects.filter(service=other_service).exists())

    @patch("monitoring.models.urllib.request.urlopen")
    def test_owner_can_toggle_scheduled_health_checks_and_track_status(self, urlopen):
        response = urlopen.return_value.__enter__.return_value
        response.status = 200
        urlopen.side_effect = [
            TimeoutError("health check timed out"),
            TimeoutError("health check timed out"),
            urlopen.return_value,
        ]
        health_check = HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
            interval_seconds=1,
            failure_threshold=2,
        )
        self.client.force_login(self.owner)

        status_response = self.client.get(reverse("status"))
        self.assertContains(status_response, "Automatic scheduled checks: <strong>On</strong>")
        self.assertContains(status_response, 'aria-checked="true"')

        toggle_url = reverse("health-check-toggle", args=[self.service.id])
        toggle_response = self.client.post(toggle_url)
        self.assertRedirects(toggle_response, reverse("status"))
        health_check.refresh_from_db()
        self.assertFalse(health_check.enabled)

        call_command("run_health_checks", once=True, stdout=StringIO())
        self.assertEqual(HealthCheckResult.objects.count(), 0)
        urlopen.assert_not_called()

        toggle_response = self.client.post(toggle_url)
        self.assertRedirects(toggle_response, reverse("status"))
        health_check.refresh_from_db()
        self.assertTrue(health_check.enabled)

        for expected_status in (
            Service.Status.DEGRADED,
            Service.Status.UNAVAILABLE,
            Service.Status.OPERATIONAL,
        ):
            call_command("run_health_checks", once=True, stdout=StringIO())
            self.service.refresh_from_db()
            self.assertEqual(self.service.status, expected_status)
            health_check.refresh_from_db()
            health_check.last_run_at = timezone.now() - timedelta(seconds=2)
            health_check.save(update_fields=["last_run_at"])

        self.assertEqual(health_check.results.count(), 3)

    @patch("monitoring.models.urllib.request.urlopen")
    def test_owner_can_run_manual_check_when_scheduled_checks_are_off(self, urlopen):
        response = urlopen.return_value.__enter__.return_value
        response.status = 200
        health_check = HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
            enabled=False,
        )
        self.client.force_login(self.owner)

        status_response = self.client.get(reverse("status"))
        self.assertContains(status_response, "Run health check now")
        self.assertContains(status_response, "Automatic scheduled checks: <strong>Off</strong>")

        result = self.client.post(
            reverse("health-check-run", args=[self.service.id])
        )

        self.assertRedirects(result, reverse("status"))
        check_result = HealthCheckResult.objects.get(health_check=health_check)
        self.assertTrue(check_result.succeeded)
        health_check.refresh_from_db()
        self.assertFalse(health_check.enabled)
        self.service.refresh_from_db()
        self.assertEqual(self.service.status, Service.Status.OPERATIONAL)

    @patch("monitoring.models.urllib.request.urlopen")
    def test_status_page_and_health_history_display_check_results(self, urlopen):
        response = urlopen.return_value.__enter__.return_value
        response.status = 200
        health_check = HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
        )
        self.client.force_login(self.owner)

        call_command("run_health_checks", once=True, stdout=StringIO())

        status_response = self.client.get(reverse("status"))
        self.assertContains(status_response, "Latest check:")
        self.assertContains(
            status_response, reverse("health-history", args=[self.service.slug])
        )

        history_response = self.client.get(
            reverse("health-history", args=[self.service.slug])
        )
        self.assertEqual(history_response.status_code, 200)
        self.assertContains(history_response, "Passed")
        self.assertContains(
            history_response, "No health checks have been recorded.", count=0
        )
        self.assertEqual(health_check.results.count(), 1)

    def test_health_history_is_public_and_handles_unconfigured_service(self):
        response = self.client.get(reverse("health-history", args=[self.service.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No health checks have been recorded.")

    @patch("monitoring.models.urllib.request.urlopen")
    def test_failed_health_checks_degrade_then_unavailable_service(self, urlopen):
        urlopen.side_effect = TimeoutError("health check timed out")
        health_check = HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
            failure_threshold=2,
        )
        health_check.run()
        self.assertEqual(
            Service.objects.get(pk=self.service.pk).status, Service.Status.DEGRADED
        )
        health_check.run()
        self.assertEqual(
            Service.objects.get(pk=self.service.pk).status, Service.Status.UNAVAILABLE
        )
        self.assertEqual(health_check.results.count(), 2)
        self.assertTrue(health_check.results.first().error_message)

    @patch("monitoring.models.urllib.request.urlopen")
    def test_automated_health_check_command_runs_enabled_due_checks(self, urlopen):
        response = urlopen.return_value.__enter__.return_value
        response.status = 200
        due_check = HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
        )
        disabled_service = Service.objects.create(
            name="Disabled API", slug="disabled-api", owner=self.owner
        )
        HealthCheck.objects.create(
            service=disabled_service,
            url="https://disabled.example.com/health",
            enabled=False,
        )
        not_due_service = Service.objects.create(
            name="Not Due API", slug="not-due-api", owner=self.owner
        )
        not_due_check = HealthCheck.objects.create(
            service=not_due_service,
            url="https://not-due.example.com/health",
            last_run_at=timezone.now() - timedelta(seconds=30),
            interval_seconds=300,
        )

        call_command("run_health_checks", once=True, stdout=StringIO())

        self.assertEqual(HealthCheckResult.objects.count(), 1)
        stored_due_check = HealthCheck.objects.get(pk=due_check.pk)
        self.assertIsNotNone(stored_due_check.last_run_at)
        self.assertIsNone(stored_due_check.run_lock_expires_at)
        self.assertEqual(
            HealthCheck.objects.get(pk=not_due_check.pk).last_run_at,
            not_due_check.last_run_at,
        )
        urlopen.assert_called_once_with("https://api.example.com/health", timeout=10)

    @patch("monitoring.models.urllib.request.urlopen")
    def test_automated_unavailable_check_appears_in_subscriber_notifications(
        self, urlopen
    ):
        urlopen.side_effect = TimeoutError("health check timed out")
        subscriber = User.objects.create_user(
            username="health-check-subscriber", password="password"
        )
        Subscription.objects.create(user=subscriber, service=self.service)
        HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
            failure_threshold=1,
        )

        call_command(
            "run_health_checks",
            once=True,
            stdout=StringIO(),
            stderr=StringIO(),
        )

        self.assertTrue(
            ServiceNotification.objects.filter(
                user=subscriber,
                service=self.service,
                status=Service.Status.UNAVAILABLE,
            ).exists()
        )
        self.client.force_login(subscriber)
        response = self.client.get(reverse("status"))
        self.assertContains(response, "API is Unavailable")

    @patch("monitoring.models.urllib.request.urlopen")
    def test_subscribers_are_notified_on_degraded_and_unavailable_transitions(
        self, urlopen
    ):
        urlopen.side_effect = TimeoutError("health check timed out")
        subscriber = User.objects.create_user(
            username="subscriber", password="password"
        )
        Subscription.objects.create(user=subscriber, service=self.service)
        health_check = HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
            failure_threshold=2,
        )

        health_check.run()
        health_check.run()
        health_check.run()

        notifications = ServiceNotification.objects.filter(user=subscriber)
        self.assertEqual(
            list(notifications.values_list("status", flat=True)),
            [Service.Status.UNAVAILABLE, Service.Status.DEGRADED],
        )
        self.client.force_login(subscriber)
        response = self.client.get(reverse("status"))
        self.assertContains(response, "Your notifications")
        self.assertContains(response, "API is Unavailable")
        self.assertContains(response, "API is Degraded")

    def test_subscriber_can_delete_only_their_own_notifications(self):
        notification = ServiceNotification.objects.create(
            user=self.regular_user,
            service=self.service,
            status=Service.Status.DEGRADED,
        )
        another_users_notification = ServiceNotification.objects.create(
            user=self.owner,
            service=self.service,
            status=Service.Status.UNAVAILABLE,
        )
        self.client.force_login(self.regular_user)

        response = self.client.post(
            reverse("notification-delete", args=[notification.id])
        )

        self.assertRedirects(response, reverse("status"))
        self.assertFalse(ServiceNotification.objects.filter(pk=notification.id).exists())
        self.assertTrue(
            ServiceNotification.objects.filter(
                pk=another_users_notification.id
            ).exists()
        )
        forbidden_response = self.client.post(
            reverse("notification-delete", args=[another_users_notification.id])
        )
        self.assertEqual(forbidden_response.status_code, 404)

    def test_notification_cannot_be_deleted_with_get(self):
        notification = ServiceNotification.objects.create(
            user=self.regular_user,
            service=self.service,
            status=Service.Status.DEGRADED,
        )
        self.client.force_login(self.regular_user)

        response = self.client.get(
            reverse("notification-delete", args=[notification.id])
        )

        self.assertEqual(response.status_code, 405)
        self.assertTrue(ServiceNotification.objects.filter(pk=notification.id).exists())

    def test_service_owner_cannot_toggle_another_owners_health_check(self):
        other_owner = User.objects.create_user(
            username="other-owner", password="password"
        )
        other_service = Service.objects.create(
            name="Other API", slug="other-api", owner=other_owner
        )
        HealthCheck.objects.create(
            service=other_service, url="https://api.example.com/health"
        )

        self.client.login(username="owner", password="password")
        response = self.client.post(
            reverse("health-check-toggle", args=[other_service.id])
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(HealthCheckResult.objects.count(), 0)

    def test_owner_can_subscribe_and_unsubscribe(self):
        self.client.login(username="owner", password="password")
        self.client.post(reverse("subscribe", args=[self.service.id]))
        self.assertTrue(
            Subscription.objects.filter(user=self.owner, service=self.service).exists()
        )
        status_response = self.client.get(reverse("status"))
        self.assertContains(status_response, "Unsubscribe from updates")
        self.client.post(reverse("unsubscribe", args=[self.service.id]))
        self.assertFalse(
            Subscription.objects.filter(user=self.owner, service=self.service).exists()
        )
        status_response = self.client.get(reverse("status"))
        self.assertContains(status_response, "Subscribe to updates")

    @patch("monitoring.models.urllib.request.urlopen")
    def test_failed_health_check_creates_and_reuses_automatic_incident(self, urlopen):
        urlopen.side_effect = TimeoutError("health check timed out")
        health_check = HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
            failure_threshold=3,
        )

        health_check.run()
        health_check.run()

        incidents = Incident.objects.filter(
            detection_source=Incident.DetectionSource.HEALTH_CHECK,
            health_check=health_check,
        )
        self.assertEqual(incidents.count(), 1)
        incident = incidents.get()
        self.assertEqual(incident.created_by, self.owner)
        self.assertEqual(incident.status, Incident.Status.OPEN)
        self.assertIn(self.service, incident.affected_services.all())
        self.assertIn("health check failed", incident.description)

    @patch("monitoring.models.urllib.request.urlopen")
    def test_recovered_health_check_resolves_automatic_incident(self, urlopen):
        health_check = HealthCheck.objects.create(
            service=self.service,
            url="https://api.example.com/health",
        )
        urlopen.side_effect = [
            TimeoutError("health check timed out"),
            None,
        ]

        with patch("monitoring.models.urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.side_effect = TimeoutError("health check timed out")
            health_check.run()

            response = mock_urlopen.return_value.__enter__.return_value
            response.status = 200
            mock_urlopen.side_effect = None
            health_check.run()

        incident = Incident.objects.get(
            detection_source=Incident.DetectionSource.HEALTH_CHECK,
            health_check=health_check,
        )
        self.assertEqual(incident.status, Incident.Status.RESOLVED)
        self.assertIsNotNone(incident.resolved_at)

    def test_closed_incident_requires_post_mortem(self):
        incident = Incident(
            title="Outage",
            description="The API is unavailable",
            status=Incident.Status.CLOSED,
            created_by=self.owner,
        )
        with self.assertRaises(ValidationError):
            incident.full_clean()

    def test_incident_lifecycle_requires_each_transition(self):
        incident = Incident.objects.create(
            title="Lifecycle",
            description="Testing lifecycle",
            status=Incident.Status.OPEN,
            created_by=self.owner,
        )
        incident.transition_to(Incident.Status.INVESTIGATING)
        incident.save()
        incident.refresh_from_db()
        self.assertEqual(incident.status, Incident.Status.INVESTIGATING)

        incident.transition_to(Incident.Status.RESOLVED)
        incident.save()
        incident.refresh_from_db()
        self.assertEqual(incident.status, Incident.Status.RESOLVED)
        self.assertIsNotNone(incident.resolved_at)

        incident.post_mortem_summary = "The issue was corrected."
        incident.transition_to(Incident.Status.CLOSED)
        incident.save()
        incident.refresh_from_db()
        self.assertEqual(incident.status, Incident.Status.CLOSED)
        self.assertIsNotNone(incident.closed_at)

    def test_incident_cannot_skip_lifecycle_statuses(self):
        incident = Incident.objects.create(
            title="Skipped",
            description="Testing invalid transition",
            status=Incident.Status.OPEN,
            created_by=self.owner,
        )
        with self.assertRaises(ValidationError):
            incident.transition_to(Incident.Status.RESOLVED)

    def test_owner_can_create_incident_for_owned_service(self):
        self.client.login(username="owner", password="password")
        response = self.client.post(
            reverse("incident-create"),
            {
                "title": "API outage",
                "description": "The API is returning errors.",
                "status": Incident.Status.INVESTIGATING,
                "post_mortem_summary": "",
                "affected_services": [self.service.id],
            },
        )

        self.assertRedirects(response, reverse("status"))
        incident = Incident.objects.get(title="API outage")
        self.assertEqual(incident.created_by, self.owner)
        self.assertEqual(incident.status, Incident.Status.INVESTIGATING)
        self.assertEqual(list(incident.affected_services.all()), [self.service])

    def test_owner_cannot_create_incident_for_another_owned_service(self):
        other_owner = User.objects.create_user(
            username="other-owner", password="password"
        )
        other_owner.groups.add(Group.objects.get(name="Service Owners"))
        other_service = Service.objects.create(
            name="Other API", slug="other-api", owner=other_owner
        )

        self.client.login(username="owner", password="password")
        response = self.client.post(
            reverse("incident-create"),
            {
                "title": "Unauthorized incident",
                "description": "This service is not owned by the requester.",
                "status": Incident.Status.OPEN,
                "post_mortem_summary": "",
                "affected_services": [other_service.id],
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            Incident.objects.filter(title="Unauthorized incident").exists()
        )

    def test_regular_user_cannot_create_incident(self):
        self.client.login(username="user", password="password")
        response = self.client.post(
            reverse("incident-create"),
            {
                "title": "Unauthorized incident",
                "description": "A regular user cannot do this.",
                "status": Incident.Status.OPEN,
                "post_mortem_summary": "",
                "affected_services": [self.service.id],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Incident.objects.filter(title="Unauthorized incident").exists()
        )

    def test_incident_requires_an_affected_service(self):
        self.client.login(username="owner", password="password")
        response = self.client.post(
            reverse("incident-create"),
            {
                "title": "Missing service",
                "description": "No affected service was selected.",
                "status": Incident.Status.OPEN,
                "post_mortem_summary": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Select at least one affected service.")
        self.assertFalse(Incident.objects.filter(title="Missing service").exists())
