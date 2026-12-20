import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import get_sessionmaker
from app.notes.models import Tag
from app.notes.service import _tags


def _claim_and_commit(session: Session, names: list[str]) -> list[str]:
    claimed = [tag.name for tag in _tags(session, names)]
    session.commit()
    return claimed


def test_a_new_tag_introduced_by_two_requests_at_once_is_created_once(session: Session) -> None:
    factory = get_sessionmaker()
    with factory() as first, factory() as second, ThreadPoolExecutor(max_workers=1) as pool:
        _tags(first, ["race", "shared"])
        waiting = pool.submit(_claim_and_commit, second, ["shared", "race"])
        time.sleep(0.3)
        assert not waiting.done()
        first.commit()
        assert waiting.result(timeout=10) == ["race", "shared"]

    session.expire_all()
    assert session.scalar(select(func.count()).select_from(Tag)) == 2


def test_existing_tags_are_reused_and_blank_input_creates_nothing(session: Session) -> None:
    first = _tags(session, ["alpha"])
    session.commit()
    again = _tags(session, ["Alpha", "beta"])
    session.commit()
    assert [tag.name for tag in again] == ["alpha", "beta"]
    assert again[0].id == first[0].id
    assert _tags(session, ["", "#"]) == []
