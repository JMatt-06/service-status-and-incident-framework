import time

from django.core.management.base import BaseCommand, CommandError

from ...scheduler import run_due_health_checks


class Command(BaseCommand):
    help = "Run enabled health checks when their configured interval has elapsed."

    def add_arguments(self, parser):
        parser.add_argument(
            "--poll-interval",
            type=int,
            default=30,
            help="Seconds to wait between checking for due health checks.",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run due checks once, then exit.",
        )

    def handle(self, *args, **options):
        poll_interval = options["poll_interval"]
        if poll_interval < 1:
            raise CommandError("--poll-interval must be at least 1 second.")

        while True:
            self.run_due_checks()
            if options["once"]:
                return
            time.sleep(poll_interval)

    def run_due_checks(self):
        for health_check, result in run_due_health_checks():
            if result.succeeded:
                self.stdout.write(f"Health check passed: {health_check.service.name}")
            else:
                self.stderr.write(
                    f"Health check failed: {health_check.service.name}: "
                    f"{result.error_message}"
                )
