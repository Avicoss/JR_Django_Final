"""Session-wide pytest fixtures. Kept at the root of `src` so they cover every app's
`tests/` package underneath it -- pytest discovers a conftest.py from each test's own
directory upward, not sideways, so this is the one place a fixture reaches all of them.
"""

import pytest
from django.conf import settings
from django.core.cache import caches


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    """Django's cache is a process-wide store that pytest-django's transaction
    rollback never touches. Without this, a page cached by one test -- the sitemap,
    cached in config.urls since task 7.2 -- would still be the response the next
    test reads back, however different that test's own data is.
    """
    for alias in settings.CACHES:
        caches[alias].clear()
