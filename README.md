# service-status-and-incident-framework
Develop a web-based Service Status and Incident Framework that allows organizers to monitor the uptime and downtime of their services and be able to communicate service problems to users. The system will provide a status page showing whether or not services are operational or not.
The goal is to provide a simple framework that helps
I hope this works
Lets hope this works 2

## Getting started

This project uses Django with SQLite for local persistence.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

The app starts its automated health-check scheduler with the web application. It runs
enabled checks when their configured interval has elapsed and polls every 30 seconds.
To change the polling frequency, set `HEALTH_CHECK_POLL_INTERVAL` in Django settings.
For a manual one-off run of currently due checks, use:

```bash
python manage.py run_health_checks --once
```

Open `http://127.0.0.1:8000/` for the public status page and `/admin/` for administration.
Create a user in the Django admin, add that user to the automatically-created `Service Owners`
group, and assign ownership when registering services. Service owners can register services,
configure health-check settings, and manage incidents; authenticated regular users can subscribe.
On the status page, a service owner can toggle **Automatic scheduled checks** for each configured
service. Enabled checks run at their configured interval; failed checks move a service from
degraded to unavailable once its failure threshold is reached, and a successful check restores it
to operational. Owners can also select **Run health check now** to run a check immediately,
even when scheduled checks are off.
Subscribers who choose **Subscribe to updates** will see an in-app notification when a check
changes their service to degraded or unavailable.
Service slugs are generated from service names, so they do not need to be entered during registration.

Run the automated tests with:

```bash
python manage.py test
```

## Structure

- `status_framework/` contains Django settings and project routing.
- `monitoring/` contains service, health-check, incident, and subscription models, authorization helpers, views, and tests.
- `templates/` contains the initial status page and authenticated forms.
- `docs/adr/` records the service-owner authorization decision.
