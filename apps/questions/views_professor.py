from datetime import timedelta

from django.contrib import messages
from django.db import IntegrityError
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from apps.ai.exceptions import AIServiceUnavailableError
from apps.ai.factory import (
    get_ai_provider_label,
    get_difficulty_tagger,
    get_question_generator,
    get_question_validator,
)
from apps.ai.normalize import normalize_generated_questions
from apps.core.filtering import (
    STANDARD_DATE_SORT_FILTER_SPECS,
    apply_date_range,
    apply_sort,
    build_filter_fields,
    get_filter_param,
    has_active_filters,
    redirect_preserving_filters,
)
from apps.core.mixins import ProfessorCourseMixin, ProfessorRequiredMixin
from apps.questions.forms import (
    ExplanationStepFormSet,
    QuestionEditForm,
    SimplifiedQuestionChoiceFormSet,
    TopicForm,
)
from apps.questions.models import ExcludedQuestion, Question, Subject, Topic
from apps.questions.services import (
    activate_question,
    build_steps_from_post,
    create_question,
    deactivate_question,
    exclude_stem_from_generation,
    find_duplicate_question,
    generation_fit_meta,
    mistake_student_threshold,
    question_feedback_summary,
    update_question,
)
from apps.questions.validation import validate_question_for_submit
from apps.questions.views_curriculum import (
    CurriculumTopicsView,
)
from apps.questions.views_curriculum import (
    ProfessorCurriculumSubjectsView as ProfessorCurriculumSubjectsAPI,
)
from apps.users.assignment_services import (
    get_assigned_subjects_queryset,
    get_or_create_catalog_course,
    get_professor_course_queryset,
    professor_can_access_course,
    professor_can_access_subject,
)
from apps.users.models import Course, User


class QuestionListView(ProfessorCourseMixin, ListView):
    model = Question

    template_name = "professor/questions/list.html"

    context_object_name = "questions"

    paginate_by = 10

    def get_queryset(self):

        course_subject = _subject_for_course(self.course)
        queryset = Question.objects.select_related(
            "topic", "topic__subject", "validated_by"
        ).annotate(
            mistake_count=Count("mistake_records"),
            distinct_student_mistake_count=Count(
                "mistake_records__student_id", distinct=True
            ),
        )
        if course_subject:
            queryset = queryset.filter(topic__subject=course_subject)
        else:
            queryset = queryset.none()
        queryset = apply_date_range(queryset, self.request, "created")
        queryset = apply_sort(
            queryset,
            self.request,
            newest_field="-created",
            oldest_field="created",
        )

        search = get_filter_param(self.request, "q")
        if search:
            queryset = queryset.filter(stem__icontains=search)

        topic_id = get_filter_param(self.request, "topic")
        if topic_id.isdigit():
            queryset = queryset.filter(topic_id=int(topic_id))

        subject_id = get_filter_param(self.request, "subject")
        if subject_id.isdigit():
            queryset = queryset.filter(topic__subject_id=int(subject_id))

        difficulty = get_filter_param(self.request, "difficulty")
        if difficulty in Question.Difficulty.values:
            queryset = queryset.filter(difficulty=difficulty)

        question_type = get_filter_param(self.request, "type")
        if question_type in Question.QuestionType.values:
            queryset = queryset.filter(question_type=question_type)

        active = get_filter_param(self.request, "active")
        if active == "yes":
            queryset = queryset.filter(is_active=True)
        elif active == "no":
            queryset = queryset.filter(is_active=False)

        if get_filter_param(self.request, "recent") == "1":
            queryset = queryset.filter(created__gte=timezone.now() - timedelta(days=7))

        # Saved questions list excludes drafts (shown in Needs review).
        queryset = queryset.exclude(status=Question.Status.DRAFT)

        return queryset

    def get_context_data(self, **kwargs):

        context = super().get_context_data(**kwargs)

        context["active_tab"] = "questions"
        context["ai_provider_label"] = get_ai_provider_label()
        context["mistake_student_threshold"] = mistake_student_threshold()
        course_subject = _subject_for_course(self.course)
        q_labels = _question_q_labels_for_subject(course_subject)
        for question in context["questions"]:
            question.q_label = q_labels.get(question.pk, "")
        topics = topics_for_course_subject(self.course, self.request.user)
        context["course_subject"] = course_subject
        filter_names = ["q", "topic", "difficulty", "active", "recent", "sort"]
        context["filter_form_fields"] = build_filter_fields(
            self.request,
            [
                {
                    "type": "search",
                    "name": "q",
                    "label": "Search",
                    "placeholder": "Question stem text",
                },
                {
                    "type": "select",
                    "name": "topic",
                    "label": "Topic",
                    "choices": [(str(topic.pk), topic.name) for topic in topics],
                },
                {
                    "type": "select",
                    "name": "difficulty",
                    "label": "Difficulty",
                    "choices": Question.Difficulty.choices,
                },
                {
                    "type": "select",
                    "name": "active",
                    "label": "Status",
                    "choices": [
                        ("yes", "Active"),
                        ("no", "Inactive"),
                    ],
                },
                {
                    "type": "sort",
                    "name": "sort",
                    "label": "Sort",
                    "choices": [
                        ("newest", "Newest first"),
                        ("oldest", "Oldest first"),
                    ],
                },
            ],
        )
        context["filter_has_active"] = has_active_filters(self.request, filter_names)
        context["filter_bar_compact"] = True
        context["filter_preserve_params"] = (
            [("recent", "1")] if get_filter_param(self.request, "recent") == "1" else []
        )
        context["filter_bar_single_row"] = True

        base_qs = Question.objects.all()
        if course_subject:
            base_qs = base_qs.filter(topic__subject=course_subject)
        else:
            base_qs = base_qs.none()
        context["question_total_count"] = base_qs.count()
        context["draft_count"] = base_qs.filter(status=Question.Status.DRAFT).count()
        context["saved_count"] = base_qs.exclude(status=Question.Status.DRAFT).count()
        context["recent_count"] = (
            base_qs.exclude(status=Question.Status.DRAFT)
            .filter(created__gte=timezone.now() - timedelta(days=7))
            .count()
        )
        context["difficulty_counts"] = {
            "all": context["saved_count"],
            "easy": base_qs.filter(
                status=Question.Status.APPROVED,
                difficulty=Question.Difficulty.EASY,
            ).count(),
            "medium": base_qs.filter(
                status=Question.Status.APPROVED,
                difficulty=Question.Difficulty.MEDIUM,
            ).count(),
            "hard": base_qs.filter(
                status=Question.Status.APPROVED,
                difficulty=Question.Difficulty.HARD,
            ).count(),
        }

        # Context for question modals rendered on the list page
        from apps.questions.forms import (
            ExplanationStepFormSet,
            QuestionEditForm,
            SimplifiedQuestionChoiceFormSet,
        )
        from apps.questions.views_materials import _bsed_subjects_queryset

        context["form"] = QuestionEditForm(program=self.course.program)
        context["choice_formset"] = SimplifiedQuestionChoiceFormSet()
        context["step_formset"] = ExplanationStepFormSet(prefix="steps")
        context["difficulty_choices"] = [
            (Question.Difficulty.EASY, "Beginner"),
            (Question.Difficulty.MEDIUM, "Intermediate"),
            (Question.Difficulty.HARD, "Advanced"),
        ]
        context["topic_choices"] = topics
        context["subject_id"] = course_subject.pk if course_subject else ""
        context["subject_options"] = [
            {"subject": s, "label": f"{s.code} — {s.name}"}
            for s in _bsed_subjects_queryset()
        ]
        context["adaptive_explanation"] = {
            "what_went_wrong": "",
            "why": "",
            "quick_check": "",
            "remember": "",
            "worked_example": "",
        }
        context["question"] = None
        context["needs_revision"] = False
        context["regenerate_url"] = ""

        return context


class QuestionCreateView(ProfessorCourseMixin, CreateView):
    model = Question

    form_class = QuestionEditForm

    template_name = "professor/questions/modal_create.html"

    def get_form_kwargs(self):

        kwargs = super().get_form_kwargs()

        kwargs["program"] = self.course.program

        return kwargs

    def get_context_data(self, **kwargs):

        context = super().get_context_data(**kwargs)

        if self.request.POST:
            context["choice_formset"] = SimplifiedQuestionChoiceFormSet(
                self.request.POST
            )
            context["step_formset"] = ExplanationStepFormSet(
                self.request.POST, prefix="steps"
            )
        else:
            context["choice_formset"] = SimplifiedQuestionChoiceFormSet()
            context["step_formset"] = ExplanationStepFormSet(prefix="steps")

        context["active_tab"] = "questions"

        context["form_title"] = "Create Question"

        context["is_edit"] = False

        context["mistake_count"] = 0

        from apps.questions.services import clean_adaptive_explanation

        context["adaptive_explanation"] = clean_adaptive_explanation({})

        context.update(_editor_shell_context(self.course, "Create question"))
        context["difficulty_choices"] = [
            (Question.Difficulty.EASY, "Beginner"),
            (Question.Difficulty.MEDIUM, "Intermediate"),
            (Question.Difficulty.HARD, "Advanced"),
        ]
        course_subject = _subject_for_course(self.course)
        context["topic_choices"] = topics_for_course_subject(
            self.course, self.request.user
        )
        context["subject_id"] = course_subject.pk if course_subject else ""
        from apps.questions.views_materials import _bsed_subjects_queryset

        context["subject_options"] = [
            {"subject": s, "label": f"{s.code} — {s.name}"}
            for s in _bsed_subjects_queryset()
        ]
        context["modal_id"] = "question-modal-add"
        context["modal_title"] = "Add questions"
        context["modal_action_label"] = "Save all"

        return context

    def form_valid(self, form):

        context = self.get_context_data()

        choice_formset = context["choice_formset"]
        step_formset = context["step_formset"]
        qtype = form.cleaned_data.get("question_type") or Question.QuestionType.MCQ

        if qtype == Question.QuestionType.MCQ and not choice_formset.is_valid():
            return self.form_invalid(form)
        if not step_formset.is_valid():
            return self.form_invalid(form)

        from apps.questions.services import adaptive_explanation_from_post

        self.object = form.save(commit=False)
        self.object.question_type = qtype
        self.object.status = Question.Status.DRAFT
        self.object.proposed_by = self.request.user
        self.object.explanation_status = "draft"
        self.object.is_active = False
        if qtype != Question.QuestionType.MCQ:
            self.object.correct_answer = None
        self.object.adaptive_explanation = adaptive_explanation_from_post(
            self.request.POST
        )
        from apps.questions.services import adaptive_explanation_has_content

        if adaptive_explanation_has_content(self.object.adaptive_explanation):
            self.object.adaptive_explanation_source = "faculty"

        self.object.save()

        if qtype == Question.QuestionType.MCQ:
            choice_formset.instance = self.object
            choice_formset.save()
        else:
            self.object.choices.all().delete()

        step_formset.instance = self.object
        step_formset.save()

        from apps.core.audit import log_audit_event
        from apps.core.models import AuditLog

        messages.success(
            self.request,
            "Question saved as draft. Publish it from the question list when ready.",
        )

        log_audit_event(
            self.request.user,
            AuditLog.Action.QUESTION_CREATE,
            message=f"Created question #{self.object.pk}",
            target_type="Question",
            target_id=self.object.pk,
        )

        return redirect(self.get_success_url())

    def get_success_url(self):

        return reverse(
            "analytics_professor:question_list", kwargs={"course_pk": self.course.pk}
        )


class QuestionUpdateView(ProfessorCourseMixin, UpdateView):
    model = Question

    form_class = QuestionEditForm

    template_name = "professor/questions/modal_edit.html"

    pk_url_kwarg = "question_pk"

    def get_queryset(self):

        return Question.objects.filter(topic__subject__program=self.course.program)

    def get_form_kwargs(self):

        kwargs = super().get_form_kwargs()

        kwargs["program"] = self.course.program

        return kwargs

    def get_context_data(self, **kwargs):

        context = super().get_context_data(**kwargs)

        if self.request.POST:
            context["choice_formset"] = SimplifiedQuestionChoiceFormSet(
                self.request.POST, instance=self.object
            )
            context["step_formset"] = ExplanationStepFormSet(
                self.request.POST, instance=self.object, prefix="steps"
            )
        else:
            context["choice_formset"] = SimplifiedQuestionChoiceFormSet(
                instance=self.object
            )
            context["step_formset"] = ExplanationStepFormSet(
                instance=self.object, prefix="steps"
            )

        context["active_tab"] = "questions"

        context["form_title"] = "Edit Question"

        context["is_edit"] = True

        from apps.questions.services import (
            prefill_adaptive_explanation,
            question_feedback_summary,
        )

        feedback = question_feedback_summary(self.object)
        context["mistake_count"] = feedback["total_mistakes"]
        context["distinct_student_mistake_count"] = feedback["unique_students"]
        context["mistake_student_threshold"] = feedback["threshold"]
        context["needs_revision"] = feedback["needs_revision"]
        context["feedback_summary"] = feedback
        context["adaptive_explanation"] = prefill_adaptive_explanation(self.object)
        context["regenerate_url"] = reverse(
            "analytics_professor:question_regenerate",
            kwargs={
                "course_pk": self.course.pk,
                "question_pk": self.object.pk,
            },
        )

        context.update(_editor_shell_context(self.course, "Edit question"))
        context["difficulty_choices"] = [
            (Question.Difficulty.EASY, "Beginner"),
            (Question.Difficulty.MEDIUM, "Intermediate"),
            (Question.Difficulty.HARD, "Advanced"),
        ]
        context["topic_choices"] = topics_for_course_subject(
            self.course, self.request.user
        )
        from apps.questions.views_materials import _bsed_subjects_queryset

        context["subject_options"] = [
            {"subject": s, "label": f"{s.code} — {s.name}"}
            for s in _bsed_subjects_queryset()
        ]

        return context

    def form_valid(self, form):

        context = self.get_context_data()

        choice_formset = context["choice_formset"]
        step_formset = context["step_formset"]
        qtype = form.cleaned_data.get("question_type") or Question.QuestionType.MCQ

        if qtype == Question.QuestionType.MCQ and not choice_formset.is_valid():
            return self.form_invalid(form)
        if not step_formset.is_valid():
            return self.form_invalid(form)

        from apps.questions.services import adaptive_explanation_from_post

        self.object = form.save(commit=False)
        self.object.question_type = qtype
        if qtype != Question.QuestionType.MCQ:
            self.object.correct_answer = None
        self.object.adaptive_explanation = adaptive_explanation_from_post(
            self.request.POST
        )
        from apps.questions.services import adaptive_explanation_has_content

        if adaptive_explanation_has_content(self.object.adaptive_explanation):
            self.object.adaptive_explanation_source = "faculty"
        self.object.save()

        if qtype == Question.QuestionType.MCQ:
            choice_formset.instance = self.object
            choice_formset.save()
        else:
            self.object.choices.all().delete()

        step_formset.instance = self.object
        step_formset.save()

        from apps.core.audit import log_audit_event
        from apps.core.models import AuditLog

        log_audit_event(
            self.request.user,
            AuditLog.Action.QUESTION_UPDATE,
            message=f"Updated question #{self.object.pk}",
            target_type="Question",
            target_id=self.object.pk,
        )

        if (
            self.object.status == Question.Status.APPROVED
            and self.object.explanation_steps.exists()
        ):
            from apps.questions.services import approve_question_explanations

            approve_question_explanations(self.object, self.request.user)
            messages.success(
                self.request,
                "Question updated; adaptive explanation and steps saved.",
            )
        else:
            messages.success(
                self.request,
                "Draft updated. Adaptive explanation and steps saved.",
            )

        return redirect(self.get_success_url())

    def get_success_url(self):

        return reverse(
            "analytics_professor:question_list", kwargs={"course_pk": self.course.pk}
        )


class QuestionDeleteView(ProfessorCourseMixin, DeleteView):
    model = Question

    template_name = "professor/questions/confirm_delete.html"

    pk_url_kwarg = "question_pk"

    def get_queryset(self):

        return Question.objects.filter(topic__subject__program=self.course.program)

    def form_valid(self, form):

        deactivate_question(self.object)

        exclude_stem_from_generation(
            topic_id=self.object.topic_id,
            stem=self.object.stem,
            excluded_by=self.request.user,
        )

        messages.success(self.request, "Question deactivated.")

        return redirect(self.get_success_url())

    def get_success_url(self):

        return reverse(
            "analytics_professor:question_list", kwargs={"course_pk": self.course.pk}
        )

    def get_context_data(self, **kwargs):

        context = super().get_context_data(**kwargs)

        context["active_tab"] = "questions"

        return context


class QuestionToggleActiveView(ProfessorCourseMixin, View):
    def post(self, request, course_pk, question_pk):
        question = get_object_or_404(
            Question.objects.select_related("topic__subject"),
            pk=question_pk,
            topic__subject=_subject_for_course(self.course),
        )
        if question.is_active:
            deactivate_question(question)
            messages.success(request, "Question deactivated.")
        else:
            activate_question(question)
            messages.success(request, "Question activated.")
        return redirect("analytics_professor:question_list", course_pk=course_pk)


class QuestionDraftRemoveView(ProfessorCourseMixin, View):
    """Remember stems removed from the client-side batch draft.

    Draft questions live only in sessionStorage, so deletion there is not
    persisted anywhere. This endpoint records the removed stems as generation
    exclusions so AI never regenerates them for the topic.
    """

    def post(self, request, course_pk):
        from apps.questions.forms import QuestionDraftRemoveForm

        form = QuestionDraftRemoveForm(request.POST)
        if not form.is_valid():
            return JsonResponse({"error": "Invalid draft removal request."}, status=400)
        subject = _subject_for_course(self.course)
        if not subject:
            return JsonResponse(
                {"error": "Link a subject to this course first."}, status=400
            )
        topic = get_object_or_404(
            Topic,
            pk=form.cleaned_data["topic_id"],
            subject=subject,
        )
        excluded = 0
        for stem in form.cleaned_data["stems_json"]:
            if exclude_stem_from_generation(
                topic_id=topic.pk,
                stem=stem,
                excluded_by=request.user,
                reason=ExcludedQuestion.Reason.DRAFT_REMOVED,
            ):
                excluded += 1
        draft_ids = form.cleaned_data.get("draft_ids_json") or []
        deleted = 0
        if draft_ids:
            draft_qs = Question.objects.filter(
                pk__in=draft_ids,
                topic__subject=subject,
                status=Question.Status.DRAFT,
            )
            deleted = draft_qs.count()
            draft_qs.delete()
        return JsonResponse(
            {"topic_id": topic.pk, "excluded": excluded, "deleted": deleted}
        )


class QuestionPublishView(ProfessorCourseMixin, View):
    """Faculty expert attestation: publish a draft question for students."""

    def post(self, request, course_pk, question_pk):
        from apps.questions.services import publish_question_as_faculty

        subject = _subject_for_course(self.course)
        question = get_object_or_404(
            Question.objects.select_related("topic__subject"),
            pk=question_pk,
            topic__subject=subject,
        )
        if request.POST.get("faculty_attest") != "1":
            messages.error(
                request,
                "Confirm faculty attestation before publishing this question.",
            )
            return redirect(
                "analytics_professor:question_edit",
                course_pk=course_pk,
                question_pk=question_pk,
            )
        publish_question_as_faculty(
            question,
            request.user,
            approve_explanations=request.POST.get("approve_explanations") == "1",
        )
        messages.success(request, "Question published after faculty attestation.")
        return redirect("analytics_professor:question_list", course_pk=course_pk)


class QuestionBulkToggleActiveView(ProfessorCourseMixin, View):
    """Deactivate or reactivate every selected saved question."""

    def post(self, request, course_pk):
        from apps.core.audit import log_audit_event
        from apps.core.models import AuditLog

        subject = _subject_for_course(self.course)
        raw_ids = request.POST.getlist("question_ids")
        question_ids = [int(value) for value in raw_ids if value.isdigit()]
        action = request.POST.get("bulk_action", "deactivate")
        activate = action == "reactivate"

        questions = Question.objects.filter(pk__in=question_ids)
        if subject is not None:
            questions = questions.filter(topic__subject=subject)
        else:
            questions = questions.none()

        changed = 0
        for question in questions.iterator():
            if activate:
                activate_question(question)
            else:
                deactivate_question(question)
            changed += 1
            log_audit_event(
                request.user,
                AuditLog.Action.QUESTION_TOGGLE,
                message=(
                    f"Question #{question.pk} "
                    f"{'reactivated' if activate else 'deactivated'} in bulk"
                ),
                target_type="Question",
                target_id=question.pk,
            )

        if changed:
            messages.success(
                request,
                f"{changed} question{'s' if changed != 1 else ''} "
                f"{'reactivated' if activate else 'deactivated'}.",
            )
        else:
            messages.info(request, "No questions were selected.")
        return redirect_preserving_filters(
            request, "analytics_professor:question_list", course_pk=course_pk
        )


class QuestionSuggestDifficultyView(ProfessorCourseMixin, View):
    def post(self, request, course_pk):

        stem = request.POST.get("stem", "")

        current = request.POST.get("difficulty", Question.Difficulty.MEDIUM)

        suggested = get_difficulty_tagger().tag(stem, current)

        return render(
            request,
            "professor/questions/partials/difficulty_suggestion.html",
            {"difficulty": suggested},
        )


class ProfessorCurriculumSubjectsView(
    ProfessorCourseMixin, ProfessorCurriculumSubjectsAPI
):
    def get(self, request, course_pk):
        request.GET = request.GET.copy()
        request.GET["program"] = str(self.course.program_id)
        return super().get(request, program_slug=self.course.program.slug)


class ProfessorCurriculumTopicsView(ProfessorCourseMixin, CurriculumTopicsView):
    def get(self, request, course_pk):
        return super().get(request)


@method_decorator(xframe_options_sameorigin, name="dispatch")
class QuestionBatchEditView(ProfessorCourseMixin, View):
    """Dedicated edit page for a batch draft question (client-side sessionStorage)."""

    template_name = "professor/questions/batch_question_edit.html"

    def get(self, request, course_pk, question_index):
        batch_url = reverse(
            "analytics_professor:question_create", kwargs={"course_pk": course_pk}
        )
        embed_mode = request.GET.get("embed") == "1"
        if embed_mode:
            batch_url = f"{batch_url}?embed=1"
        overlay_url = (
            reverse(
                "analytics_professor:question_list",
                kwargs={"course_pk": course_pk},
            )
            + "?batch=open"
        )
        context = {
            "course": self.course,
            "active_tab": "questions",
            "form_title": "Edit Question",
            "question_index": question_index,
            "question_number": question_index + 1,
            # The draft itself lives in sessionStorage; the page patches the
            # real total in on load.
            "total_questions": None,
            "embed_mode": embed_mode,
            "batch_editor_url": batch_url,
            # A standalone editor returns to the reopenable list overlay. The
            # embedded editor must stay on a frameable page instead.
            "batch_overlay_url": overlay_url,
        }
        context.update(
            _editor_shell_context(
                self.course,
                "Edit question",
                back_label="Back to batch editor",
                cancel_url=batch_url if embed_mode else overlay_url,
                breadcrumbs=[
                    {"label": self.course.code, "url": batch_url},
                    {"label": "Add Questions", "url": batch_url},
                    {"label": "Edit", "url": None},
                ],
            )
        )
        return render(request, self.template_name, context)


def _draft_batch_payload(question: Question) -> dict:
    """Serialize a saved DB draft into the client batch row shape."""
    choices = list(question.choices.all())
    choice_map = {choice.label: choice.text for choice in choices}
    correct = next((c.label for c in choices if c.is_correct), "A")
    steps = [
        step.content
        for step in question.explanation_steps.all()
        if step.content.strip()
    ]
    adaptive = question.adaptive_explanation
    return {
        "draft_id": question.pk,
        "topic_id": question.topic_id,
        "stem": question.stem,
        "correct": correct,
        "concept": question.concept_tag,
        "difficulty": question.difficulty,
        "question_type": question.question_type,
        "expected_answer": question.expected_answer,
        "ai_generated": False,
        "faculty_attest": False,
        "solution_summary": "",
        "steps": steps,
        "adaptive_explanation": adaptive if isinstance(adaptive, dict) else {},
        "choices": {label: choice_map.get(label, "") for label in ("A", "B", "C", "D")},
        "validation": None,
    }


def _batch_saved_embed_response(url: str) -> HttpResponse:
    """Frame-safe success handoff for the batch modal iframe.

    The question list is protected by X-Frame-Options: DENY, so redirecting
    the iframe there renders Chrome's "refused to connect" page. Navigate the
    top-level window instead.
    """
    import json

    from django.utils.html import escape

    return HttpResponse(
        "<!doctype html><html><body>"
        f'<p>Questions saved. <a href="{escape(url)}" target="_top">'
        "Continue to the question bank</a>.</p>"
        f"<script>window.top.location.replace({json.dumps(url)});</script>"
        "</body></html>",
        content_type="text/html",
    )


@method_decorator(xframe_options_sameorigin, name="dispatch")
class QuestionBatchCreateView(ProfessorCourseMixin, View):
    """Batch question builder with AI generate/validate workflow."""

    template_name = "professor/questions/batch_form.html"

    def get_context_data(self):
        from apps.ai.material_services import ready_documents_for_course

        topics = topics_for_course_section(self.course, self.request.user)
        subject = _subject_for_course(self.course)
        saved_drafts_qs = Question.objects.none()
        if subject is not None:
            saved_drafts_qs = (
                Question.objects.filter(
                    topic__subject=subject,
                    status=Question.Status.DRAFT,
                )
                .select_related("topic")
                .prefetch_related("choices", "explanation_steps")
                .order_by("-modified", "-pk")
            )
        draft_batch_questions = [
            _draft_batch_payload(question) for question in saved_drafts_qs[:50]
        ]
        submitted_stems = []
        if subject is not None:
            submitted_stems = list(
                Question.objects.filter(topic__subject=subject)
                .exclude(status=Question.Status.DRAFT)
                .values_list("stem", flat=True)
            )
        return {
            "course": self.course,
            "active_tab": "questions",
            "form_title": "Add Questions",
            "topics": topics,
            "course_subject": subject,
            "learning_documents": ready_documents_for_course(self.course.pk),
            "draft_batch_questions": draft_batch_questions,
            "submitted_stems": submitted_stems,
            "difficulty_choices": [
                (Question.Difficulty.EASY, "Beginner"),
                (Question.Difficulty.MEDIUM, "Intermediate"),
                (Question.Difficulty.HARD, "Advanced"),
            ],
            "question_type_choices": list(Question.AUTHORABLE_QUESTION_TYPE_CHOICES),
            "ai_provider_label": get_ai_provider_label(),
            "embed_mode": (
                self.request.GET.get("embed") == "1"
                or self.request.POST.get("embed") == "1"
            ),
        }

    def get(self, request, course_pk):
        return render(request, self.template_name, self.get_context_data())

    def post(self, request, course_pk):
        difficulty = request.POST.get("difficulty", Question.Difficulty.MEDIUM)
        subject = _subject_for_course(self.course)

        try:
            count = int(request.POST.get("question_count", 0))
        except (TypeError, ValueError):
            count = 0

        topics = list(topics_for_course_section(self.course, request.user))
        topic_by_id = {str(item.pk): item for item in topics}
        # Saved drafts can carry a topic that is not in the top-level picker
        # (for example a sub-topic). Keep those rows on their saved topic.
        if subject is not None and professor_can_access_subject(
            request.user, subject, course=self.course
        ):
            for item in Topic.objects.filter(subject=subject):
                topic_by_id.setdefault(str(item.pk), item)

        topic_id = (request.POST.get("topic") or "").strip()
        topic = topic_by_id.get(topic_id)
        if topic is None:
            # Submitting existing drafts must not require the generation setup.
            # Fall back to the first row topic so faculty can submit immediately.
            for index in range(count):
                row_topic_id = request.POST.get(f"topic_id_{index}", "").strip()
                if row_topic_id in topic_by_id:
                    topic = topic_by_id[row_topic_id]
                    break
        if not topic:
            messages.error(request, "Select a valid topic before submitting.")
            return render(request, self.template_name, self.get_context_data())

        created = 0
        skipped_invalid = 0
        skipped_duplicates: list[str] = []
        seen_stems: set[str] = set()
        explanation_question_ids: list[int] = []
        published_ids: list[int] = []

        from apps.questions.services import publish_question_as_faculty

        valid_difficulties = {c.value for c in Question.Difficulty}
        valid_types = set(Question.AUTHORABLE_QUESTION_TYPES)

        for index in range(count):
            stem = request.POST.get(f"stem_{index}", "").strip()
            if not stem:
                continue
            draft_id_raw = request.POST.get(f"draft_id_{index}", "").strip()
            existing_draft = None
            if draft_id_raw:
                if not draft_id_raw.isdigit():
                    skipped_invalid += 1
                    continue
                existing_draft = Question.objects.filter(
                    pk=int(draft_id_raw),
                    topic__subject=subject,
                    status=Question.Status.DRAFT,
                ).first()
                if existing_draft is None:
                    skipped_invalid += 1
                    continue
            row_topic = topic_by_id.get(
                request.POST.get(f"topic_id_{index}", "").strip(), topic
            )
            concept_tag = request.POST.get(f"concept_tag_{index}", "").strip()
            question_type = request.POST.get(
                f"question_type_{index}", Question.QuestionType.MCQ
            )
            if question_type not in valid_types:
                question_type = Question.QuestionType.MCQ
            expected_answer = request.POST.get(f"expected_answer_{index}", "").strip()
            skip_ai_gate = request.POST.get(f"ai_generated_{index}", "") == "1"
            correct_label = request.POST.get(f"correct_{index}", "A").upper()
            row_difficulty = request.POST.get(f"difficulty_{index}", difficulty)
            if row_difficulty not in valid_difficulties:
                row_difficulty = (
                    difficulty
                    if difficulty in valid_difficulties
                    else Question.Difficulty.MEDIUM
                )
            choices_data = []
            if question_type == Question.QuestionType.MCQ:
                for label in ("A", "B", "C", "D"):
                    text = request.POST.get(f"choice_{index}_{label}", "").strip()
                    if text:
                        choices_data.append(
                            {
                                "label": label,
                                "text": text,
                                "is_correct": label == correct_label,
                            }
                        )

            validation = validate_question_for_submit(
                stem,
                choices_data,
                row_topic,
                row_difficulty,
                correct_label,
                ai_enabled=False,
                question_type=question_type,
                expected_answer=expected_answer,
            )
            if not validation.get("is_valid"):
                skipped_invalid += 1
                continue

            normalized = find_duplicate_question(
                row_topic.pk,
                stem,
                exclude_pk=existing_draft.pk if existing_draft else None,
            )
            if normalized:
                skipped_duplicates.append(stem[:60])
                continue

            from apps.questions.services import normalize_stem

            stem_key = normalize_stem(stem)
            if stem_key in seen_stems:
                skipped_duplicates.append(stem[:60])
                continue
            seen_stems.add(stem_key)

            steps_raw = request.POST.get(f"steps_{index}", "")
            solution_summary = request.POST.get(f"solution_summary_{index}", "")
            faculty_attest = request.POST.get(f"faculty_attest_{index}") == "1"
            adaptive_raw = request.POST.get(f"adaptive_explanation_{index}", "")
            from apps.questions.services import clean_adaptive_explanation

            adaptive_explanation: dict = {}
            if adaptive_raw.strip():
                import json

                try:
                    parsed = json.loads(adaptive_raw)
                    if isinstance(parsed, dict):
                        adaptive_explanation = clean_adaptive_explanation(parsed)
                except (json.JSONDecodeError, TypeError):
                    adaptive_explanation = {}
            # AI drafts defer explanations to a background job; do not invent
            # steps from concept_tag alone.
            if skip_ai_gate and not steps_raw.strip() and not solution_summary.strip():
                steps = []
            else:
                steps = build_steps_from_post(
                    steps_raw,
                    concept_tag=concept_tag,
                    solution_summary=solution_summary,
                )
            question_payload = {
                "topic": row_topic,
                "difficulty": row_difficulty,
                "question_type": question_type,
                "stem": stem,
                "concept_tag": concept_tag,
                "expected_answer": (
                    expected_answer
                    if question_type != Question.QuestionType.MCQ
                    else ""
                ),
                "is_active": faculty_attest,
                "status": Question.Status.DRAFT,
                "proposed_by": request.user,
                "explanation_status": "draft",
                "adaptive_explanation": adaptive_explanation,
                "adaptive_explanation_source": (
                    "faculty"
                    if adaptive_explanation
                    and any(str(v or "").strip() for v in adaptive_explanation.values())
                    else ""
                ),
            }

            if existing_draft is not None:
                question = update_question(
                    existing_draft,
                    question_payload,
                    choices_data if question_type == Question.QuestionType.MCQ else [],
                    steps,
                )
            else:
                question = create_question(
                    question_payload,
                    choices_data if question_type == Question.QuestionType.MCQ else [],
                    steps,
                )
            if faculty_attest:
                publish_question_as_faculty(
                    question,
                    request.user,
                    approve_explanations=True,
                )
                published_ids.append(question.pk)
            if skip_ai_gate and not steps:
                explanation_question_ids.append(question.pk)
            # ai_generated flag is client-side only (skip_ai_gate used at validate time)
            _ = skip_ai_gate
            from apps.core.audit import log_audit_event
            from apps.core.models import AuditLog

            log_audit_event(
                request.user,
                (
                    AuditLog.Action.QUESTION_UPDATE
                    if existing_draft is not None
                    else AuditLog.Action.QUESTION_CREATE
                ),
                message=(
                    f"{'Updated' if existing_draft is not None else 'Created'} "
                    f"question #{question.pk}"
                ),
                target_type="Question",
                target_id=question.pk,
            )
            created += 1

        if skipped_invalid:
            messages.error(
                request,
                f"Skipped {skipped_invalid} invalid question(s). Fix and validate before submitting.",
            )
        if skipped_duplicates:
            messages.warning(
                request,
                "Skipped duplicate question(s) already in the bank or queue: "
                + "; ".join(skipped_duplicates[:3])
                + ("…" if len(skipped_duplicates) > 3 else ""),
            )
        if created:
            explanation_job = None
            if explanation_question_ids:
                from apps.ai.job_services import start_explanation_generation_job

                explanation_job = start_explanation_generation_job(
                    user=request.user,
                    course_id=self.course.pk,
                    topic_id=topic.pk,
                    question_ids=explanation_question_ids,
                )
            if explanation_job:
                messages.success(
                    request,
                    f"Saved {created} question(s). Explanations are generating in the background.",
                )
            elif published_ids:
                messages.success(
                    request,
                    f"Published {len(published_ids)} question(s) after faculty attestation.",
                )
            else:
                messages.success(
                    request,
                    f"Saved {created} draft question(s). Attest and publish when ready for students.",
                )
            target = reverse(
                "analytics_professor:question_list",
                kwargs={"course_pk": self.course.pk},
            )
            if request.POST.get("embed") == "1":
                return _batch_saved_embed_response(target)
            return redirect(target)
        if not skipped_invalid and not skipped_duplicates:
            messages.warning(
                request, "No questions were saved. Add at least one complete question."
            )
        return render(request, self.template_name, self.get_context_data())


class QuestionCSVImportView(ProfessorCourseMixin, View):
    """Import questions from a CSV file on the Add Questions screen."""

    def post(self, request, course_pk):
        from apps.core.audit import log_audit_event
        from apps.core.models import AuditLog
        from apps.questions.import_services import (
            ImportFormatError,
            import_questions_from_csv,
        )

        uploaded = request.FILES.get("csv_file")
        if not uploaded:
            return JsonResponse({"error": "Upload a CSV file to import."}, status=400)

        subject = _subject_for_course(self.course)
        if not subject:
            return JsonResponse(
                {"error": "Link a subject to this course before importing."},
                status=400,
            )

        try:
            summary = import_questions_from_csv(
                uploaded,
                subject=subject,
                professor=request.user,
            )
        except ImportFormatError as exc:
            return JsonResponse({"error": str(exc)}, status=400)

        if summary.created:
            log_audit_event(
                request.user,
                AuditLog.Action.QUESTION_CREATE,
                message=f"Imported {summary.created} question(s) from CSV",
                target_type="Question",
                target_id=subject.pk,
            )
            messages.success(
                request,
                f"Imported {summary.created} question(s) from CSV.",
            )
        if summary.skipped_invalid:
            messages.warning(
                request,
                f"Skipped {summary.skipped_invalid} invalid row(s). Check the import summary.",
            )
        if summary.skipped_duplicates:
            messages.warning(
                request,
                f"Skipped {summary.skipped_duplicates} duplicate row(s).",
            )

        payload = summary.to_dict()
        payload["redirect_url"] = reverse(
            "analytics_professor:question_list",
            kwargs={"course_pk": self.course.pk},
        )
        return JsonResponse(payload)


def _hub_course_options(professor):
    """Course options for the top-level Add Questions filter."""
    subjects = (
        Subject.objects.filter(program__slug=User.HomeDegreeProgram.BSED_MATH)
        .select_related("program", "year_level")
        .order_by("year_level__order", "semester", "code")
    )
    options = []
    for subject in subjects:
        course = get_or_create_catalog_course(professor, subject)
        options.append(
            {
                "course": course,
                "subject": subject,
                "label": f"{subject.code} — {subject.name}",
            }
        )
    return options


class QuestionAddHubView(ProfessorRequiredMixin, View):
    """Top-level Add Questions entry with course-subject filter."""

    template_name = "professor/questions/batch_form.html"

    def get(self, request):
        course_options = _hub_course_options(request.user)
        course_pk = request.GET.get("course", "")
        if course_pk.isdigit():
            course = get_object_or_404(Course, pk=int(course_pk))
            if not professor_can_access_course(request.user, course):
                raise Http404()
            batch_view = QuestionBatchCreateView()
            batch_view.request = request
            batch_view.course = course
            batch_view.kwargs = {"course_pk": course.pk}
            context = batch_view.get_context_data()
            context.update(
                {
                    "hub_mode": True,
                    "hub_subject_selected": True,
                    "form_action": reverse(
                        "analytics_professor:question_create",
                        kwargs={"course_pk": course.pk},
                    ),
                    "course_options": course_options,
                    "selected_course_pk": course.pk,
                }
            )
            return render(request, self.template_name, context)

        return render(
            request,
            self.template_name,
            {
                "hub_mode": True,
                "hub_subject_selected": False,
                "form_title": "Add Questions",
                "form_action": "#",
                "course": None,
                "topics": [],
                "course_subject": None,
                "difficulty_choices": [
                    (Question.Difficulty.EASY, "Beginner"),
                    (Question.Difficulty.MEDIUM, "Intermediate"),
                    (Question.Difficulty.HARD, "Advanced"),
                ],
                "question_type_choices": list(
                    Question.AUTHORABLE_QUESTION_TYPE_CHOICES
                ),
                "course_options": course_options,
                "selected_course_pk": None,
                "learning_documents": [],
                "ai_provider_label": get_ai_provider_label(),
            },
        )


class QuestionAIGenerateView(ProfessorCourseMixin, View):
    """Enqueue AI question generation and return a job id for polling."""

    def post(self, request, course_pk):
        from apps.ai.job_services import start_question_generation_job
        from apps.ai.retrieval import (
            retrieve_material_for_topic,
            sample_material_for_relevance,
        )
        from apps.ai.source_extract import SourceMaterialError
        from apps.ai.subject_relevance import assess_subject_relevance

        valid_difficulties = set(Question.Difficulty.values)
        raw_difficulties = [
            str(raw or "").strip().lower() for raw in request.POST.getlist("difficulty")
        ]
        if "auto" in raw_difficulties:
            # "AI decides": the model distributes difficulty itself per item
            # instead of pre-splitting the count across bands.
            difficulty = "auto"
        else:
            difficulties: list[str] = []
            for raw in request.POST.getlist("difficulty"):
                for part in str(raw or "").split(","):
                    code = part.strip()
                    if code in valid_difficulties and code not in difficulties:
                        difficulties.append(code)
            if not difficulties:
                return JsonResponse(
                    {"error": "Select at least one difficulty before generating."},
                    status=400,
                )
            # Cap at three bands (UI allows 1–3); store comma-joined for the job.
            difficulties = difficulties[:3]
            difficulty = ",".join(difficulties)
        question_type = Question.QuestionType.MCQ
        try:
            count = int(request.POST.get("count") or 3)
        except (TypeError, ValueError):
            count = 3
        from django.conf import settings as django_settings

        max_count = int(getattr(django_settings, "AI_GENERATION_MAX_COUNT", 50) or 50)
        count = max(1, count)
        if max_count > 0:
            count = min(count, max_count)
        # The count field applies to each selected difficulty band. Keep the
        # job's stored count as the total so progress and result truncation
        # still use one consistent number.
        difficulty_count = 1 if difficulty == "auto" else len(difficulties)
        per_difficulty_count = count
        if difficulty != "auto":
            count = per_difficulty_count * difficulty_count
            if max_count > 0 and count > max_count:
                per_difficulty_count = max(1, max_count // difficulty_count)
                count = per_difficulty_count * difficulty_count

        subject = _subject_for_course(self.course)
        if not subject:
            return JsonResponse(
                {"error": "Link a subject to this course before generating."},
                status=400,
            )
        uploaded = request.FILES.get("source_file")
        library_id = request.POST.get("learning_document_id") or request.POST.get(
            "material"
        )
        document = None
        if library_id:
            from apps.ai.models import LearningDocument

            document = LearningDocument.objects.filter(
                pk=library_id,
                course_id=self.course.pk,
                status=LearningDocument.Status.READY,
                is_archived=False,
            ).first()
            if document is None:
                return JsonResponse(
                    {
                        "error": "Selected learning material was not found or is not ready."
                    },
                    status=400,
                )
        elif uploaded:
            from apps.ai.material_services import ingest_course_material
            from apps.questions.views_materials import (
                _extract_upload_pages,
                _relevance_rejection,
                _upload_too_large,
            )

            size_error = _upload_too_large(uploaded)
            if size_error:
                return JsonResponse({"error": size_error}, status=400)
            pages, extraction_error = _extract_upload_pages(uploaded)
            relevance_error = _relevance_rejection(subject, pages)
            if relevance_error:
                return JsonResponse({"error": relevance_error}, status=400)
            try:
                document = ingest_course_material(
                    uploaded_file=uploaded,
                    course_id=self.course.pk,
                    user=request.user,
                    subject=subject,
                    pages=pages,
                    extraction_error=extraction_error,
                )
            except SourceMaterialError as exc:
                return JsonResponse({"error": str(exc)}, status=400)
        else:
            return JsonResponse(
                {
                    "error": "Upload a module or pick a saved learning material to generate questions."
                },
                status=400,
            )

        topics = list(
            topics_for_course_section(self.course, request.user).select_related(
                "subject"
            )
        )
        # A newly created course subject can still point at a material whose
        # subject already has topics. Reuse those topics instead of blocking
        # generation before the saved material is even resolved.
        if not topics and document is not None and document.subject_id:
            topics = list(
                Topic.objects.filter(subject=document.subject, parent__isnull=True)
                .select_related("subject")
                .order_by("name")
            )
        if not topics:
            # No topic validation: auto-create one from the uploaded material
            # so generation can proceed under the course subject.
            auto_name = (
                (getattr(document, "display_title", "") or "").strip()[:200]
                or f"{subject.code} module"
            )
            auto_topic, _ = Topic.objects.get_or_create(
                subject=subject, name=auto_name
            )
            topics = [auto_topic]

        sample = sample_material_for_relevance(document)
        relevance = assess_subject_relevance(sample, subject, topics)
        relevance_warning = ""
        if not relevance["related"]:
            relevance_warning = (
                relevance.get("reason")
                or "The module is not a close match for this course subject."
            )
            relevance_warning = (
                f"{relevance_warning} Questions will be generated from the "
                "selected course topic instead."
            )

        topic_id = relevance.get("matched_topic_id") or request.POST.get("topic")
        try:
            topic_id = int(topic_id) if topic_id is not None else None
        except (TypeError, ValueError):
            topic_id = None
        topic = (
            next((t for t in topics if t.pk == topic_id), None) if topic_id else None
        )
        if topic is None:
            topic = topics[0]

        source_material = ""
        if not relevance_warning:
            source_material = retrieve_material_for_topic(
                document=document, topic=topic
            )
            if not source_material:
                source_material = sample
        if not source_material and not relevance_warning:
            relevance_warning = (
                "No readable material text was available. Questions will be "
                "generated from the selected course topic instead."
            )

        job = start_question_generation_job(
            user=request.user,
            course_id=self.course.pk,
            topic_id=topic.pk,
            difficulty=difficulty,
            count=count,
            source_material=source_material,
            learning_document=document if not relevance_warning else None,
            question_type=question_type,
        )
        return JsonResponse(
            {
                "job_id": job.pk,
                "status": job.status,
                "topic_id": topic.pk,
                "count": job.count,
                "per_difficulty_count": per_difficulty_count,
                # Lets the batch UI promote a just-uploaded file into the saved
                # "Source material" picker instead of re-uploading it each run.
                "learning_document_id": document.pk if document else None,
                "learning_document_title": (document.display_title if document else ""),
                "relevance_warning": relevance_warning,
                "status_url": reverse(
                    "analytics_professor:question_ai_generate_status",
                    kwargs={"course_pk": self.course.pk, "job_id": job.pk},
                ),
            },
            status=202,
        )


class QuestionRegenerateView(ProfessorCourseMixin, View):
    """Regenerate easier/clearer variations of a high-mistake question."""

    def post(self, request, course_pk, question_pk):
        from apps.ai.job_services import start_question_generation_job
        from apps.ai.material_services import ready_documents_for_course
        from apps.ai.retrieval import retrieve_material_for_topic
        from apps.questions.services import (
            mistake_student_threshold,
            question_needs_revision,
        )

        question = get_object_or_404(
            Question.objects.select_related("topic", "topic__subject"),
            pk=question_pk,
            topic__subject__program=self.course.program,
        )
        if not question_needs_revision(question):
            return JsonResponse(
                {
                    "error": (
                        f"Regenerate unlocks after "
                        f"{mistake_student_threshold()} distinct students miss this question."
                    )
                },
                status=400,
            )

        topic = question.topic
        source_material = ""
        document = None
        for doc in ready_documents_for_course(self.course.pk):
            source_material = retrieve_material_for_topic(document=doc, topic=topic)
            if source_material:
                document = doc
                break
        if not source_material:
            source_material = "\n".join(
                part
                for part in [
                    f"Concept: {question.concept_tag}" if question.concept_tag else "",
                    f"Current question:\n{question.stem}",
                ]
                if part
            )

        job = start_question_generation_job(
            user=request.user,
            course_id=self.course.pk,
            topic_id=topic.pk,
            difficulty=question.difficulty,
            count=3,
            source_material=source_material,
            learning_document=document,
            question_type=question.question_type or Question.QuestionType.MCQ,
            reference_stem=question.stem,
            reference_question_id=question.pk,
        )
        return JsonResponse(
            {
                "job_id": job.pk,
                "status": job.status,
                "topic_id": topic.pk,
                "status_url": reverse(
                    "analytics_professor:question_ai_generate_status",
                    kwargs={"course_pk": self.course.pk, "job_id": job.pk},
                ),
            },
            status=202,
        )


class QuestionAIGenerateStatusView(ProfessorCourseMixin, View):
    """Poll job status; return JSON while running, HTML modal when finished."""

    def get(self, request, course_pk, job_id):
        from apps.ai.models import AIGenerationJob

        job = get_object_or_404(
            AIGenerationJob,
            pk=job_id,
            created_by=request.user,
            course_id=self.course.pk,
            job_type=AIGenerationJob.JobType.QUESTION_GENERATE,
        )
        topic = Topic.objects.filter(pk=job.topic_id).first()
        if job.status in (
            AIGenerationJob.Status.PENDING,
            AIGenerationJob.Status.RUNNING,
        ):
            written = len((job.result or {}).get("variations") or [])
            return JsonResponse(
                {
                    "job_id": job.pk,
                    "status": job.status,
                    "done": False,
                    "written": written,
                    "count": job.count,
                }
            )

        variations = []
        requested_bands: list[str] = []
        if job.status == AIGenerationJob.Status.SUCCEEDED:
            variations = normalize_generated_questions(
                job.result.get("variations") or [],
                question_type=job.question_type,
            )
            from apps.ai.job_services import parse_job_difficulties

            requested_bands = parse_job_difficulties(job.difficulty)
            fallback = requested_bands[0]
            for item in variations:
                code = (item.get("difficulty") or "").strip()
                if code not in Question.Difficulty.values:
                    item["difficulty"] = fallback

        if not requested_bands:
            from apps.ai.job_services import parse_job_difficulties

            requested_bands = parse_job_difficulties(job.difficulty)
        variation_meta = []
        for item in variations:
            meta = generation_fit_meta(item, requested_bands)
            item["fit_meta"] = meta
            variation_meta.append(meta)

        wants_json = "application/json" in (request.headers.get("Accept") or "")
        if wants_json and request.GET.get("html") != "1":
            return JsonResponse(
                {
                    "job_id": job.pk,
                    "status": job.status,
                    "done": True,
                    "error": job.error_message or None,
                    "variations": variations,
                    "variation_meta": variation_meta,
                    "requested_difficulties": requested_bands,
                }
            )

        return render(
            request,
            "professor/questions/partials/generate_modal.html",
            {
                "variations": variations,
                "variation_meta": variation_meta,
                "requested_difficulties": requested_bands,
                "course": self.course,
                "topic": topic,
                "difficulty": job.difficulty or Question.Difficulty.EASY,
                "question_type": job.question_type or Question.QuestionType.MCQ,
                "ai_error": job.error_message or None,
            },
        )


class QuestionAIValidateView(ProfessorCourseMixin, View):
    def post(self, request, course_pk):
        import json

        topic_id = request.POST.get("topic")
        difficulty = request.POST.get("difficulty", Question.Difficulty.EASY)
        stem = request.POST.get("stem", "")
        correct_label = request.POST.get("correct_label", "A").upper()
        question_type = Question.QuestionType.MCQ
        expected_answer = request.POST.get("expected_answer", "").strip()
        topic = (
            topics_for_course_section(self.course, request.user)
            .filter(pk=topic_id)
            .select_related("subject")
            .first()
        )
        if not topic:
            return HttpResponse("Select a topic first.", status=400)

        choices = []
        if question_type == Question.QuestionType.MCQ:
            for label in ("A", "B", "C", "D"):
                text = request.POST.get(f"choice_{label}", "").strip()
                if text:
                    choices.append(
                        {
                            "label": label,
                            "text": text,
                            "is_correct": label == correct_label,
                        }
                    )

        peer_stems = []
        raw_peer_stems = request.POST.get("peer_stems", "")
        if raw_peer_stems:
            try:
                parsed = json.loads(raw_peer_stems)
                if isinstance(parsed, list):
                    peer_stems = [str(item) for item in parsed]
            except (TypeError, ValueError):
                peer_stems = []

        result = validate_question_for_submit(
            stem,
            choices,
            topic,
            difficulty,
            correct_label,
            peer_stems=peer_stems,
            question_type=question_type,
            expected_answer=expected_answer,
        )

        if "application/json" in request.headers.get("Accept", ""):
            return JsonResponse(result)

        return render(
            request,
            "professor/questions/partials/validate_modal.html",
            {"result": result, "course": self.course},
        )


class QuestionAIDetectTopicsView(ProfessorCourseMixin, View):
    """Detect math topics/branches from an uploaded learning module."""

    def post(self, request, course_pk):
        from apps.ai.ingest import ingest_learning_upload
        from apps.ai.retrieval import sample_material_for_detection
        from apps.ai.source_extract import SourceMaterialError
        from apps.ai.topic_detect import detect_topics_from_material

        uploaded = request.FILES.get("source_file")
        if not uploaded:
            return JsonResponse(
                {"error": "Upload a module file to detect topics."},
                status=400,
            )
        from django.conf import settings

        max_mb = getattr(settings, "MATERIAL_UPLOAD_MAX_MB", 100)
        if uploaded.size > max_mb * 1024 * 1024:
            return JsonResponse(
                {"error": f"That file is larger than {max_mb} MB. Compress it first."},
                status=400,
            )
        try:
            document = ingest_learning_upload(
                uploaded_file=uploaded,
                course_id=self.course.pk,
                user=request.user,
            )
        except SourceMaterialError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        # Source-only upload: usable as batch generation material, but hidden
        # from the faculty Content library and student downloads.
        if document.origin != "batch_upload":
            document.origin = "batch_upload"
            document.save(update_fields=["origin", "updated"])

        source_material = sample_material_for_detection(document)
        if not source_material:
            return JsonResponse(
                {"error": "Could not extract enough text to detect topics."},
                status=400,
            )

        existing_topics = list(
            topics_for_course_section(self.course, request.user).values("id", "name")
        )
        result = detect_topics_from_material(source_material, existing_topics)
        result["document_id"] = document.pk
        return JsonResponse(result)


def _get_program_subject(course, subject_id, professor=None):
    if not subject_id or not str(subject_id).isdigit():
        return None
    subject = Subject.objects.filter(
        pk=int(subject_id),
        program=course.program,
    ).first()
    if (
        subject
        and professor
        and not professor_can_access_subject(professor, subject, course=course)
    ):
        return None
    return subject


def _editor_shell_context(
    course,
    title: str,
    *,
    back_label: str = "Back to saved questions",
    cancel_url: str | None = None,
    breadcrumbs: list[dict] | None = None,
) -> dict:
    """Breadcrumb/cancel context shared by both question editors.

    The Cancel action prefers browser history (the user may have arrived from
    the batch draft, analytics, or the question list); these URLs are only the
    fallback for a fresh tab with no history to pop.
    """
    list_url = reverse(
        "analytics_professor:question_list", kwargs={"course_pk": course.pk}
    )
    if breadcrumbs is None:
        breadcrumbs = [
            {"label": course.code, "url": list_url},
            {"label": "Saved questions", "url": list_url},
            {"label": "Edit" if "edit" in title.lower() else "New", "url": None},
        ]
    return {
        "editor_title": title,
        "breadcrumbs": breadcrumbs,
        "cancel_url": cancel_url or list_url,
        "back_label": back_label,
    }


def _subject_for_course(course):
    """Resolve the curriculum subject bound to a faculty course offering."""
    assignment = getattr(course, "teaching_assignment", None)
    if assignment and assignment.subject_id:
        return assignment.subject
    return Subject.objects.filter(
        code=course.code,
        program=course.program,
    ).first()


def _question_q_labels_for_subject(subject) -> dict[int, str]:
    """Map question pk → Q1…Qn by creation order within a subject."""
    if subject is None:
        return {}
    return {
        qid: f"Q{index}"
        for index, qid in enumerate(
            Question.objects.filter(topic__subject=subject)
            .order_by("pk")
            .values_list("pk", flat=True),
            start=1,
        )
    }


def subjects_for_course_section(course, professor=None):
    """All curriculum subjects for courses sharing this section label."""
    section = (course.section or "").strip()
    if professor is not None:
        section_courses = get_professor_course_queryset(professor)
    else:
        section_courses = Course.objects.filter(
            professor_id=course.professor_id,
            is_archived=False,
        )
    if section:
        section_courses = section_courses.filter(section=section)
    else:
        section_courses = section_courses.filter(pk=course.pk)

    subject_ids: set[int] = set()
    for offering in section_courses.select_related("teaching_assignment__subject"):
        subject = _subject_for_course(offering)
        if subject:
            subject_ids.add(subject.pk)
    if not subject_ids:
        return Subject.objects.none()
    return Subject.objects.filter(pk__in=subject_ids)


def topics_for_course_subject(course, professor=None):
    """Top-level topics for the curriculum subject bound to this course only."""
    subject = _subject_for_course(course)
    if not subject:
        return Topic.objects.none()
    if professor is not None and not professor_can_access_subject(
        professor, subject, course=course
    ):
        return Topic.objects.none()
    return (
        Topic.objects.filter(subject=subject, parent__isnull=True)
        .select_related("subject")
        .order_by("name")
    )


def topics_for_course_section(course, professor=None):
    """Deprecated alias — course tools are subject-scoped."""
    return topics_for_course_subject(course, professor)


class TopicListView(ProfessorCourseMixin, ListView):
    model = Topic
    template_name = "professor/topics/list.html"
    context_object_name = "topics"

    def get_queryset(self):
        return topics_for_course_section(self.course, self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_tab"] = "topics"
        context["course_subject"] = _subject_for_course(self.course)
        return context


class TopicCreateView(ProfessorCourseMixin, View):
    def post(self, request, course_pk):
        wants_json = "application/json" in (request.headers.get("Accept") or "")
        subject = _subject_for_course(self.course)
        if not subject:
            if wants_json:
                return JsonResponse(
                    {"error": "This course has no linked subject."},
                    status=400,
                )
            messages.error(request, "This course has no linked subject.")
            return redirect(
                reverse(
                    "analytics_professor:topic_list", kwargs={"course_pk": course_pk}
                )
            )
        form = TopicForm(request.POST)
        if form.is_valid():
            topic = form.save(commit=False)
            topic.subject = subject
            try:
                topic.save()
                if wants_json:
                    return JsonResponse(
                        {"id": topic.pk, "name": topic.name},
                        status=201,
                    )
                messages.success(request, f'Topic "{topic.name}" added.')
            except IntegrityError:
                if wants_json:
                    return JsonResponse(
                        {
                            "error": "A topic with this name already exists for this course."
                        },
                        status=400,
                    )
                messages.error(
                    request, "A topic with this name already exists for this course."
                )
        else:
            if wants_json:
                return JsonResponse({"error": "Enter a valid topic name."}, status=400)
            messages.error(request, "Enter a valid topic name.")
        return redirect(
            reverse("analytics_professor:topic_list", kwargs={"course_pk": course_pk})
        )


class TopicUpdateView(ProfessorCourseMixin, View):
    def post(self, request, course_pk, topic_pk):
        topic = get_object_or_404(
            topics_for_course_section(self.course, request.user),
            pk=topic_pk,
        )
        form = TopicForm(request.POST, instance=topic)
        if form.is_valid():
            form.save()
            messages.success(request, "Topic updated.")
        else:
            messages.error(request, "Enter a valid topic name.")
        return redirect(
            reverse("analytics_professor:topic_list", kwargs={"course_pk": course_pk})
        )


class TopicDeleteView(ProfessorCourseMixin, View):
    def post(self, request, course_pk, topic_pk):
        topic = get_object_or_404(
            topics_for_course_section(self.course, request.user),
            pk=topic_pk,
        )
        if topic.questions.exists():
            messages.error(
                request,
                "Cannot delete this topic — it has linked questions.",
            )
        else:
            topic.delete()
            messages.success(request, "Topic deleted.")
        return redirect(
            reverse("analytics_professor:topic_list", kwargs={"course_pk": course_pk})
        )
