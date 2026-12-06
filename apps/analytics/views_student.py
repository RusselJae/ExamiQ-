import json
from datetime import timedelta

from django.contrib import messages
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, ListView, RedirectView, TemplateView

from apps.analytics.concept_review_services import (
    CORRECT_TO_RESOLVE,
    advance_to_try_it,
    build_concept_card_context,
    concept_status_counts,
    ensure_learn_content,
    list_concept_reviews,
    miss_history_for_sidebar,
    next_practice_attempt_number,
    restart_concept_review,
    start_or_next_practice,
    submit_practice_answer,
    submit_try_it,
)
from apps.analytics.forms import MistakeConcernForm
from apps.analytics.models import ConceptReview, MistakeRecord
from apps.analytics.services import (
    DONUT_PERIOD_CHOICES,
    annotate_session_metrics,
    build_session_history_rows,
    generate_mistake_feedback,
    student_dashboard_trends,
    student_performance_donut,
    student_performance_summary,
    topic_progress_summary,
)
from apps.core.filtering import (
    STANDARD_DATE_SORT_FILTER_SPECS,
    apply_date_range,
    apply_sort,
    build_filter_fields,
    get_filter_param,
    has_active_filters,
)
from apps.core.mixins import StudentRequiredMixin
from apps.questions.models import Question, Topic
from apps.reviews.models import Answer, ReviewSession
from apps.reviews.recommendations import get_review_recommendations


class StudentDashboardView(StudentRequiredMixin, TemplateView):
    template_name = "analytics/student/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        period = self.request.GET.get("period", "all")
        context["dashboard_trends"] = student_dashboard_trends(
            self.request.user, period=period
        )
        context["donut_period"] = context["dashboard_trends"].get("period", "all")
        context["donut_period_choices"] = DONUT_PERIOD_CHOICES
        context["summary"] = student_performance_summary(self.request.user)
        context["concept_counts"] = concept_status_counts(self.request.user)
        session_count = context["summary"]["sessions_completed"]
        context["student_session_dots"] = list(range(min(session_count, 12)))
        context["student_session_dots_extra"] = max(session_count - 12, 0)
        context["recommendations"] = get_review_recommendations(
            self.request.user, limit=5
        )
        return context


class StudentDonutDataView(StudentRequiredMixin, View):
    """JSON payload for the student dashboard donut.

    The range filter fetches this so the chart updates in place instead of
    reloading the page.
    """

    def get(self, request):
        donut = student_performance_donut(
            request.user, period=request.GET.get("period", "all")
        )
        return JsonResponse({"donut": donut})


class MistakeListView(StudentRequiredMixin, ListView):
    model = MistakeRecord
    template_name = "analytics/student/mistakes.html"
    context_object_name = "mistakes"
    paginate_by = 20

    def get_queryset(self):
        queryset = MistakeRecord.objects.filter(
            student=self.request.user
        ).select_related(
            "question",
            "topic",
            "topic__subject",
            "answer",
            "answer__session",
        )
        queryset = apply_date_range(queryset, self.request, "occurred_at")
        queryset = apply_sort(
            queryset,
            self.request,
            newest_field="-occurred_at",
            oldest_field="occurred_at",
        )

        search = get_filter_param(self.request, "q")
        if search:
            queryset = queryset.filter(
                Q(topic__name__icontains=search) | Q(question__stem__icontains=search)
            )

        confidence_band = get_filter_param(self.request, "confidence")
        confidence_map = {"none": None, "low": 1, "average": 3, "high": 5}
        if confidence_band in confidence_map:
            value = confidence_map[confidence_band]
            if value is None:
                queryset = queryset.filter(answer__confidence__isnull=True)
            else:
                queryset = queryset.filter(answer__confidence=value)

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tab = self.request.GET.get("tab", "all")
        if tab not in {"all", "concepts"}:
            tab = "all"
        status = self.request.GET.get("status", "")
        counts = concept_status_counts(self.request.user)
        context["active_tab"] = tab
        context["concept_status"] = status
        context["concept_counts"] = counts
        context["concept_active_count"] = counts.get("active", 0)

        if tab == "concepts":
            filter_status = status or None
            if filter_status not in {
                ConceptReview.Status.NEEDS_REVIEW,
                ConceptReview.Status.PRACTICING,
                ConceptReview.Status.RESOLVED,
                None,
            }:
                filter_status = None
            # Default list shows non-resolved when no status chip selected.
            reviews = list_concept_reviews(self.request.user, status=filter_status)
            if not filter_status:
                reviews = reviews.exclude(status=ConceptReview.Status.RESOLVED)
            context["concept_cards"] = [
                build_concept_card_context(review) for review in reviews
            ]
            context["filter_form_fields"] = []
            context["filter_has_active"] = False
        else:
            filter_names = ["q", "confidence", "date_from", "date_to", "sort"]
            context["filter_form_fields"] = build_filter_fields(
                self.request,
                [
                    {
                        "type": "search",
                        "name": "q",
                        "label": "Search",
                        "placeholder": "Topic or question text",
                    },
                    {
                        "type": "select",
                        "name": "confidence",
                        "label": "Confidence",
                        "choices": [
                            ("none", "No Confidence"),
                            ("none", "No ratings"),
                            ("low", "Unsure"),
                            ("average", "Unsure"),
                            ("high", "Confident"),
                        ],
                    },
                    *STANDARD_DATE_SORT_FILTER_SPECS,
                ],
            )
            context["filter_has_active"] = has_active_filters(
                self.request, filter_names
            )
            context["filter_bar_compact"] = True

        context["tutor_url_templates"] = {
            "history": reverse("reviews:tutor_history", kwargs={"pk": 0}).replace(
                "/0/", "/{pk}/"
            ),
            "chat": reverse("reviews:tutor_chat", kwargs={"pk": 0}).replace(
                "/0/", "/{pk}/"
            ),
            "feedback": reverse(
                "reviews:session_generate_feedback", kwargs={"pk": 0}
            ).replace("/0/", "/{pk}/"),
            "concern": reverse(
                "analytics_student:upload_mistake_concern", kwargs={"answer_pk": 0}
            ).replace("/0/", "/{pk}/"),
        }
        return context


class MistakePatternView(StudentRequiredMixin, RedirectView):
    """Weak Areas removed — redirect legacy URLs to Mistakes."""

    permanent = False

    def get_redirect_url(self, *args, **kwargs):
        return reverse("analytics_student:mistakes")


class TopicAnswerReviewView(StudentRequiredMixin, RedirectView):
    """Legacy weak-area topic drill-down — redirect to Mistakes."""

    permanent = False

    def get_redirect_url(self, *args, **kwargs):
        return reverse("analytics_student:mistakes")


class SessionHistoryView(StudentRequiredMixin, ListView):
    model = ReviewSession
    template_name = "analytics/student/session_history.html"
    context_object_name = "sessions"
    paginate_by = 20

    def get_queryset(self):
        queryset = ReviewSession.objects.filter(
            student=self.request.user,
            status__in=[ReviewSession.Status.COMPLETED, ReviewSession.Status.EXPIRED],
        ).select_related("topic", "course")
        queryset = apply_date_range(queryset, self.request, "started_at")
        queryset = apply_sort(
            queryset,
            self.request,
            newest_field="-started_at",
            oldest_field="started_at",
        )

        search = get_filter_param(self.request, "q")
        if search:
            queryset = queryset.filter(topic__name__icontains=search)

        difficulty = get_filter_param(self.request, "difficulty")
        if difficulty in Question.Difficulty.values:
            queryset = queryset.filter(difficulty=difficulty)

        status = get_filter_param(self.request, "status")
        if status in {ReviewSession.Status.COMPLETED, ReviewSession.Status.EXPIRED}:
            queryset = queryset.filter(status=status)

        return annotate_session_metrics(queryset)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        filter_names = ["q", "difficulty", "status", "date_from", "date_to", "sort"]
        context["filter_form_fields"] = build_filter_fields(
            self.request,
            [
                {
                    "type": "search",
                    "name": "q",
                    "label": "Search",
                    "placeholder": "Topic name",
                },
                {
                    "type": "select",
                    "name": "difficulty",
                    "label": "Difficulty",
                    "choices": Question.Difficulty.choices,
                },
                {
                    "type": "select",
                    "name": "status",
                    "label": "Status",
                    "choices": [
                        (ReviewSession.Status.COMPLETED, "Completed"),
                        (ReviewSession.Status.EXPIRED, "Expired"),
                    ],
                },
                *STANDARD_DATE_SORT_FILTER_SPECS,
            ],
        )
        context["filter_has_active"] = has_active_filters(self.request, filter_names)
        context["filter_bar_compact"] = True
        context["difficulty_choices"] = Question.Difficulty.choices
        sessions = context.get("sessions") or context.get("object_list") or []
        rows = build_session_history_rows(sessions)
        context["session_history_rows"] = rows
        context["session_month_groups"] = _group_session_rows_by_month(rows)

        scoped = list(self.get_queryset())
        accuracies = [r["accuracy"] for r in build_session_history_rows(scoped)]
        context["history_session_count"] = len(scoped)
        context["history_avg_accuracy"] = (
            round(sum(accuracies) / len(accuracies), 1) if accuracies else 0.0
        )
        context["history_needs_review"] = sum(
            1 for r in build_session_history_rows(scoped) if r["accuracy"] < 70
        )
        return context


def _group_session_rows_by_month(rows: list[dict]) -> list[dict]:
    """Group history rows under 'Month Year · N sessions' headings."""
    groups: dict[tuple[int, int], dict] = {}
    order: list[tuple[int, int]] = []
    for row in rows:
        date = row.get("date")
        if date is None:
            continue
        key = (date.year, date.month)
        if key not in groups:
            groups[key] = {
                "label": date.strftime("%B %Y"),
                "rows": [],
            }
            order.append(key)
        groups[key]["rows"].append(row)
    result = []
    for key in order:
        group = groups[key]
        group["count"] = len(group["rows"])
        result.append(group)
    return result


class TopicProgressView(StudentRequiredMixin, TemplateView):
    template_name = "analytics/student/topic_progress.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["topics"] = topic_progress_summary(self.request.user)
        return context


class AnswerDetailView(StudentRequiredMixin, DetailView):
    model = Answer
    template_name = "analytics/student/answer_detail.html"
    context_object_name = "answer"
    pk_url_kwarg = "answer_pk"

    def get_queryset(self):
        return (
            Answer.objects.filter(session__student=self.request.user)
            .select_related(
                "question",
                "question__topic",
                "selected_choice",
                "mistake_record",
                "mistake_record__error_type",
            )
            .prefetch_related("question__choices", "question__explanation_steps")
        )

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs)


class UploadMistakeConcernView(StudentRequiredMixin, View):
    """Deprecated — redirects chat to the unified student faculty thread."""

    def post(self, request, answer_pk):
        from apps.analytics.chat_services import (
            get_or_create_conversation,
            post_chat_message,
            serialize_conversation,
        )

        wants_json = (
            "application/json" in (request.headers.get("Accept") or "")
            or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        )
        conversation = get_or_create_conversation(request.user)
        form = MistakeConcernForm(request.POST, request.FILES)
        if form.is_valid():
            post_chat_message(
                conversation,
                request.user,
                body=form.cleaned_data["body"],
                image=form.cleaned_data.get("image"),
            )
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "item": serialize_conversation(
                            conversation, viewer=request.user
                        ),
                    }
                )
            messages.success(request, "Your message was sent.")
        else:
            error_text = form.errors.as_text() or "Could not save your message."
            if wants_json:
                return JsonResponse({"ok": False, "error": error_text}, status=400)
            messages.error(request, error_text)
        return redirect(reverse("analytics_student:dashboard") + "?open_chat=1")


class GenerateAnswerFeedbackView(StudentRequiredMixin, View):
    """Generate AI feedback for a single wrong answer on demand."""

    def post(self, request, answer_pk):
        answer = get_object_or_404(
            Answer.objects.select_related(
                "question",
                "question__topic",
                "selected_choice",
                "mistake_record",
                "mistake_record__error_type",
                "session",
            ).prefetch_related("question__choices", "question__explanation_steps"),
            pk=answer_pk,
            session__student=request.user,
        )
        if answer.is_correct:
            return HttpResponse("Correct answers do not need feedback.", status=400)

        mistake_record = getattr(answer, "mistake_record", None)
        if not mistake_record:
            raise Http404

        generate_mistake_feedback(mistake_record)
        answer.refresh_from_db()
        answer.mistake_record.refresh_from_db()

        return render(
            request,
            "components/answer_review_card.html",
            {"answer": answer},
        )


class StudentChatInboxView(StudentRequiredMixin, View):
    """Legacy chat page — open Chat modal on the dashboard."""

    def get(self, request):
        url = reverse("analytics_student:dashboard")
        conversation_id = request.GET.get("conversation_id") or ""
        faculty_id = request.GET.get("faculty_id") or ""
        qs = "open_chat=1"
        if conversation_id:
            qs += f"&conversation_id={conversation_id}"
        if faculty_id:
            qs += f"&faculty_id={faculty_id}"
        return redirect(f"{url}?{qs}")


class StudentChatConversationsApiView(StudentRequiredMixin, View):
    """JSON list of the student's faculty chat contacts for the Chat modal."""

    def get(self, request):
        from apps.analytics.chat_services import (
            get_or_create_conversation,
            mark_chat_notifications_read,
            student_chat_inbox_payload,
        )

        payload = student_chat_inbox_payload(
            request.user,
            faculty_id=request.GET.get("faculty_id"),
        )
        conversation = get_or_create_conversation(request.user)
        mark_chat_notifications_read(
            request.user,
            conversation_id=conversation.pk,
        )
        return JsonResponse(payload)


class StudentChatMessageView(StudentRequiredMixin, View):
    """Post a student message to a faculty contact or the general thread."""

    def post(self, request):
        from apps.analytics.chat_services import (
            get_or_create_conversation,
            post_chat_message,
            professors_for_student_courses,
            serialize_conversation,
            serialize_student_faculty_thread,
        )
        from apps.analytics.forms import MistakeConcernForm

        conversation = get_or_create_conversation(request.user)
        form = MistakeConcernForm(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse(
                {
                    "ok": False,
                    "error": form.errors.as_text() or "Message cannot be empty.",
                },
                status=400,
            )

        faculty = None
        peer_id = request.POST.get("peer_id")
        if peer_id:
            if not str(peer_id).isdigit():
                return JsonResponse(
                    {"ok": False, "error": "Invalid faculty member."},
                    status=400,
                )
            faculty = next(
                (
                    prof
                    for prof in professors_for_student_courses(request.user)
                    if prof.pk == int(peer_id)
                ),
                None,
            )
            if faculty is None:
                return JsonResponse(
                    {"ok": False, "error": "Faculty member is not available."},
                    status=403,
                )

        post_chat_message(
            conversation,
            request.user,
            body=form.cleaned_data["body"],
            image=form.cleaned_data.get("image"),
            recipient=faculty,
        )
        conversation.refresh_from_db()
        item = (
            serialize_student_faculty_thread(conversation, faculty, viewer=request.user)
            if faculty is not None
            else serialize_conversation(conversation, viewer=request.user)
        )
        return JsonResponse({"ok": True, "item": item})


# Backward-compatible alias
StudentChatConcernsApiView = StudentChatConversationsApiView


def _student_material_subjects(student):
    """Year-level and other-year exam subjects the student may browse."""
    from apps.reviews.exam_setup_services import (
        other_subjects_available_for_student,
        subjects_available_for_student,
    )

    year = list(subjects_available_for_student(student))
    other = list(other_subjects_available_for_student(student))
    seen: set[int] = set()
    subjects = []
    for subject in year + other:
        if subject.pk in seen:
            continue
        seen.add(subject.pk)
        subjects.append(subject)
    return subjects


def _student_can_access_subject(student, subject) -> bool:
    return any(s.pk == subject.pk for s in _student_material_subjects(student))


class StudentMaterialHubView(StudentRequiredMixin, TemplateView):
    """List course subjects with learning materials available to the student."""

    template_name = "analytics/student/materials_hub.html"

    def get_context_data(self, **kwargs):
        from apps.ai.material_services import ready_documents_for_subject
        from apps.questions.models import Subject, YearLevel
        from apps.reviews.exam_setup_services import subjects_available_for_student

        context = super().get_context_data(**kwargs)
        year_ids = set(
            subjects_available_for_student(self.request.user).values_list(
                "pk", flat=True
            )
        )
        cards = []
        for subject in _student_material_subjects(self.request.user):
            docs = ready_documents_for_subject(subject)
            cards.append(
                {
                    "subject": subject,
                    "document_count": len(docs),
                    "is_year_subject": subject.pk in year_ids,
                }
            )
        # Filters match the faculty course-subjects table toolbar
        context["subject_cards"] = cards
        context["year_subject_count"] = sum(1 for c in cards if c["is_year_subject"])
        context["year_levels"] = YearLevel.objects.order_by("order")
        context["semester_choices"] = Subject.Semester.choices
        return context


class StudentMaterialListView(StudentRequiredMixin, View):
    """Per-subject learning materials library (download-only)."""

    template_name = "analytics/student/materials_list.html"

    def get(self, request, subject_pk):
        from apps.ai.material_services import ready_documents_for_subject
        from apps.questions.models import Subject

        subject = get_object_or_404(
            Subject.objects.select_related("year_level", "program"),
            pk=subject_pk,
        )
        if not _student_can_access_subject(request.user, subject):
            raise Http404
        documents = ready_documents_for_subject(subject)
        ext_counts: dict[str, int] = {}
        for doc in documents:
            ext = (doc.file_type_label or "FILE").upper()
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
        return render(
            request,
            self.template_name,
            {
                "subject": subject,
                "documents": documents,
                "library_count": len(documents),
                "ext_counts": sorted(ext_counts.items()),
            },
        )


class StudentMaterialDownloadView(StudentRequiredMixin, View):
    """Authenticated download of a ready material for an accessible subject."""

    def get(self, request, subject_pk, pk):
        import mimetypes

        from apps.ai.material_services import (
            document_download_name,
            ensure_download_file,
            ready_documents_for_subject,
        )
        from apps.ai.models import LearningDocument
        from apps.questions.models import Subject
        from django.http import FileResponse

        subject = get_object_or_404(Subject, pk=subject_pk)
        if not _student_can_access_subject(request.user, subject):
            raise Http404
        allowed_ids = {doc.pk for doc in ready_documents_for_subject(subject)}
        if pk not in allowed_ids:
            raise Http404
        document = get_object_or_404(LearningDocument, pk=pk)
        if not ensure_download_file(document):
            raise Http404("File not available.")
        try:
            handle = document.file.open("rb")
        except (FileNotFoundError, OSError, ValueError) as exc:
            raise Http404("File not available.") from exc
        filename = document_download_name(document)
        content_type, _ = mimetypes.guess_type(filename)
        return FileResponse(
            handle,
            as_attachment=True,
            filename=filename,
            content_type=content_type or "application/octet-stream",
        )


def _student_concept_review(request, pk: int) -> ConceptReview:
    return get_object_or_404(
        ConceptReview.objects.select_related("topic", "topic__subject"),
        pk=pk,
        student=request.user,
    )


class ConceptReviewDetailView(StudentRequiredMixin, View):
    """Learn → Try it → Practice flow for one concept."""

    template_name = "analytics/student/concept_review.html"

    def get(self, request, pk: int):
        review = _student_concept_review(request, pk)
        step = request.GET.get("step") or review.current_step
        if step not in {
            ConceptReview.Step.LEARN,
            ConceptReview.Step.TRY_IT,
            ConceptReview.Step.PRACTICE,
        }:
            step = review.current_step

        if (
            review.status == ConceptReview.Status.RESOLVED
            and step != ConceptReview.Step.PRACTICE
        ):
            # Allow viewing learn content after resolve; default stay on practice summary.
            pass

        ensure_learn_content(review)
        review.refresh_from_db()

        practice_attempt = None
        if step == ConceptReview.Step.PRACTICE:
            if review.status != ConceptReview.Status.RESOLVED:
                practice_attempt = start_or_next_practice(review)
                review.refresh_from_db()
            else:
                practice_attempt = (
                    review.practice_attempts.filter(is_correct=True)
                    .order_by("-attempt_number")
                    .first()
                )

        learn = review.learn_payload or {}
        return render(
            request,
            self.template_name,
            {
                "review": review,
                "step": step,
                "learn": learn,
                "try_it": review.try_it_payload,
                "practice_attempt": practice_attempt,
                "practice_payload": (
                    (practice_attempt.question_payload if practice_attempt else {})
                    or {}
                ),
                "history_lines": miss_history_for_sidebar(review),
                "card": build_concept_card_context(review),
                "concept_correct_target": CORRECT_TO_RESOLVE,
            },
        )


class ConceptReviewContinueView(StudentRequiredMixin, View):
    """Advance from Learn to Try it."""

    def post(self, request, pk: int):
        review = _student_concept_review(request, pk)
        advance_to_try_it(review)
        return redirect(
            reverse("analytics_student:concept_review", kwargs={"pk": pk})
            + "?step=try_it"
        )


class ConceptReviewTryItView(StudentRequiredMixin, View):
    """Submit Try it first-step choice (JSON)."""

    def post(self, request, pk: int):
        review = _student_concept_review(request, pk)
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            body = {}
        choice_raw = body.get("choice_index", request.POST.get("choice_index"))
        try:
            choice_index = int(choice_raw)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "Invalid choice."}, status=400)
        result = submit_try_it(review, choice_index)
        return JsonResponse({"ok": True, **result})


class ConceptReviewPracticeView(StudentRequiredMixin, View):
    """Submit practice answer or request next question (JSON)."""

    def post(self, request, pk: int):
        review = _student_concept_review(request, pk)
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            body = {}
        action = body.get("action") or request.POST.get("action") or "check"

        if action == "next":
            attempt = start_or_next_practice(review)
            return JsonResponse(
                {
                    "ok": True,
                    "attempt_id": attempt.pk,
                    "payload": attempt.question_payload,
                    "correct_streak": review.correct_streak,
                    "resolved": review.status == ConceptReview.Status.RESOLVED,
                }
            )

        if action == "regenerate":
            # Discard the unanswered question so a fresh one is generated.
            # Answered attempts stay, so the 3-correct streak is preserved.
            # Capture the next number first: deleting drops the max, which
            # would otherwise reuse the discarded attempt's number.
            next_number = next_practice_attempt_number(review)
            review.practice_attempts.filter(is_correct__isnull=True).delete()
            attempt = start_or_next_practice(review, attempt_number=next_number)
            return JsonResponse(
                {
                    "ok": True,
                    "attempt_id": attempt.pk,
                    "payload": attempt.question_payload,
                    "correct_streak": review.correct_streak,
                    "resolved": review.status == ConceptReview.Status.RESOLVED,
                }
            )

        attempt_id = body.get("attempt_id") or request.POST.get("attempt_id")
        option_id = body.get("option_id") or request.POST.get("option_id") or ""
        attempt = get_object_or_404(
            review.practice_attempts,
            pk=attempt_id,
        )
        if attempt.is_correct is not None:
            return JsonResponse(
                {"ok": False, "error": "This question was already answered."},
                status=400,
            )
        result = submit_practice_answer(review, attempt, str(option_id))
        review.refresh_from_db()
        return JsonResponse(
            {
                "ok": True,
                **result,
                "status": review.status,
                "redirect_url": (
                    reverse("analytics_student:mistakes")
                    + "?tab=concepts&status=resolved"
                    if result.get("resolved")
                    else None
                ),
            }
        )


class ConceptReviewAgainView(StudentRequiredMixin, View):
    """Restart a resolved (or any) concept from Learn."""

    def post(self, request, pk: int):
        review = _student_concept_review(request, pk)
        restart_concept_review(review)
        return redirect(
            reverse("analytics_student:concept_review", kwargs={"pk": pk})
            + "?step=learn"
        )
