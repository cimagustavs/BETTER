from bot.commands.health import check_db


class _BrokenSession:
    def execute(self, *args, **kwargs):
        raise RuntimeError("connection refused")


def test_check_db_returns_true_for_a_working_session(db):
    assert check_db(db) is True


def test_check_db_returns_false_when_the_query_raises():
    assert check_db(_BrokenSession()) is False
