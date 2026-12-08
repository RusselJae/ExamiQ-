"""Integration tests — Course Management and Communication modules.

Maps to section 8.0 of ``docs/functional-testing-checklist.md``. Each role is
limited to three functions:

Student
  1. View the courses available for the year level.
  2. Send a message to the faculty member handling the course section.
  3. Read the faculty reply in the same conversation.

Faculty
  1. View assigned courses in the subject catalog.
  2. Reply to a student conversation.
  3. Start a faculty-to-faculty conversation.

Program Coordinator
  1. Create a course (curriculum subject + catalog offering).
  2. Assign faculty to a course section (offering + exam setup).
  3. Reassign a course section to another faculty member.

The Program Coordinator has no direct chat surface: the Communication module
is limited to student and faculty accounts.
"""

import pytest
from django.urls import reverse

from apps.analytics.chat_services import get_or_create_conversation, post_chat_message
from apps.analytics.models import FacultyMessage, StudentFacultyMessage
from apps.questions.models import Subject
from apps.reviews.models import ExamSetup
from apps.users.assignment_services import create_teaching_assignment
from apps.users.models import Course, TeachingAssignment, User


@pytest.fixture
def bsed_coordinator(coordinator, bsed_program):
    """Coordinator scoped to the programme that manages BSEd Mathematics."""
    coordinator.department = bsed_program.managing_department
    coordinator.save(update_fields=["department"])
    return coordinator


@pytest.fixture
def bsed_professor(professor, bsed_program):
    """Faculty member inside the BSEd Mathematics department."""
    professor.department = bsed_program.managing_department
    professor.save(update_fields=["department"])
    return professor


@pytest.fixture
def bsed_other_professor(db, bsed_program):
    """Second BSEd Mathematics faculty member for peer and reassignment tests."""
    return User.objects.create_user(
        email="bsed.other.prof@test.edu",
        password="testpass123",
        role=User.Role.PROFESSOR,
        department=bsed_program.managing_department,
        first_name="Other",
        last_name="Faculty",
    )


@pytest.fixture
def bsed_course_subject(db, bsed_program, year_level):
    """A course assigned through the coordinator's course management flow."""
    return Subject.objects.create(
        program=bsed_program,
        code="BSED-201",
        name="Advanced Algebra",
        year_level=year_level,
        semester=Subject.Semester.FIRST,
    )


@pytest.fixture
def bsed_other_subject(db, bsed_program, year_level):
    """A catalog course the faculty member does not handle."""
    return Subject.objects.create(
        program=bsed_program,
        code="BSED-202",
        name="Geometry",
        year_level=year_level,
        semester=Subject.Semester.FIRST,
    )


@pytest.fixture
def bsed_teaching_assignment(
    bsed_professor,
    bsed_section,
    bsed_course_subject,
    academic_term,
    bsed_coordinator,
):
    """Coordinator-created teaching load linking faculty, course and section."""
    assignment, _ = create_teaching_assignment(
        professor=bsed_professor,
        program_section=bsed_section,
        subject=bsed_course_subject,
        term=academic_term,
        assigned_by=bsed_coordinator,
    )
    return assignment


@pytest.mark.django_db
class TestStudentCourseCommunication:
    """Student side — one course-management and two communication functions."""

    def test_student_sees_available_courses_for_year_level(
        self, client, bsed_student, bsed_course_subject, subject
    ):
        """Function 1 — the course hub lists the student's year-level courses."""
        client.force_login(bsed_student)

        response = client.get(reverse("analytics_student:materials_hub"))

        assert response.status_code == 200
        subjects = [card["subject"] for card in response.context["subject_cards"]]
        assert bsed_course_subject in subjects
        assert subject not in subjects

    def test_student_sends_message_to_assigned_faculty(
        self, client, bsed_student, bsed_professor, bsed_teaching_assignment
    ):
        """Function 2 — posting to the course faculty creates the thread."""
        client.force_login(bsed_student)

        inbox = client.get(reverse("analytics_student:chat_conversations_api"))
        contact = next(
            item
            for item in inbox.json()["items"]
            if item.get("peer_id") == bsed_professor.pk
        )
        assert contact["peer_name"]

        response = client.post(
            reverse("analytics_student:chat_message"),
            {
                "body": "Could you explain question 3?",
                "peer_id": bsed_professor.pk,
            },
        )

        assert response.status_code == 200
        assert response.json()["ok"] is True
        message = StudentFacultyMessage.objects.get(author=bsed_student)
        assert message.recipient_id == bsed_professor.pk
        assert message.body == "Could you explain question 3?"
        assert bsed_professor.notifications.filter(
            message__icontains="sent you a message"
        ).exists()
        conversation = get_or_create_conversation(bsed_student)
        assert conversation.participating_faculty.filter(pk=bsed_professor.pk).exists()

    def test_student_reads_faculty_reply(
        self, client, bsed_student, bsed_professor, bsed_teaching_assignment
    ):
        """Function 3 — the reply and its notification reach the student."""
        conversation = get_or_create_conversation(bsed_student)
        post_chat_message(conversation, bsed_student, body="I am stuck on item 2.")
        post_chat_message(
            conversation,
            bsed_professor,
            body="Check the common factor first.",
        )

        client.force_login(bsed_student)
        response = client.get(reverse("analytics_student:chat_conversations_api"))

        assert response.status_code == 200
        thread = next(
            item
            for item in response.json()["items"]
            if item.get("peer_id") == bsed_professor.pk
        )
        bodies = [message["body"] for message in thread["messages"]]
        assert "I am stuck on item 2." in bodies
        assert "Check the common factor first." in bodies
        assert bsed_student.notifications.filter(
            message__icontains="Faculty replied"
        ).exists()


@pytest.mark.django_db
class TestFacultyCourseCommunication:
    """Faculty side — one course-management and two communication functions."""

    def test_faculty_course_list_marks_assigned_courses(
        self, client, bsed_professor, bsed_teaching_assignment, bsed_other_subject
    ):
        """Function 1 — handled courses are separated from the rest."""
        client.force_login(bsed_professor)

        response = client.get(reverse("analytics_professor:course_list"))

        assert response.status_code == 200
        handled = {
            card["subject"].pk for card in response.context["handled_course_cards"]
        }
        other = {card["subject"].pk for card in response.context["other_course_cards"]}
        assert bsed_teaching_assignment.subject_id in handled
        assert bsed_other_subject.pk in other

    def test_faculty_replies_to_a_student_message(
        self, client, bsed_student, bsed_professor, bsed_teaching_assignment
    ):
        """Function 2 — the reply is stored and the student is notified."""
        conversation = get_or_create_conversation(bsed_student)
        post_chat_message(
            conversation,
            bsed_student,
            body="May I ask about item 4?",
        )

        client.force_login(bsed_professor)
        response = client.post(
            reverse(
                "analytics_professor:chat_faculty_message",
                args=[conversation.pk],
            ),
            {"body": "Try reversing the operation first."},
        )

        assert response.status_code == 200
        assert response.json()["ok"] is True
        reply = StudentFacultyMessage.objects.get(author=bsed_professor)
        assert reply.body == "Try reversing the operation first."
        assert bsed_student.notifications.filter(
            message__icontains="Faculty replied"
        ).exists()

    def test_faculty_starts_a_peer_conversation(
        self, client, bsed_professor, bsed_other_professor
    ):
        """Function 3 — a faculty-to-faculty thread and notice are created."""
        client.force_login(bsed_professor)

        response = client.post(
            reverse("analytics_professor:faculty_chat_message_start"),
            {
                "peer_id": bsed_other_professor.pk,
                "body": "Can we align the exam coverage?",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["ok"] is True
        assert data["item"]["peer_id"] == bsed_other_professor.pk
        assert FacultyMessage.objects.filter(
            author=bsed_professor,
            body="Can we align the exam coverage?",
        ).exists()
        assert bsed_other_professor.notifications.filter(
            message__icontains="sent you a message"
        ).exists()

        client.force_login(bsed_other_professor)
        inbox = client.get(
            reverse("analytics_professor:faculty_chat_conversations_api")
        )
        thread = next(
            item
            for item in inbox.json()["items"]
            if item["peer_id"] == bsed_professor.pk
        )
        assert thread["messages"][0]["body"] == "Can we align the exam coverage?"


@pytest.mark.django_db
class TestCoordinatorCourseManagement:
    """Coordinator side — course catalog, assignment, and reassignment."""

    def test_coordinator_creates_a_course_offering(
        self, client, bsed_coordinator, bsed_program, year_level
    ):
        """Function 1 — the subject and its catalog offering are provisioned."""
        client.force_login(bsed_coordinator)

        response = client.post(
            reverse("coordinator:subject_list"),
            {
                "code": "MATH301",
                "name": "Discrete Mathematics",
                "year_level": year_level.pk,
                "semester": Subject.Semester.FIRST,
            },
        )

        assert response.status_code == 302
        subject = Subject.objects.get(program=bsed_program, code="MATH301")
        course = Course.objects.get(
            program=bsed_program,
            code="MATH301",
            term="Catalog",
            section="Catalog",
        )
        assert course.professor_id is None
        assert ExamSetup.objects.filter(course=course).exists()

        listing = client.get(reverse("coordinator:subject_list"))
        assert subject in list(listing.context["subjects"])

    def test_coordinator_assigns_faculty_to_a_course_section(
        self,
        client,
        bsed_coordinator,
        bsed_professor,
        bsed_section,
        bsed_course_subject,
        academic_term,
    ):
        """Function 2 — a teaching load, offering, and exam setup are created."""
        client.force_login(bsed_coordinator)

        response = client.post(
            reverse("analytics_chairperson:assignment_create"),
            {
                "professor": bsed_professor.pk,
                "program_sections": [bsed_section.pk],
                "subject": bsed_course_subject.pk,
                "term": academic_term.pk,
            },
        )

        assert response.status_code == 302
        assignment = TeachingAssignment.objects.get(
            professor=bsed_professor,
            program_section=bsed_section,
            subject=bsed_course_subject,
        )
        course = assignment.course
        assert course.professor_id == bsed_professor.pk
        assert course.section == bsed_section.display_label
        assert ExamSetup.objects.filter(course=course).exists()

        client.force_login(bsed_professor)
        listing = client.get(reverse("analytics_professor:course_list"))
        handled = {
            card["subject"].pk for card in listing.context["handled_course_cards"]
        }
        assert bsed_course_subject.pk in handled

    def test_coordinator_reassigns_a_course_section(
        self,
        client,
        bsed_coordinator,
        bsed_professor,
        bsed_other_professor,
        bsed_section,
        bsed_course_subject,
        academic_term,
    ):
        """Function 3 — the load and offering follow the new faculty member."""
        assignment, _ = create_teaching_assignment(
            professor=bsed_professor,
            program_section=bsed_section,
            subject=bsed_course_subject,
            term=academic_term,
            assigned_by=bsed_coordinator,
        )
        client.force_login(bsed_coordinator)

        response = client.post(
            reverse(
                "analytics_chairperson:assignment_reassign",
                args=[assignment.pk],
            ),
            {"professor": bsed_other_professor.pk},
        )

        assert response.status_code == 302
        assignment.refresh_from_db()
        assert assignment.professor_id == bsed_other_professor.pk
        assignment.course.refresh_from_db()
        assert assignment.course.professor_id == bsed_other_professor.pk

        client.force_login(bsed_professor)
        old_listing = client.get(reverse("analytics_professor:course_list"))
        old_handled = {
            card["subject"].pk for card in old_listing.context["handled_course_cards"]
        }
        assert bsed_course_subject.pk not in old_handled

        client.force_login(bsed_other_professor)
        new_listing = client.get(reverse("analytics_professor:course_list"))
        new_handled = {
            card["subject"].pk for card in new_listing.context["handled_course_cards"]
        }
        assert bsed_course_subject.pk in new_handled
