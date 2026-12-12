"""In-app campus administration."""

from datetime import timedelta

from django.contrib import messages
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic import (
    CreateView,
    FormView,
    ListView,
    TemplateView,
    UpdateView,
)

from apps.core.filtering import (
    apply_date_range,
    apply_sort,
    build_filter_fields,
    get_filter_param,
    has_active_filters,
    redirect_preserving_filters,
)
from apps.core.mixins import CampusAdminRequiredMixin, SectionManagerRequiredMixin
from apps.questions.models import Subject, YearLevel
from apps.users.assignment_services import (
    annotate_users_with_section_labels,
    archive_user,
    restore_user,
)
from apps.users.email_services import (
    send_account_approved_email,
    send_account_rejected_email,
)
from apps.users.forms import (
    AcademicTermForm,
    AcademicYearForm,
    CampusChairpersonCreateForm,
    CampusProfessorCreateForm,
    ProgramSectionForm,
)
from apps.users.models import AcademicTerm, AcademicYear, Program, ProgramSection, User
from apps.users.notification_services import create_notification
from apps.users.section_services import get_current_academic_year


def _managed_programs(user: User):
    """Return the programs a coordinator may administer."""
    programs = Program.objects.all()
    if user.is_superuser or user.role == User.Role.CAMPUS_ADMIN:
        return programs
    if user.role == User.Role.PROGRAM_COORDINATOR and user.department_id:
        return programs.filter(managing_department=user.department)
    return programs.none()


def _section_programs(user: User):
    """Programs whose sections this user may manage (coordinator/chairperson)."""
    programs = _managed_programs(user)
    if programs.exists():
        return programs
    if user.department_id:
        return Program.objects.filter(managing_department=user.department)
    return programs


def _managed_users(user: User):
    """Return accounts within a coordinator's program and department scope."""
    users = User.objects.all()
    if user.is_superuser or user.role == User.Role.CAMPUS_ADMIN:
        return users
    if user.role != User.Role.PROGRAM_COORDINATOR or not user.department_id:
        return users.none()
    program_slugs = _managed_programs(user).values_list("slug", flat=True)
    return users.filter(
        Q(
            role=User.Role.STUDENT,
            home_degree_program__in=program_slugs,
        )
        | Q(role=User.Role.PROFESSOR, department=user.department)
    )


def _campus_recent_activity(manager: User, limit: int = 8) -> list[dict]:
    """Build a lightweight activity feed scoped to the current coordinator."""
    activities: list[dict] = []

    for account in (
        _managed_users(manager)
        .filter(role=User.Role.PROFESSOR)
        .order_by("-date_joined")[:6]
    ):
        name = account.get_full_name() or account.email
        role_label = account.get_role_display().lower()
        activities.append(
            {
                "message": f"New {role_label} account provisioned — {name}",
                "timestamp": account.date_joined,
                "tone": "success",
            }
        )

    for account in (
        _managed_users(manager)
        .filter(approval_status=User.ApprovalStatus.PENDING)
        .order_by("-date_joined")[:4]
    ):
        name = account.get_full_name() or account.email
        activities.append(
            {
                "message": f"New registration awaiting approval — {name}",
                "timestamp": account.date_joined,
                "tone": "warning",
            }
        )

    for account in (
        _managed_users(manager)
        .filter(role=User.Role.STUDENT, is_active=False)
        .exclude(approval_status=User.ApprovalStatus.PENDING)
        .order_by("-date_joined")[:3]
    ):
        name = account.get_full_name() or account.email
        activities.append(
            {
                "message": f"Student account deactivated — {name}",
                "timestamp": account.date_joined,
                "tone": "error",
            }
        )

    activities.sort(key=lambda row: row["timestamp"], reverse=True)
    return activities[:limit]


class CampusDashboardView(CampusAdminRequiredMixin, TemplateView):
    template_name = "campus/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        month_ago = timezone.now() - timedelta(days=30)
        managed_users = _managed_users(self.request.user)
        students = managed_users.filter(role=User.Role.STUDENT)
        professors = managed_users.filter(role=User.Role.PROFESSOR)
        context["student_count"] = students.count()
        context["professor_count"] = professors.count()
        context["new_students_count"] = students.filter(
            date_joined__gte=month_ago
        ).count()
        context["student_subtext"] = (
            f"+{context['new_students_count']} this month"
            if context["new_students_count"]
            else "No new students this month"
        )
        # Distribution shown in the KPI segmented bar. Only year levels that
        # actually have students are listed, matching the faculty KPI strip.
        counts_by_year_id = {
            row["year_level_id"]: row["count"]
            for row in students.values("year_level_id").annotate(count=Count("id"))
            if row["year_level_id"] is not None
        }
        context["students_by_year_level"] = [
            {
                "id": year_level.pk,
                "name": year_level.name,
                "count": counts_by_year_id[year_level.pk],
            }
            for year_level in YearLevel.objects.filter(
                pk__in=counts_by_year_id
            ).order_by("order")
        ]
        context["active_professor_count"] = professors.filter(is_active=True).count()
        context["professor_subtext"] = (
            f"{context['active_professor_count']} active accounts"
        )
        context["pending_count"] = managed_users.filter(
            approval_status=User.ApprovalStatus.PENDING
        ).count()
        sections = ProgramSection.queryset_with_counts().filter(
            is_active=True,
            program__in=_managed_programs(self.request.user),
        )
        context["section_count"] = sections.count()
        context["course_count"] = Subject.objects.filter(
            program__in=_managed_programs(self.request.user)
        ).count()
        context["sections_near_capacity"] = [
            s for s in sections if s.remaining_slots <= 5 and not s.is_full
        ]
        context["sections_full"] = [s for s in sections if s.is_full]
        for prefix, count in (
            ("student", context["student_count"]),
            ("professor", context["professor_count"]),
            ("section", context["section_count"]),
            ("course", context["course_count"]),
            ("pending", context["pending_count"]),
        ):
            dot_count = min(count, 12)
            context[f"{prefix}_dots"] = list(range(dot_count))
            context[f"{prefix}_dots_extra"] = max(count - dot_count, 0)
        context["current_academic_year"] = get_current_academic_year()
        context["current_term"] = AcademicTerm.get_current()
        context["recent_activity"] = _campus_recent_activity(self.request.user)
        return context


class CampusUserListView(CampusAdminRequiredMixin, ListView):
    template_name = "campus/users/list.html"
    context_object_name = "users"
    paginate_by = 25

    def get_queryset(self):
        qs = _managed_users(self.request.user).select_related(
            "department",
            "year_level",
            "section",
            "section__program",
            "section__year_level",
        )
        qs = apply_date_range(qs, self.request, "date_joined")
        qs = apply_sort(
            qs,
            self.request,
            newest_field="-date_joined",
            oldest_field="date_joined",
        )
        role = self.request.GET.get("role", "")
        if role in {choice[0] for choice in User.Role.choices}:
            qs = qs.filter(role=role)
        active = self.request.GET.get("active", "")
        if active == "active":
            qs = qs.filter(
                is_active=True,
                is_archived=False,
                approval_status=User.ApprovalStatus.APPROVED,
            )
        elif active == "inactive":
            qs = qs.filter(is_archived=False).exclude(
                is_active=True, approval_status=User.ApprovalStatus.APPROVED
            )
        elif active == "archived":
            qs = qs.filter(is_archived=True)
        else:
            # Archived accounts stay out of the table by default; the
            # "Archived" account filter above reveals them for restore.
            qs = qs.filter(is_archived=False)
        status = self.request.GET.get("status", "")
        if status in {
            User.ApprovalStatus.PENDING,
            User.ApprovalStatus.APPROVED,
            User.ApprovalStatus.REJECTED,
        }:
            qs = qs.filter(approval_status=status)
        search = self.request.GET.get("q", "").strip()
        if search:
            qs = qs.filter(
                Q(email__icontains=search)
                | Q(first_name__icontains=search)
                | Q(last_name__icontains=search)
                | Q(student_number__icontains=search)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        annotate_users_with_section_labels(context["users"])
        context["role_filter"] = self.request.GET.get("role", "")
        context["active_filter"] = self.request.GET.get("active", "")
        context["status_filter"] = self.request.GET.get("status", "")
        context["search_query"] = self.request.GET.get("q", "")
        context["role_choices"] = [
            (User.Role.STUDENT, "Student"),
            (User.Role.PROFESSOR, "Faculty"),
        ]
        context["status_choices"] = User.ApprovalStatus.choices
        context["filter_has_active"] = has_active_filters(
            self.request, ["q", "role", "status", "active"]
        )
        return context


class CampusCreateProfessorView(CampusAdminRequiredMixin, FormView):
    template_name = "campus/users/create_professor.html"
    form_class = CampusProfessorCreateForm
    success_url = reverse_lazy("campus:user_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if self.request.user.role == User.Role.PROGRAM_COORDINATOR:
            kwargs["provisioning_department"] = self.request.user.department
        return kwargs

    def form_valid(self, form):
        user = form.save()
        messages.success(self.request, f"Faculty account created for {user.email}.")
        return super().form_valid(form)


class CampusCreateChairpersonView(CampusAdminRequiredMixin, FormView):
    template_name = "campus/users/create_chairperson.html"
    form_class = CampusChairpersonCreateForm
    success_url = reverse_lazy("campus:user_list")

    def form_valid(self, form):
        user = form.save()
        messages.success(self.request, f"Chairperson account created for {user.email}.")
        return super().form_valid(form)


class CampusToggleUserActiveView(CampusAdminRequiredMixin, View):
    def post(self, request, pk):
        user = get_object_or_404(_managed_users(request.user), pk=pk)
        if user == request.user:
            messages.error(request, "You cannot deactivate your own account.")
            return redirect_preserving_filters(request, "campus:user_list")

        if user.approval_status == User.ApprovalStatus.PENDING:
            messages.error(request, "Use Accept or Reject for pending registrations.")
            return redirect_preserving_filters(request, "campus:user_list")
        if user.is_archived:
            messages.error(
                request, "Restore the archived account before changing access."
            )
            return redirect_preserving_filters(request, "campus:user_list")

        user.is_active = not user.is_active
        user.save(update_fields=["is_active"])
        state = "activated" if user.is_active else "deactivated"
        messages.success(request, f"{user.email} has been {state}.")
        return redirect_preserving_filters(request, "campus:user_list")


class CampusArchiveUserView(CampusAdminRequiredMixin, View):
    def post(self, request, pk):
        user = get_object_or_404(_managed_users(request.user), pk=pk)
        if user == request.user:
            messages.error(request, "You cannot archive your own account.")
            return redirect_preserving_filters(request, "campus:user_list")
        if user.approval_status == User.ApprovalStatus.PENDING:
            messages.error(
                request, "Reject pending registrations instead of archiving."
            )
            return redirect_preserving_filters(request, "campus:user_list")
        archive_user(user)
        messages.success(request, f"{user.email} has been archived.")
        return redirect_preserving_filters(request, "campus:user_list")


class CampusRestoreUserView(CampusAdminRequiredMixin, View):
    def post(self, request, pk):
        user = get_object_or_404(_managed_users(request.user), pk=pk)
        if not user.is_archived:
            messages.info(request, f"{user.email} is not archived.")
            return redirect_preserving_filters(request, "campus:user_list")
        restore_user(user)
        messages.success(request, f"{user.email} has been restored.")
        return redirect_preserving_filters(request, "campus:user_list")


class CampusApproveUserView(CampusAdminRequiredMixin, View):
    def post(self, request, pk):
        user = get_object_or_404(_managed_users(request.user), pk=pk)
        if user.approval_status != User.ApprovalStatus.PENDING:
            messages.error(request, "Only pending registrations can be approved.")
            return redirect_preserving_filters(request, "campus:user_list")

        user.is_active = True
        user.approval_status = User.ApprovalStatus.APPROVED
        user.save(update_fields=["is_active", "approval_status"])
        from apps.core.audit import log_audit_event
        from apps.core.models import AuditLog

        log_audit_event(
            request.user,
            AuditLog.Action.USER_APPROVE,
            target_user=user,
            message=f"Approved registration for {user.email}",
            target_type="User",
            target_id=user.pk,
        )
        send_account_approved_email(user)
        create_notification(
            user,
            "Your EXAMIQ+ account has been approved. You can now sign in.",
            link="/accounts/login/",
        )
        messages.success(request, f"{user.email} has been approved.")
        return redirect_preserving_filters(request, "campus:user_list")


class CampusRejectUserView(CampusAdminRequiredMixin, View):
    def post(self, request, pk):
        user = get_object_or_404(_managed_users(request.user), pk=pk)
        if user.approval_status != User.ApprovalStatus.PENDING:
            messages.error(request, "Only pending registrations can be rejected.")
            return redirect_preserving_filters(request, "campus:user_list")

        user.is_active = False
        user.approval_status = User.ApprovalStatus.REJECTED
        user.save(update_fields=["is_active", "approval_status"])
        from apps.core.audit import log_audit_event
        from apps.core.models import AuditLog

        log_audit_event(
            request.user,
            AuditLog.Action.USER_REJECT,
            target_user=user,
            message=f"Rejected registration for {user.email}",
            target_type="User",
            target_id=user.pk,
        )
        send_account_rejected_email(user)
        create_notification(
            user,
            "Your EXAMIQ+ registration was not approved.",
            link="/accounts/login/?registered=rejected",
        )
        messages.success(request, f"{user.email} has been rejected.")
        return redirect_preserving_filters(request, "campus:user_list")


class CampusSectionListView(SectionManagerRequiredMixin, ListView):
    template_name = "campus/sections/list.html"
    context_object_name = "sections"
    paginate_by = 25

    def get_queryset(self):
        qs = (
            ProgramSection.queryset_with_counts()
            .filter(program__in=_section_programs(self.request.user))
            .select_related("program", "year_level", "academic_year")
            .order_by("program__name", "year_level__order", "label")
        )
        search = get_filter_param(self.request, "q")
        if search:
            qs = qs.filter(
                Q(label__icontains=search)
                | Q(year_level__name__icontains=search)
                | Q(academic_year__label__icontains=search)
                | Q(program__name__icontains=search)
            )
        program_id = self.request.GET.get("program", "")
        if program_id.isdigit():
            qs = qs.filter(program_id=int(program_id))
        year_level_id = self.request.GET.get("year_level", "")
        if year_level_id.isdigit():
            qs = qs.filter(year_level_id=int(year_level_id))
        academic_year_id = self.request.GET.get("academic_year", "")
        if academic_year_id.isdigit():
            qs = qs.filter(academic_year_id=int(academic_year_id))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["programs"] = _section_programs(self.request.user).order_by("name")
        context["year_levels"] = YearLevel.objects.order_by("order")
        context["academic_years"] = AcademicYear.objects.all().order_by("-label")
        context["program_filter"] = self.request.GET.get("program", "")
        context["year_level_filter"] = self.request.GET.get("year_level", "")
        context["academic_year_filter"] = self.request.GET.get("academic_year", "")
        context["faculty_by_section"] = self._faculty_by_section(
            [section.pk for section in context["sections"]]
        )
        # Faculty-Courses-style filter bar (search + advanced selects).
        context["filter_form_fields"] = build_filter_fields(
            self.request,
            [
                {
                    "type": "search",
                    "name": "q",
                    "label": "Search",
                    "placeholder": "Section, year level, or academic year",
                },
                {
                    "type": "select",
                    "name": "program",
                    "label": "Program",
                    "choices": [
                        (str(p.pk), p.name) for p in context["programs"]
                    ],
                },
                {
                    "type": "select",
                    "name": "year_level",
                    "label": "Year level",
                    "choices": [
                        (str(y.pk), y.name) for y in context["year_levels"]
                    ],
                },
                {
                    "type": "select",
                    "name": "academic_year",
                    "label": "Academic year",
                    "choices": [
                        (str(y.pk), y.label) for y in context["academic_years"]
                    ],
                },
            ],
        )
        # Overlay/dialog forms (standalone pages remain as no-JS fallback).
        context["section_form"] = ProgramSectionForm(coordinator=self.request.user)
        context["edit_forms"] = {
            section.pk: ProgramSectionForm(
                instance=section, coordinator=self.request.user
            )
            for section in context["sections"]
        }
        return context

    def _faculty_by_section(self, section_ids: list[int]) -> dict[int, list[str]]:
        """Distinct teaching faculty names per program section."""
        from apps.users.models import TeachingAssignment

        if not section_ids:
            return {}
        rows = (
            TeachingAssignment.objects.filter(program_section_id__in=section_ids)
            .select_related("professor")
            .order_by("professor__first_name", "professor__last_name")
        )
        by_section: dict[int, list[str]] = {}
        seen: dict[int, set[int]] = {}
        for row in rows:
            names = by_section.setdefault(row.program_section_id, [])
            known = seen.setdefault(row.program_section_id, set())
            if row.professor_id in known:
                continue
            known.add(row.professor_id)
            names.append(row.professor.get_full_name() or row.professor.email)
        return by_section


class CampusSectionCreateView(SectionManagerRequiredMixin, CreateView):
    """Create one or more sections (repeated label + year_level rows,
    one shared academic year) — replaces the former bulk-create flow."""

    model = ProgramSection
    form_class = ProgramSectionForm
    template_name = "campus/sections/create_form.html"
    success_url = reverse_lazy("campus:section_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["coordinator"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["row_forms"] = kwargs.get("row_forms") or [context["form"]]
        return context

    def post(self, request, *args, **kwargs):
        labels = request.POST.getlist("label")
        year_levels = request.POST.getlist("year_level")
        academic_year = request.POST.get("academic_year", "")
        pairs = [
            (label.strip(), year)
            for label, year in zip(labels, year_levels)
            if label.strip() or str(year).strip()
        ]
        if not pairs:
            messages.error(request, "Add at least one section label and year level.")
            return redirect("campus:section_create")
        forms = []
        for label, year_level in pairs:
            forms.append(
                ProgramSectionForm(
                    data={
                        "label": label,
                        "year_level": year_level,
                        "academic_year": academic_year,
                    },
                    coordinator=request.user,
                )
            )
        if all(form.is_valid() for form in forms):
            for form in forms:
                form.save()
            messages.success(
                request,
                f"Created {len(forms)} section(s)."
                if len(forms) > 1
                else "Section created.",
            )
            return redirect("campus:section_list")
        errors = "; ".join(
            f"Row {index}: {form.errors.as_text()}"
            for index, form in enumerate(forms, start=1)
            if form.errors
        )
        messages.error(request, errors)
        self.object = None
        return self.render_to_response(
            self.get_context_data(form=forms[0], row_forms=forms)
        )


class CampusSectionUpdateView(SectionManagerRequiredMixin, UpdateView):
    model = ProgramSection
    form_class = ProgramSectionForm
    template_name = "campus/sections/form.html"
    success_url = reverse_lazy("campus:section_list")

    def get_queryset(self):
        return ProgramSection.objects.filter(
            program__in=_section_programs(self.request.user)
        )

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["coordinator"] = self.request.user
        return kwargs

    def form_valid(self, form):
        messages.success(self.request, "Section updated.")
        return super().form_valid(form)


class CampusAcademicCalendarView(CampusAdminRequiredMixin, TemplateView):
    template_name = "campus/academic_calendar.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        academic_years = (
            AcademicYear.objects.annotate(term_total=Count("terms"))
            .prefetch_related(
                Prefetch("terms", queryset=AcademicTerm.objects.order_by("name"))
            )
            .order_by("-label")
        )
        context["academic_years"] = academic_years
        context["calendar_stats"] = {
            "year_count": academic_years.count(),
            "term_count": AcademicTerm.objects.count(),
            "current_year": get_current_academic_year(),
            "current_term": AcademicTerm.get_current(),
        }
        context["year_form"] = kwargs.get("year_form", AcademicYearForm())
        context["term_form"] = kwargs.get("term_form", AcademicTermForm())
        context["prefill_year_id"] = self.request.GET.get("year", "")
        return context

    def post(self, request):
        action = request.POST.get("action")
        if action == "create_year":
            form = AcademicYearForm(request.POST)
            if form.is_valid():
                form.save()
                messages.success(request, "Academic year saved.")
                return redirect("campus:academic_calendar")
            return self.render_to_response(self.get_context_data(year_form=form))

        if action == "create_term":
            form = AcademicTermForm(request.POST)
            if form.is_valid():
                form.save()
                messages.success(request, "Academic term saved.")
                return redirect("campus:academic_calendar")
            return self.render_to_response(self.get_context_data(term_form=form))

        if action == "set_current_year":
            year = get_object_or_404(AcademicYear, pk=request.POST.get("year_id"))
            year.is_current = True
            year.save()
            messages.success(request, f"{year.label} is now the current academic year.")
            return redirect("campus:academic_calendar")

        if action == "set_current_term":
            term = get_object_or_404(
                AcademicTerm.objects.select_related("academic_year"),
                pk=request.POST.get("term_id"),
            )
            term.is_current = True
            term.save()
            messages.success(request, f"{term.name} is now the current term.")
            return redirect("campus:academic_calendar")

        return redirect("campus:academic_calendar")
