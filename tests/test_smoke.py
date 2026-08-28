import pytest
from django.core.management import call_command
from django.test import Client


def test_system_checks_report_no_issues() -> None:
    call_command("check", fail_level="WARNING")


@pytest.mark.django_db
def test_openapi_schema_is_served(client: Client) -> None:
    response = client.get("/api/schema/")

    assert response.status_code == 200
