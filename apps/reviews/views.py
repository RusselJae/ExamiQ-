from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView

from apps.core.mixins import StudentRequiredMixin
from apps.questions.models import Question, Topic
from apps.questions.services import (
    count_available_questions,
    get_adaptive_questions_for_session,
)
from apps.questions.views_curriculum import CurriculumSubjectsView, CurriculumTopicsView
from apps.reviews.exam_setup_services import (
    assignment_for_student_subject,
    exam_seconds_per_question,
    other_subjects_available_for_student,
    student_setup_eligibility,
    subjects_available_for_student,
)
from apps.reviews.recommendations import (
    build_session_summary,
    get_session_review_recommendations,
)
from apps.reviews.forms import AnswerForm, ReviewSetupForm
from apps.reviews.models import Answer, ReviewSession
from apps.reviews.services import (
    SessionExpiredError,
    complete_session,
    get_answered_question_ids,
    get_next_queued_question,
    session_has_more_questions,
    start_review_session,
    submit_answer,
    validate_session_active,
)


def difficulty_explanation_for_question(question) -> str:
    """Student-facing explanation for an AI/faculty-classified difficulty."""
    focus = (getattr(question, "concept_tag", "") or "").strip() or (
        getattr(getattr(question, "topic", None), "name", "") or "this topic"
    )
    explanations = {
        Question.Difficulty.EASY: (
            f"Beginner — this checks {focus} through recall or a single-step "
            "application. It mainly asks whether you can identify the needed "
            "fact, formula, or procedure."
        ),
        Question.Difficulty.MEDIUM: (
            f"Intermediate — this combines ideas in {focus} or requires a few "
            "linked steps. You need to choose a method, carry it through "
            "carefully, and check the result."
        ),
        Question.Difficulty.HARD: (
            f"Advanced — this requires deeper reasoning in {focus}, such as "
            "synthesizing ideas, justifying a claim, or handling a less familiar "
            "setup beyond a direct formula substitution."
        ),
    }
    return explanations.get(
        getattr(question, "difficulty", ""),
        "This question was classified by complexity so you can gauge the "
        "reasoning it requires.",
    )


def _htmx_redirect_or_redirect(request, view_name, **kwargs):
    """Full-page redirect; HTMX requests use HX-Redirect instead of swapping HTML."""
    response = redirect(view_name, **kwargs)
    if request.headers.get("HX-Request"):
        htmx_response = HttpResponse(status=204)
        htmx_response["HX-Redirect"] = response.url
        return htmx_response
    return response


def _question_partial_context(session, question, form, **extra):
    """Shared template context for the active question partial."""
    answered = session.answers.count()
    planned = session.planned_question_count or 0
    timed_exam = session.mode == ReviewSession.Mode.TIMED_EXAM
    context = {
        "session": session,
        "question": question,
        "form": form,
        "is_timed_exam": timed_exam,
        "answered_count": answered,
        "planned_question_count": planned,
        "question_position": min(answered + 1, planned) if planned else answered + 1,
        "progress_percent": int(answered / planned * 100) if planned else 0,
        "difficulty_explanation": difficulty_explanation_for_question(question),
    }
    context.update(extra)
    return context


def _session_has_more_questions(session) -> bool:
    return session_has_more_questions(session)


def _is_last_timed_answer(session) -> bool:
    planned = session.planned_question_count or 0
    answered = session.answers.count()
    if planned and answered >= planned:
        return True
    return not _session_has_more_questions(session)


def _answer_reveal_context(session, question, answer, **extra):
    answered = session.answers.count()
    planned = session.planned_question_count or 0
    context = {
        "session": session,
        "question": question,
        "answer": answer,
        "is_timed_exam": True,
        "answered_count": answered,
        "planned_question_count": planned,
        "question_position": answered if planned else answered,
        "progress_percent": int(answered / planned * 100) if planned else 100,
        "is_last": _is_last_timed_answer(session),
        "difficulty_explanation": difficulty_explanation_for_question(question),
    }
    context.update(extra)
    return context


def _action_plan_context(session):
    """Retake gate for a completed session, shown inline with its results."""
    from apps.reviews.retake_services import can_start_retake

    subject = session.topic.subject if session.topic_id else None
    allowed, plan = can_start_retake(
        session.student, course=session.course, subject=subject
    )
    return {
        "retake_allowed": allowed,
        "action_plan": plan,
        "acknowledge_url": (
            reverse("reviews:acknowledge_action_plan", kwargs={"pk": plan.pk})
            if plan
            else None
        ),
    }


def _exam_results_context(session):
    import math

    session_summary = build_session_summary(session)
    total = session_summary["total_questions"]
    incorrect = max(0, total - session_summary["correct_count"])
    circumference = 2 * math.pi * 42
    fraction = (session_summary["accuracy"] or 0) / 100
    suggestions = []
    if incorrect:
        suggestions.append("Review your mistakes before retaking")
    suggestions.append("Retake the exam once you feel confident")

    incorrect_answers = (
        session.answers.filter(is_correct=False)
        .select_related("question", "selected_choice", "mistake_record")
        .prefetch_related("question__choices", "question__explanation_steps")
        .order_by("answered_at")
    )

    return {
        "session": session,
        "session_summary": session_summary,
        "incorrect_count": incorrect,
        "score_ring_dasharray": f"{circumference:.2f}",
        "score_ring_dashoffset": f"{circumference * (1 - fraction):.2f}",
        "suggestions": suggestions,
        **_action_plan_context(session),
        "incorrect_answers": incorrect_answers,
        "setup_retake_url": reverse("reviews:setup")
        + (f"?topic={session.topic_id}" if session.topic_id else ""),
    }


def _exam_results_response(request, session):
    complete_session(session)
    return render(
        request,
        "reviews/partials/exam_results.html",
        _exam_results_context(session),
    )


def _next_question_response(request, session):
    """Return the next question partial or exam results when done."""
    try:
        validate_session_active(session)
    except SessionExpiredError:
        complete_session(session)
        if session.mode == ReviewSession.Mode.TIMED_EXAM:
            return _exam_results_response(request, session)
        return _htmx_redirect_or_redirect(request, "reviews:summary", pk=session.pk)

    question = None
    if session.question_queue:
        question = get_next_queued_question(session)
    else:
        answered_ids = get_answered_question_ids(session)
        questions = get_adaptive_questions_for_session(
            session.student,
            session.topic,
            session.difficulty,
            count=1,
            exclude_ids=answered_ids,
        )
        question = questions.select_related("topic__subject").first()

    if not question:
        if session.mode == ReviewSession.Mode.TIMED_EXAM:
            return _exam_results_response(request, session)
        complete_session(session)
        return _htmx_redirect_or_redirect(request, "reviews:summary", pk=session.pk)

    timed_exam = session.mode == ReviewSession.Mode.TIMED_EXAM
    form = AnswerForm(question=question, timed_exam=timed_exam)
    return render(
        request,
        "reviews/partials/question.html",
        _question_partial_context(session, question, form),
    )


class ReviewSetupView(StudentRequiredMixin, View):
    """Start a timed exam — multi-course + difficulty; wizard collects readiness."""

    template_name = "reviews/setup.html"

    def _setup_context(self, form, **extra):
        eligibility = student_setup_eligibility(self.request.user)
        no_exams = eligibility.get("reason") in {
            "no_questions",
            "no_year_subjects",
            "no_year_level",
        }
        year_subjects = list(subjects_available_for_student(self.request.user))
        other_subjects = list(other_subjects_available_for_student(self.request.user))

        from apps.reviews.exam_setup_services import (
            MAX_TOTAL_QUESTIONS,
            instructor_locked_seconds_for_subjects,
        )

        if form.is_bound and form.data.get("seconds_per_question") not in (None, ""):
            try:
                estimate_seconds = int(form.data.get("seconds_per_question"))
            except (TypeError, ValueError):
                estimate_seconds = 15
        elif (
            hasattr(form, "cleaned_data")
            and form.cleaned_data.get("seconds_per_question") is not None
        ):
            estimate_seconds = int(form.cleaned_data["seconds_per_question"])
        else:
            estimate_seconds = 15
        if estimate_seconds != 0 and not 10 <= estimate_seconds <= 120:
            estimate_seconds = 15

        if form.is_bound and form.data.get("questions_per_subject"):
            try:
                questions_per_subject = int(form.data.get("questions_per_subject"))
            except (TypeError, ValueError):
                questions_per_subject = 3
        elif hasattr(form, "cleaned_data") and form.cleaned_data.get(
            "questions_per_subject"
        ):
            questions_per_subject = int(form.cleaned_data["questions_per_subject"])
        else:
            questions_per_subject = 3
        if not 1 <= questions_per_subject <= 20:
            questions_per_subject = 3

        selected_extra_ids: set[int] = set()
        if form.is_bound:
            raw = form.data.getlist("extra_subjects")
            selected_extra_ids = {int(pk) for pk in raw if str(pk).isdigit()}
        else:
            selected_extra_ids = {
                int(pk) for pk in (form.fields["extra_subjects"].initial or [])
            }

        # Which year-level subjects start checked (all by default, one when the
        # page was opened from a recommendation's "Start" link).
        if form.is_bound:
            selected_year_ids = {
                int(pk)
                for pk in form.data.getlist("year_subjects")
                if str(pk).isdigit()
            }
        else:
            selected_year_ids = {
                int(pk) for pk in (form.fields["year_subjects"].initial or [])
            }

        show_extra_subjects = bool(selected_extra_ids) or bool(
            getattr(form, "errors", None) and form.errors.get("extra_subjects")
        )

        selected_question_types = list(
            form.data.getlist("question_type")
            if form.is_bound
            else form.fields["question_type"].initial or ["mcq"]
        )
        if "mcq" not in selected_question_types:
            selected_question_types.insert(0, "mcq")

        selected_difficulty = (
            form.data.get("difficulty")
            if form.is_bound
            else form.fields["difficulty"].initial or "auto"
        ) or "auto"

        # Count the exact MCQ pool per subject and difficulty. The old estimate
        # multiplied subjects by the requested count even when a subject had
        # fewer approved questions, so the summary disagreed with the exam.
        from django.db.models import Count

        all_subjects = year_subjects + other_subjects
        subject_ids = [subject.pk for subject in all_subjects]
        count_rows = (
            Question.objects.filter(
                topic__subject_id__in=subject_ids,
                is_active=True,
                status=Question.Status.APPROVED,
                question_type=Question.QuestionType.MCQ,
            )
            .values("topic__subject_id", "difficulty")
            .annotate(total=Count("id"))
        )
        counts_by_subject: dict[int, dict[str, int]] = {}
        for row in count_rows:
            counts_by_subject.setdefault(
                row["topic__subject_id"],
                {level: 0 for level in Question.Difficulty.values},
            )[row["difficulty"]] = row["total"]
        for subject in all_subjects:
            subject.question_counts = counts_by_subject.get(
                subject.pk,
                {level: 0 for level in Question.Difficulty.values},
            )

        selected_subject_ids = selected_year_ids | selected_extra_ids
        selected_subjects = [
            subject for subject in all_subjects if subject.pk in selected_subject_ids
        ]
        requested_questions = min(
            MAX_TOTAL_QUESTIONS,
            len(selected_subjects) * questions_per_subject,
        )
        estimate_questions = min(
            MAX_TOTAL_QUESTIONS,
            sum(
                min(
                    questions_per_subject,
                    (
                        sum(getattr(subject, "question_counts", {}).values())
                        if selected_difficulty == "auto"
                        else getattr(subject, "question_counts", {}).get(
                            selected_difficulty, 0
                        )
                    ),
                )
                for subject in selected_subjects
            ),
        )
        # Prefill/lock timer when faculty configured all currently selected subjects.
        preview_subjects = [
            subject for subject in year_subjects if subject.pk in selected_year_ids
        ]
        if form.is_bound:
            preview_subjects = []
            raw_year = form.data.getlist("year_subjects")
            raw_extra = form.data.getlist("extra_subjects")
            selected_pks = {
                int(pk) for pk in (raw_year + raw_extra) if str(pk).isdigit()
            }
            by_id = {s.pk: s for s in year_subjects + other_subjects}
            preview_subjects = [by_id[pk] for pk in selected_pks if pk in by_id]

        locked_seconds = instructor_locked_seconds_for_subjects(preview_subjects)
        timer_locked = locked_seconds is not None
        if timer_locked:
            estimate_seconds = locked_seconds

        if estimate_seconds == 0:
            estimate_minutes = 0
        else:
            estimate_minutes = max(
                1, (estimate_questions * estimate_seconds + 59) // 60
            )

        year_tabs_by_id: dict[int, dict] = {}
        for subject in year_subjects + other_subjects:
            year = subject.year_level
            if year is None:
                continue
            row = year_tabs_by_id.setdefault(
                year.pk,
                {
                    "id": year.pk,
                    "name": year.name,
                    "order": year.order,
                    "count": 0,
                },
            )
            row["count"] += 1
        # Always offer the four curriculum years; empty years still get a tab.
        from apps.questions.models import YearLevel

        for year in YearLevel.objects.filter(order__in=(1, 2, 3, 4)):
            year_tabs_by_id.setdefault(
                year.pk,
                {
                    "id": year.pk,
                    "name": year.name,
                    "order": year.order,
                    "count": 0,
                },
            )
        year_tabs = sorted(
            year_tabs_by_id.values(), key=lambda row: (row["order"], row["name"])
        )
        # Concepts to Review tab (embedded in Start Review, not a separate module).
        from apps.analytics.concept_review_services import (
            build_concept_card_context,
            concept_status_counts,
            list_concept_reviews,
        )
        from apps.analytics.models import ConceptReview

        concept_status = self.request.GET.get("concept_status", "") or self.request.GET.get(
            "status", ""
        )
        if concept_status not in {
            ConceptReview.Status.NEEDS_REVIEW,
            ConceptReview.Status.PRACTICING,
            ConceptReview.Status.RESOLVED,
        }:
            concept_status = ""
        concept_reviews = list_concept_reviews(
            self.request.user, status=concept_status or None
        )
        if not concept_status:
            concept_reviews = concept_reviews.exclude(
                status=ConceptReview.Status.RESOLVED
            )
        concept_counts = concept_status_counts(self.request.user)
        concepts_context = {
            "concept_cards": [
                build_concept_card_context(review) for review in concept_reviews
            ],
            "concept_counts": concept_counts,
            "concept_status": concept_status,
            "concept_active_count": concept_counts.get("active", 0),
            "concepts_tab_active": bool(
                self.request.GET.get("concepts") == "1" or concept_status
            ),
        }

        student_year_id = self.request.user.year_level_id
        known_year_ids = {row["id"] for row in year_tabs}
        if student_year_id in known_year_ids:
            active_year_id = student_year_id
        elif year_tabs:
            active_year_id = year_tabs[0]["id"]
        else:
            active_year_id = ""

        return {
            "form": form,
            "setup_eligibility": eligibility,
            "no_exams_available": no_exams,
            "year_subjects": year_subjects,
            "other_subjects": other_subjects,
            "year_tabs": year_tabs,
            "active_year_id": active_year_id,
            "total_subjects_count": len(year_subjects) + len(other_subjects),
            "selected_year_ids": selected_year_ids,
            "selected_extra_ids": selected_extra_ids,
            "selected_subject_count": len(selected_year_ids | selected_extra_ids),
            "show_extra_subjects": show_extra_subjects,
            "selected_question_types": selected_question_types,
            "selected_difficulty": selected_difficulty,
            "estimate_min_per_subject": questions_per_subject,
            "questions_per_subject": questions_per_subject,
            "estimate_seconds": estimate_seconds,
            "estimate_questions": estimate_questions,
            "requested_questions": requested_questions,
            "estimate_minutes": estimate_minutes,
            "max_total_questions": MAX_TOTAL_QUESTIONS,
            "timer_locked_by_instructor": timer_locked,
            "instructor_timer_seconds": locked_seconds,
            **concepts_context,
            **extra,
        }

    def get(self, request):
        preselected_subject = None
        raw_subject = (request.GET.get("subject") or "").strip()
        if raw_subject.isdigit():
            subject_id = int(raw_subject)
            preselected_subject = (
                subjects_available_for_student(request.user)
                .filter(pk=subject_id)
                .first()
                or other_subjects_available_for_student(request.user)
                .filter(pk=subject_id)
                .first()
            )
        form = ReviewSetupForm(
            student=request.user,
            preselected_subject=preselected_subject,
        )
        return render(request, self.template_name, self._setup_context(form))

    def post(self, request):
        form = ReviewSetupForm(request.POST, student=request.user)
        if form.is_valid():
            target = form.get_auto_target()
            from apps.reviews.retake_services import can_start_retake

            subjects = target.get("subjects") or (
                [target["topic"].subject] if target.get("topic") else []
            )
            for subject in subjects:
                allowed, plan = can_start_retake(
                    request.user, course=target.get("course"), subject=subject
                )
                if not allowed and plan is not None:
                    messages.error(
                        request,
                        "Complete your action plan from your last exam "
                        "results before starting another attempt.",
                    )
                    latest = (
                        ReviewSession.objects.filter(
                            student=request.user,
                            status=ReviewSession.Status.COMPLETED,
                            topic__subject=subject,
                        )
                        .order_by("-created")
                        .first()
                    )
                    if latest:
                        return redirect(
                            f"{reverse('reviews:summary', kwargs={'pk': latest.pk})}"
                            "#retake-action-plan"
                        )
                    return redirect("reviews:setup")
            session = start_review_session(
                student=request.user,
                topic=target["topic"],
                difficulty=target["difficulty"],
                course=target.get("course"),
                mode=ReviewSession.Mode.TIMED_EXAM,
                duration_minutes=target["duration_minutes"],
                seconds_per_question=target["seconds_per_question"],
                question_queue=target["question_queue"],
                subjects=target["subjects"],
                pre_session_confidence=form.cleaned_data.get("pre_session_confidence")
                or "",
                session_goal=form.cleaned_data.get("session_goal") or "",
            )
            return redirect("reviews:session", pk=session.pk)
        return render(request, self.template_name, self._setup_context(form))


class ReviewSetupSubjectsView(StudentRequiredMixin, CurriculumSubjectsView):
    def get(self, request):
        program = request.user.home_program
        if not program:
            return JsonResponse({"subjects": []})
        request.GET = request.GET.copy()
        request.GET["program"] = str(program.pk)
        if request.user.year_level_id:
            request.GET["year_level"] = str(request.user.year_level_id)
        return super().get(request)


class ReviewSetupTopicsView(StudentRequiredMixin, CurriculumTopicsView):
    pass


class ReviewSetupTimingView(StudentRequiredMixin, View):
    """GET ?subject=<pk> — exam timing configured by faculty for the student's section."""

    def get(self, request):
        from apps.questions.models import Subject
        from apps.reviews.exam_setup_services import (
            assignment_for_student_subject,
            exam_seconds_per_question,
        )

        subject_id = request.GET.get("subject", "")
        if not subject_id.isdigit():
            return JsonResponse({})
        subject = Subject.objects.filter(pk=int(subject_id)).first()
        if not subject:
            return JsonResponse({})
        assignment = assignment_for_student_subject(request.user, subject)
        if not assignment or not assignment.course:
            return JsonResponse({})
        return JsonResponse(
            {
                "seconds_per_question": exam_seconds_per_question(assignment.course),
            }
        )


class ReviewSetupPreviewAPIView(StudentRequiredMixin, View):
    """GET ?topic=<pk> — question counts per difficulty and timing for exam preview."""

    def get(self, request):
        topic_id = request.GET.get("topic", "")
        if not topic_id.isdigit():
            return JsonResponse({})
        topic = Topic.objects.filter(pk=int(topic_id)).select_related("subject").first()
        if not topic:
            return JsonResponse({})
        assignment = assignment_for_student_subject(request.user, topic.subject)
        if not assignment or not assignment.course:
            return JsonResponse({})
        return JsonResponse(
            {
                "easy": count_available_questions(topic, Question.Difficulty.EASY),
                "medium": count_available_questions(topic, Question.Difficulty.MEDIUM),
                "hard": count_available_questions(topic, Question.Difficulty.HARD),
                "seconds_per_question": exam_seconds_per_question(assignment.course),
            }
        )


class ReviewSessionView(StudentRequiredMixin, DetailView):
    """Active review session container."""

    model = ReviewSession
    template_name = "reviews/session.html"
    context_object_name = "session"

    def get_queryset(self):
        return ReviewSession.objects.filter(student=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        answered = self.object.answers.count()
        planned = self.object.planned_question_count or 0
        context["answered_count"] = answered
        context["planned_question_count"] = planned
        context["remaining_seconds"] = self.object.remaining_seconds
        context["is_timed_exam"] = self.object.mode == ReviewSession.Mode.TIMED_EXAM
        context["question_position"] = (
            min(answered + 1, planned) if planned else answered + 1
        )
        context["remaining_questions"] = max(0, (planned or 0) - answered)
        context["progress_percent"] = int(answered / planned * 100) if planned else 0
        context["question_dot_range"] = range(1, (planned or 0) + 1)
        return context


class QuestionPartialView(StudentRequiredMixin, View):
    """Load the next question or end the session."""

    def get_session(self, request, pk):
        return get_object_or_404(ReviewSession, pk=pk, student=request.user)

    def get(self, request, pk):
        if not request.headers.get("HX-Request"):
            return redirect("reviews:session", pk=pk)
        session = self.get_session(request, pk)
        return _next_question_response(request, session)


class SubmitAnswerView(StudentRequiredMixin, View):
    def post(self, request, pk, question_id):
        session = get_object_or_404(ReviewSession, pk=pk, student=request.user)
        question = get_object_or_404(Question, pk=question_id)
        timed_exam = session.mode == ReviewSession.Mode.TIMED_EXAM

        try:
            validate_session_active(session)
        except SessionExpiredError:
            complete_session(session)
            return _htmx_redirect_or_redirect(request, "reviews:summary", pk=session.pk)

        form = AnswerForm(request.POST, question=question, timed_exam=timed_exam)
        timed_out = request.POST.get("timed_out") == "true"

        if not form.is_valid():
            return render(
                request,
                "reviews/partials/question.html",
                _question_partial_context(session, question, form, errors=True),
            )

        time_spent = int(request.POST.get("time_spent_seconds", 0) or 0)
        if timed_exam and timed_out:
            time_spent = session.seconds_per_question

        confidence = int(form.cleaned_data["confidence"])
        selected_choice = form.cleaned_data.get("selected_choice")
        numeric_response = form.cleaned_data.get("numeric_response", "") or ""

        answer = submit_answer(
            session=session,
            question=question,
            confidence=confidence,
            selected_choice=selected_choice,
            numeric_response=numeric_response,
            time_spent_seconds=time_spent,
            timed_out=timed_out,
        )

        if timed_exam:
            return render(
                request,
                "reviews/partials/answer_reveal.html",
                _answer_reveal_context(session, question, answer),
            )

        steps = question.explanation_steps.all()
        return render(
            request,
            "reviews/partials/explanation.html",
            {"session": session, "answer": answer, "steps": steps},
        )


class ExamResultsPartialView(StudentRequiredMixin, View):
    """HTMX partial for timed exam results (focus layout)."""

    def get(self, request, pk):
        if not request.headers.get("HX-Request"):
            return redirect("reviews:session", pk=pk)
        session = get_object_or_404(ReviewSession, pk=pk, student=request.user)
        if session.status != ReviewSession.Status.COMPLETED:
            complete_session(session)
        return render(
            request,
            "reviews/partials/exam_results.html",
            _exam_results_context(session),
        )


class SessionSummaryView(StudentRequiredMixin, DetailView):
    model = ReviewSession
    template_name = "reviews/summary.html"
    context_object_name = "session"

    def get_queryset(self):
        return ReviewSession.objects.filter(student=self.request.user).select_related(
            "topic", "topic__subject"
        )

    def get_context_data(self, **kwargs):
        import math

        context = super().get_context_data(**kwargs)
        session_summary = build_session_summary(self.object)
        incorrect = max(
            0,
            session_summary["total_questions"] - session_summary["correct_count"],
        )
        circumference = 2 * math.pi * 42
        fraction = (session_summary["accuracy"] or 0) / 100
        context["session_summary"] = session_summary
        context["incorrect_count"] = incorrect
        context["score_ring_dasharray"] = f"{circumference:.2f}"
        context["score_ring_dashoffset"] = f"{circumference * (1 - fraction):.2f}"
        context["recommendations"] = get_session_review_recommendations(
            self.object, limit=3
        )
        context["feedback_url"] = reverse(
            "reviews:session_generate_feedback", kwargs={"pk": self.object.pk}
        )
        context["tutor_history_url"] = reverse(
            "reviews:tutor_history", kwargs={"pk": self.object.pk}
        )
        context["tutor_chat_url"] = reverse(
            "reviews:tutor_chat", kwargs={"pk": self.object.pk}
        )
        context["open_tutor"] = self.request.GET.get("open_tutor") == "1"
        context["incorrect_answers"] = (
            self.object.answers.filter(is_correct=False)
            .select_related("question", "selected_choice", "mistake_record")
            .prefetch_related("question__choices", "question__explanation_steps")
            .order_by("answered_at")
        )
        context.update(_action_plan_context(self.object))
        context["setup_retake_url"] = reverse("reviews:setup") + (
            f"?topic={self.object.topic_id}" if self.object.topic_id else ""
        )
        return context


class AcknowledgeActionPlanView(StudentRequiredMixin, View):
    """Mark a retake action plan complete so another attempt can start."""

    def post(self, request, pk):
        from apps.reviews.models import RetakeActionPlan
        from apps.reviews.retake_services import acknowledge_action_plan

        plan = get_object_or_404(RetakeActionPlan, pk=pk, student=request.user)
        acknowledge_action_plan(plan)
        messages.success(
            request, "Action plan marked complete. You can start another attempt."
        )
        if plan.subject_id:
            return redirect(f"{reverse('reviews:setup')}?subject={plan.subject_id}")
        return redirect("reviews:setup")


class SessionGenerateFeedbackView(StudentRequiredMixin, View):
    """Generate feedback for one answer, or all answers when answer_id is omitted."""

    def post(self, request, pk):
        from apps.analytics.confidence import confidence_tier_key
        from apps.analytics.services import (
            generate_answer_feedback,
            generate_session_feedback,
        )

        session = get_object_or_404(
            ReviewSession,
            pk=pk,
            student=request.user,
            status=ReviewSession.Status.COMPLETED,
        )
        answer_id = request.GET.get("answer_id") or request.POST.get("answer_id")
        if answer_id is not None:
            try:
                answer_id = int(answer_id)
            except (TypeError, ValueError):
                return JsonResponse({"error": "Invalid answer_id."}, status=400)
            answer = get_object_or_404(
                Answer.objects.select_related(
                    "question", "selected_choice", "mistake_record"
                ).prefetch_related("question__choices"),
                pk=answer_id,
                session=session,
            )
            try:
                feedback = generate_answer_feedback(answer)
            except Exception:
                return JsonResponse(
                    {"error": "Feedback generation failed."},
                    status=500,
                )
            from apps.ai.normalize import parse_adaptive_feedback

            return JsonResponse(
                {
                    "items": [
                        {
                            "answer_id": answer.pk,
                            "stem": answer.question.stem,
                            "is_correct": answer.is_correct,
                            "timed_out": answer.timed_out,
                            "confidence_tier": confidence_tier_key(answer.confidence),
                            "feedback": feedback,
                            "structured_feedback": parse_adaptive_feedback(feedback),
                            "needs_ai": False,
                        }
                    ]
                }
            )

        try:
            items = generate_session_feedback(session)
        except Exception:
            return JsonResponse(
                {"items": [], "error": "Feedback generation failed."},
                status=500,
            )
        for item in items:
            item["needs_ai"] = False
        return JsonResponse({"items": items})


class FeedbackViewView(StudentRequiredMixin, View):
    def post(self, request, pk, answer_id):
        from apps.reviews.services import record_feedback_view

        session = get_object_or_404(ReviewSession, pk=pk, student=request.user)
        answer = get_object_or_404(Answer, pk=answer_id, session=session)
        record_feedback_view(answer)
        return HttpResponse(status=204)


class StepFeedbackViewView(StudentRequiredMixin, View):
    def post(self, request, pk, answer_id, step_id):
        from apps.questions.models import ExplanationStep
        from apps.reviews.services import record_step_feedback_view

        session = get_object_or_404(ReviewSession, pk=pk, student=request.user)
        answer = get_object_or_404(Answer, pk=answer_id, session=session)
        step = get_object_or_404(ExplanationStep, pk=step_id, question=answer.question)
        record_step_feedback_view(answer, step)
        return HttpResponse(status=204)


class SessionExpireView(StudentRequiredMixin, View):
    def post(self, request, pk):
        session = get_object_or_404(ReviewSession, pk=pk, student=request.user)
        if session.status == ReviewSession.Status.ACTIVE:
            session.status = ReviewSession.Status.EXPIRED
            session.ended_at = timezone.now()
            session.save(update_fields=["status", "ended_at"])
        return redirect("reviews:summary", pk=session.pk)


class SessionTutorHistoryView(StudentRequiredMixin, View):
    def get(self, request, pk):
        session = get_object_or_404(
            ReviewSession,
            pk=pk,
            student=request.user,
            status=ReviewSession.Status.COMPLETED,
        )
        from apps.reviews.tutor_services import tutor_history_payload

        answer_id = request.GET.get("answer_id")
        if answer_id is not None:
            try:
                answer_id = int(answer_id)
            except (TypeError, ValueError):
                answer_id = None

        return JsonResponse(tutor_history_payload(session, answer_id=answer_id))


class SessionTutorChatView(StudentRequiredMixin, View):
    def post(self, request, pk):
        import json

        from apps.analytics.forms import MistakeConcernForm

        session = get_object_or_404(
            ReviewSession,
            pk=pk,
            student=request.user,
            status=ReviewSession.Status.COMPLETED,
        )
        content_type = (request.content_type or "").lower()
        image = None
        if "multipart/form-data" in content_type:
            message = (request.POST.get("message") or "").strip()
            answer_id = request.POST.get("answer_id")
            form = MistakeConcernForm(
                {"body": message},
                request.FILES,
            )
            if form.is_valid():
                message = form.cleaned_data.get("body") or ""
                image = form.cleaned_data.get("image")
            elif request.FILES.get("image"):
                return JsonResponse(
                    {"error": form.errors.as_text() or "Invalid image."},
                    status=400,
                )
        else:
            try:
                payload = json.loads(request.body.decode() or "{}")
            except json.JSONDecodeError:
                payload = {}
            message = (
                payload.get("message") or request.POST.get("message") or ""
            ).strip()
            answer_id = payload.get("answer_id") or request.POST.get("answer_id")

        if answer_id is not None:
            try:
                answer_id = int(answer_id)
            except (TypeError, ValueError):
                answer_id = None

        from apps.reviews.tutor_services import process_tutor_chat

        result = process_tutor_chat(
            session,
            message,
            answer_id=answer_id,
            image=image,
        )
        if result.get("error"):
            return JsonResponse(result, status=400)
        return JsonResponse(result)
