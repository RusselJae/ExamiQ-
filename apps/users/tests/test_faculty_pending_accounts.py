"""Faculty-managed pending student accounts."""

import pytest
from django.urls import reverse

from apps.users.models import PendingStudentRegistration, User


@pytest.mark.django_db
class TestFacultyPendingAccounts:
    def test_faculty_adds_pending_account_with_name_and_type(self, client, professor):
        client.force_login(professor)
        response = client.post(
            reverse("analytics_professor:pending_account_add"),
            {
                "student_number": "202400001",
                "student_name": "Juan Dela Cruz",
                "student_type": "irregular",
            },
        )

        assert response.status_code == 302
        entry = PendingStudentRegistration.objects.get(student_number="202400001")
        assert entry.student_name == "Juan Dela Cruz"
        assert entry.is_irregular is True
        assert entry.created_by == professor

    def test_pending_account_lookup_returns_recorded_details(self, client, professor):
        PendingStudentRegistration.objects.create(
            student_number="202400002",
            student_name="Ana Santos",
            is_irregular=True,
            created_by=professor,
        )
        client.force_login(professor)

        response = client.get(
            reverse("analytics_professor:pending_account_lookup"),
            {"student_number": "202400002"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["found"] is True
        assert data["name"] == "Ana Santos"
        assert data["student_type"] == "Irregular"

    def test_pending_account_lookup_returns_registered_student(
        self, client, professor, student
    ):
        student.first_name = "Maria"
        student.last_name = "Clara"
        student.middle_name = ""
        student.student_number = "202400003"
        student.save(
            update_fields=["first_name", "last_name", "middle_name", "student_number"]
        )
        client.force_login(professor)

        response = client.get(
            reverse("analytics_professor:pending_account_lookup"),
            {"student_number": "202400003"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["found"] is True
        assert data["name"] == "Maria Clara"

    def test_faculty_removes_unclaimed_pending_account(self, client, professor):
        entry = PendingStudentRegistration.objects.create(
            student_number="202400009",
            student_name="To Remove",
            created_by=professor,
        )
        client.force_login(professor)

        response = client.post(
            reverse("analytics_professor:pending_account_remove", args=[entry.pk])
        )

        assert response.status_code == 302
        assert not PendingStudentRegistration.objects.filter(pk=entry.pk).exists()

    def test_coordinator_cannot_access_faculty_pending_accounts(
        self, client, chairperson
    ):
        client.force_login(chairperson)
        response = client.get(reverse("analytics_professor:pending_account_list"))
        assert response.status_code == 403
