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

Open `http://127.0.0.1:8000/` for the public status page and `/admin/` for administration.
Create a user in the Django admin, add that user to the automatically-created `Service Owners`
group, and assign ownership when registering services. Service owners can register services,
configure health-check settings, and manage incidents; authenticated regular users can subscribe.
Service history URL slugs are generated automatically from service names.
Subscribers with an email address receive an email when a health check changes a service to
degraded or unavailable. The notification includes the health-check failure reason and is sent
once per status transition.

For local development, email is written to the console. To deliver email through an SMTP server,
configure `EMAIL_BACKEND` as `django.core.mail.backends.smtp.EmailBackend` and set `EMAIL_HOST`,
`EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, and `DEFAULT_FROM_EMAIL`
in the environment.

Run the automated tests with:

```bash
python manage.py test
```

## Structure

- `status_framework/` contains Django settings and project routing.
- `monitoring/` contains service, health-check, incident, and subscription models, authorization helpers, views, and tests.
- `templates/` contains the initial status page and authenticated forms.
- `docs/adr/` records the service-owner authorization decision.
