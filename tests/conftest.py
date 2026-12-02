import pytest

from personal_finance.store import connect


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "test.sqlite")
    yield c
    c.close()
