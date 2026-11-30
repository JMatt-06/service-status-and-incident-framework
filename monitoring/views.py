from django.contrib.auth import login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.models import Group
from django.db.models import Prefetch
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import AccountCreationForm, HealthCheckForm, IncidentForm, ServiceForm
from .models import (
    HealthCheckResult,
    Incident,
    Service,
    ServiceNotification,
    Subscription,
)
from .permissions import can_manage_service, is_service_owner


def health(request):
    return JsonResponse({"status": "ok"})


def status_page(request):
    active_incidents = Incident.objects.exclude(
        status=Incident.Status.CLOSED
    ).prefetch_related("affected_services")
    recent_results = HealthCheckResult.objects.order_by("-checked_at")[:1]
    subscribed_service_ids = (
        Subscription.objects.filter(user=request.user).values_list(
            "service_id", flat=True
        )
        if request.user.is_authenticated
        else []
    )
    return render(
        request,
        "monitoring/status.html",
        {
            "services": Service.objects.select_related("health_check").prefetch_related(
                Prefetch(
                    "health_check__results",
                    queryset=recent_results,
                    to_attr="recent_results",
                )
            ),
            "active_incidents": active_incidents,
            "can_register_service": is_service_owner(request.user),
            "can_manage_incidents": is_service_owner(request.user),
            "subscribed_service_ids": subscribed_service_ids,
            "notifications": (
                ServiceNotification.objects.filter(user=request.user).select_related(
                    "service"
                )[:20]
                if request.user.is_authenticated
                else []
            ),
        },
    )


def health_history(request, service_slug):
    service = get_object_or_404(
        Service.objects.select_related("health_check"), slug=service_slug
    )
    health_check = getattr(service, "health_check", None)
    results = (
        health_check.results.all()
        if health_check is not None
        else HealthCheckResult.objects.none()
    )
    return render(
        request,
        "monitoring/history.html",
        {"service": service, "results": results},
    )


def account_create(request):
    if request.user.is_authenticated:
        return redirect("status")
    if request.method == "POST":
        form = AccountCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            account_type = (
                form.cleaned_data.get("account_type")
                or request.POST.get("role")
                or "subscriber"
            )
            if account_type == "admin":
                user.groups.add(Group.objects.get(name="Service Owners"))
            login(request, user)
            return redirect("status")
    else:
        form = AccountCreationForm()
    return render(request, "registration/account_create.html", {"form": form})


@login_required
@user_passes_test(is_service_owner)
def service_create(request):
    if request.method == "POST":
        form = ServiceForm(request.POST)
        if form.is_valid():
            service = form.save(commit=False)
            service.owner = request.user
            service.save()
            return redirect("status")
    else:
        form = ServiceForm()
    return render(
        request, "monitoring/form.html", {"form": form, "title": "Register service"}
    )


@login_required
@user_passes_test(is_service_owner)
def health_check_configure(request, service_id):
    service = get_object_or_404(Service, pk=service_id)
    if not can_manage_service(request.user, service):
        return HttpResponseForbidden("You do not own this service.")
    health_check = getattr(service, "health_check", None)
    if request.method == "POST":
        form = HealthCheckForm(request.POST, instance=health_check)
        if form.is_valid():
            configured_check = form.save(commit=False)
            configured_check.service = service
            configured_check.save()
            return redirect("status")
    else:
        form = HealthCheckForm(instance=health_check)
    return render(
        request,
        "monitoring/form.html",
        {"form": form, "title": f"Configure {service.name}"},
    )


@login_required
@user_passes_test(is_service_owner)
@require_POST
def health_check_toggle(request, service_id):
    service = get_object_or_404(Service, pk=service_id)
    if not can_manage_service(request.user, service):
        return HttpResponseForbidden("You do not own this service.")
    health_check = getattr(service, "health_check", None)
    if health_check is None:
        return HttpResponseForbidden("Configure a health check first.")
    health_check.enabled = not health_check.enabled
    health_check.save(update_fields=["enabled"])
    return redirect("status")


@login_required
@user_passes_test(is_service_owner)
@require_POST
def health_check_run(request, service_id):
    service = get_object_or_404(Service, pk=service_id)
    if not can_manage_service(request.user, service):
        return HttpResponseForbidden("You do not own this service.")
    health_check = getattr(service, "health_check", None)
    if health_check is None:
        return HttpResponseForbidden("Configure a health check first.")
    health_check.run()
    return redirect("status")


@login_required
@user_passes_test(is_service_owner)
def incident_create(request):
    if request.method == "POST":
        form = IncidentForm(request.POST, user=request.user)
        if form.is_valid():
            incident = form.save(commit=False)
            incident.created_by = request.user
            incident.save()
            form.save_m2m()
            return redirect("status")
    else:
        form = IncidentForm(user=request.user)
    selectable_services = form.fields["affected_services"].queryset
    return render(
        request,
        "monitoring/form.html",
        {
            "form": form,
            "title": "Create incident",
            "has_selectable_services": selectable_services.exists(),
        },
    )


@login_required
@user_passes_test(is_service_owner)
def incident_update(request, incident_id):
    incident = get_object_or_404(Incident, pk=incident_id)
    if (
        not request.user.is_superuser
        and not incident.affected_services.filter(owner=request.user).exists()
    ):
        return HttpResponseForbidden("You do not own an affected service.")
    if request.method == "POST":
        form = IncidentForm(request.POST, instance=incident, user=request.user)
        if form.is_valid():
            form.save()
            return redirect("status")
    else:
        form = IncidentForm(instance=incident, user=request.user)
    selectable_services = form.fields["affected_services"].queryset
    return render(
        request,
        "monitoring/form.html",
        {
            "form": form,
            "title": f"Update {incident.title}",
            "has_selectable_services": selectable_services.exists(),
        },
    )


@login_required
def subscribe(request, service_id):
    service = get_object_or_404(Service, pk=service_id)
    Subscription.objects.get_or_create(user=request.user, service=service)
    return redirect("status")


@login_required
def unsubscribe(request, service_id):
    Subscription.objects.filter(user=request.user, service_id=service_id).delete()
    return redirect("status")


@login_required
@require_POST
def notification_delete(request, notification_id):
    notification = get_object_or_404(
        ServiceNotification, pk=notification_id, user=request.user
    )
    notification.delete()
    return redirect("status")
