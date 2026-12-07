"""Correctness tests for scheduler/retrain.py -- the scheduled-retrain + champion/challenger tick.
Uses real DB-backed Fixture/Result rows (via the `db` fixture) since retrain_* reads through
`load_finished_matches`, not raw MatchRecord lists.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

from db.models import Fixture, ModelStatus, Result
from features.pointintime import MatchRecord
from models import registry
from scheduler import retrain

COMPETITION = "PL"
TEAMS = ["Alpha", "Bravo", "Charlie", "Delta"]


def _gen_matches(n: int, start=datetime(2024, 1, 1, tzinfo=timezone.utc)) -> list[MatchRecord]:
    matches = []
    date = start
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1) % 4]
        hg, ag = (i * 7) % 4, (i * 3 + 1) % 4
        matches.append(MatchRecord(date=date, home=home, away=away, home_goals=hg, away_goals=ag))
        date += timedelta(days=3)
    return matches


def _seed(db, matches: list[MatchRecord]) -> None:
    for i, m in enumerate(matches):
        fixture = Fixture(
            sport="football", source="football_data", source_event_id=f"{COMPETITION}-{i}",
            competition_code=COMPETITION, competition_name="Premier League",
            home_name=m.home, away_name=m.away, kickoff_utc=m.date, status="FINISHED",
        )
        db.add(fixture)
        db.flush()
        db.add(Result(fixture_id=fixture.id, home_score=m.home_goals, away_score=m.away_goals))
    db.flush()


@pytest.fixture(autouse=True)
def _artifact_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(retrain, "ARTIFACT_DIR", str(tmp_path))


def test_first_poisson_elo_retrain_promotes_unconditionally(db):
    _seed(db, _gen_matches(90))
    run = retrain.retrain_poisson_elo(db, COMPETITION)
    assert run.promoted is True
    assert "no prior champion" in run.result
    champion = registry.get_champion(db, "football", "poisson_elo_form")
    assert champion is not None


def test_second_poisson_elo_retrain_on_identical_data_is_a_tie_and_is_discarded(db):
    _seed(db, _gen_matches(90))
    first_run = retrain.retrain_poisson_elo(db, COMPETITION)
    champion_after_first = registry.get_champion(db, "football", "poisson_elo_form")

    second_run = retrain.retrain_poisson_elo(db, COMPETITION)

    assert second_run.promoted is False
    champion_after_second = registry.get_champion(db, "football", "poisson_elo_form")
    assert champion_after_second.id == champion_after_first.id  # unchanged


def test_first_logreg_retrain_promotes_and_writes_an_artifact(db):
    _seed(db, _gen_matches(90))
    run = retrain.retrain_logreg(db, COMPETITION)
    assert run.promoted is True
    champion = registry.get_champion(db, "football", "logreg")
    assert champion is not None
    assert champion.artifact_path is not None
    assert os.path.exists(champion.artifact_path)


def test_second_logreg_retrain_on_identical_data_is_a_tie_and_is_discarded(db):
    _seed(db, _gen_matches(90))
    retrain.retrain_logreg(db, COMPETITION)
    champion_after_first = registry.get_champion(db, "football", "logreg")

    second_run = retrain.retrain_logreg(db, COMPETITION)

    assert second_run.promoted is False
    champion_after_second = registry.get_champion(db, "football", "logreg")
    assert champion_after_second.id == champion_after_first.id


def test_logreg_retrain_with_too_little_data_discards_without_crashing(db):
    _seed(db, _gen_matches(5))
    run = retrain.retrain_logreg(db, COMPETITION)
    assert run.promoted is False
    assert "not enough" in run.result
    assert registry.get_champion(db, "football", "logreg") is None


def test_retrain_football_runs_both_families_and_commits(db):
    _seed(db, _gen_matches(90))
    runs = retrain.retrain_football(db, COMPETITION)
    assert len(runs) == 2
    assert registry.get_champion(db, "football", "poisson_elo_form") is not None
    assert registry.get_champion(db, "football", "logreg") is not None
