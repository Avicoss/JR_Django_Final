"""The suite runs against its own settings and its own database, and says so.

Not a test of the application. It is here because the suite once ran against the
development database without anybody noticing until six unrelated assertions failed for
reasons that looked like flakiness: a container-level DJANGO_SETTINGS_MODULE shadowed
the module named in pyproject.toml, and pytest-django prefers the environment variable.
The failures were the tripwire, and a tripwire made of six tests that happen to assert
query counts is one a smaller catalogue or a luckier ordering would step straight over.

What makes this dangerous rather than untidy is the second assertion. pytest-django
truncates and rewrites whatever database it is pointed at; pointed at the one a
developer has been building a catalogue in all day, a green run is indistinguishable
from a green run that destroyed it.
"""

import pytest
from django.conf import settings
from django.db import connection

EXPECTED_SETTINGS_MODULE = "config.settings.test"


def test_the_suite_runs_under_the_test_settings() -> None:
    assert settings.SETTINGS_MODULE == EXPECTED_SETTINGS_MODULE, (
        f"the suite is running under {settings.SETTINGS_MODULE}, not "
        f"{EXPECTED_SETTINGS_MODULE} -- something in the environment is shadowing the "
        "module pyproject.toml names, and every assertion below it is being made "
        "against the wrong configuration"
    )


@pytest.mark.django_db
def test_the_suite_is_not_pointed_at_the_development_database() -> None:
    """Django names the run's database by prefixing the configured one with test_.

    Asserting the prefix rather than a literal name keeps this true when DATABASE_URL
    changes, which it does between a laptop, the compose stack and CI. The django_db
    marker is what makes the assertion mean anything: without it the connection is
    never opened for this test and reports the configured name rather than the one
    pytest-django created and pointed the run at.
    """
    in_use = connection.settings_dict["NAME"]

    assert in_use.startswith("test_"), (
        f"the suite is connected to {in_use!r}, which is not a database Django created "
        "for this run -- pytest-django truncates what it is given, so this would be "
        "destroying real data rather than testing against a copy"
    )
