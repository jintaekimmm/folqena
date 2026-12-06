"""
migration 명령이 DB에 기록된 revision 중 이 코드가 모르는 것을 찾아내는지 확인한다(DB 연결 없음).
"""

from api.migrate import known_revisions, migration_config, unknown_revisions


def test_known_revisions_include_initial_revision() -> None:
    """
    패키지에 든 migration 목록에 첫 revision이 들어 있는지 확인한다.

    :return: 없음.
    """

    assert "0001_initial" in known_revisions(migration_config())


def test_unknown_revisions_are_empty_for_known_or_empty_database() -> None:
    """
    빈 DB와 이 코드가 아는 revision에서는 모르는 revision이 없다고 판단하는지 확인한다.

    :return: 없음.
    """

    known = known_revisions(migration_config())

    assert unknown_revisions((), known) == []
    assert unknown_revisions(("0001_initial",), known) == []


def test_unknown_revisions_report_newer_database_revision() -> None:
    """
    더 새 버전에서 올린 revision을 모르는 revision으로 돌려주는지 확인한다.

    :return: 없음.
    """

    known = known_revisions(migration_config())

    assert unknown_revisions(("0002_future",), known) == ["0002_future"]
