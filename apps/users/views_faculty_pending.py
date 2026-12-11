"""Faculty-side management of pending student accounts."""

from __future__ import annotations

import re

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import ListView

from apps.core.audit import log_audit_event
from apps.core.models import AuditLog
from apps.core.mixins import ProfessorRequiredMixin
from apps.users.models import PendingStudentRegistration, User


class FacultyPendingAccountListView(ProfessorRequiredMixin, ListView):
    """Pending accounts faculty has provisioned by student number."""

    model = PendingStudentRegistration
    template_name = "faculty/pending_accounts/list.html"
    context_object_name = "pending_accounts"
    paginate_by = 25

    def get_queryset(self):
        queryset = PendingStudentRegistration.objects.filter(claimed_by__isnull=True)
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(
                student_number__icontains=search
            ) | queryset.filter(student_name__icontains=search)
        return queryset.order_by("student_number").distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["search_query"] = self.request.GET.get("q", "")
        context["claimed_count"] = PendingStudentRegistration.objects.filter(
            claimed_by__isnull=False
        ).count()
        return context


class FacultyPendingAccountCreateView(ProfessorRequiredMixin, View):
    """Add one pending account, or paste a list of ``number, name`` rows."""

    def post(self, request):
        single_number = (request.POST.get("student_number") or "").strip()
        single_name = (request.POST.get("student_name") or "").strip()
        raw_rows = (
            request.POST.get("pending_accounts")
            or request.POST.get("student_numbers")
            or ""
        ).strip()
        is_irregular = request.POST.get("student_type") == "irregular"

        rows: list[tuple[str, str]] = []
        if raw_rows:
            for line in raw_rows.splitlines():
                line = line.strip()
                if not line:
                    continue
                number, _, name = line.partition(",")
                rows.append((self._digits(number), name.strip()[:200]))
        elif single_number:
            rows.append((self._digits(single_number), single_name[:200]))

        if not rows:
            messages.error(request, "Enter a student number or paste a list.")
            return redirect("analytics_professor:pending_account_list")

        created = 0
        updated = 0
        invalid = 0
        for number, name in rows:
            if not re.fullmatch(r"\d{9}", number):
                invalid += 1
                continue
            if User.objects.filter(student_number=number).exists():
                messages.info(
                    request, f"{number} already belongs to a registered student."
                )
                continue
            entry, was_created = PendingStudentRegistration.objects.get_or_create(
                student_number=number,
                defaults={
                    "student_name": name,
                    "is_irregular": is_irregular,
                    "created_by": request.user,
                },
            )
            if was_created:
                created += 1
                log_audit_event(
                    request.user,
                    AuditLog.Action.USER_APPROVE,
                    message=f"Added pending account {number}",
                    target_type="PendingStudentRegistration",
                    target_id=entry.pk,
                )
            else:
                changed = False
                if name and entry.student_name != name:
                    entry.student_name = name
                    changed = True
                if entry.is_irregular != is_irregular:
                    entry.is_irregular = is_irregular
                    changed = True
                if changed:
                    entry.save(update_fields=["student_name", "is_irregular"])
                    updated += 1

        if created:
            messages.success(request, f"Added {created} pending account(s).")
        if updated:
            messages.success(request, f"Updated {updated} pending account(s).")
        if invalid:
            messages.error(request, f"{invalid} row(s) did not have a 9-digit number.")
        return redirect("analytics_professor:pending_account_list")

    @staticmethod
    def _digits(value: str) -> str:
        return re.sub(r"\D", "", value or "")


class FacultyPendingAccountDeleteView(ProfessorRequiredMixin, View):
    """Remove an unclaimed pending student number."""

    def post(self, request, pk):
        entry = get_object_or_404(
            PendingStudentRegistration, pk=pk, claimed_by__isnull=True
        )
        number = entry.student_number
        entry.delete()
        log_audit_event(
            request.user,
            AuditLog.Action.USER_APPROVE,
            message=f"Removed pending account {number}",
            target_type="PendingStudentRegistration",
            target_id=pk,
        )
        messages.success(request, f"Removed pending account {number}.")
        return redirect("analytics_professor:pending_account_list")


class FacultyPendingAccountLookupView(ProfessorRequiredMixin, View):
    """Return any known student info for a student number as JSON."""

    def get(self, request):
        number = re.sub(r"\D", "", request.GET.get("student_number", ""))
        if not re.fullmatch(r"\d{9}", number):
            return JsonResponse({"found": False, "error": "Enter a 9-digit number."})

        user = User.objects.filter(student_number=number).first()
        if user is not None:
            return JsonResponse(
                {
                    "found": True,
                    "source": "registered student",
                    "student_number": number,
                    "name": user.get_full_name() or user.email,
                    "email": user.email,
                    "student_type": "Irregular" if user.is_irregular else "Regular",
                    "section": user.section.display_label if user.section_id else "",
                }
            )

        pending = PendingStudentRegistration.objects.filter(
            student_number=number
        ).first()
        if pending is not None:
            return JsonResponse(
                {
                    "found": True,
                    "source": "pending account",
                    "student_number": number,
                    "name": pending.student_name,
                    "email": "",
                    "student_type": "Irregular" if pending.is_irregular else "Regular",
                    "section": "",
                }
            )
        return JsonResponse({"found": False, "student_number": number})
