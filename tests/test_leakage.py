"""Leakage tests, per PLAN.md's engineering requirements: a feature or prediction for match i
must never be able to depend on anything dated at or after match i's own kickoff.

Two layers are tested, because they have different ways to leak:
- `load_finished_matches`: the SQL cutoff (`kickoff_utc < as_of`) is the one place an off-by-one
  or a timezone bug could leak a not-yet-played (or just-played) match into the "known" set.
- `build_team_stats` / the baselines' `walk_forward`: pure functions of whatever match list
  they're handed, so leakage there would mean a caller accidentally passing `matches[:i+1]` (or
  the whole list) instead of `matches[:i]`. Proven here by truncation invariance: if a longer
  match list's first N entries are identical to a shorter list, the feature/prediction computed
  from "the first N" must be byte-for-byte identical regardless of what comes after N.
"""
from datetime import datetime, timedelta, timezone

from db.models import Fixture, Result
from features import football
from features.pointintime import MatchRecord, load_finished_matches
from models.baselines import football_logreg
from models.deep import football_mlp

TEAMS = ["Alpha", "Bravo", "Charlie", "Delta"]


def _gen_matches(n: int, start=datetime(2024, 1, 1, tzinfo=timezone.utc), score_seed: int = 0) -> list[MatchRecord]:
    """Deterministic, round-robin-ish synthetic history -- no randomness, so a test failure is
    reproducible and isn't itself a source of flakiness."""
    matches = []
    date = start
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1 + score_seed % 2) % 4]
        if home == away:
            away = TEAMS[(i + 2) % 4]
        hg = (i * 7 + score_seed) % 4
        ag = (i * 3 + score_seed + 1) % 4
        matches.append(MatchRecord(date=date, home=home, away=away, home_goals=hg, away_goals=ag))
        date += timedelta(days=3)
    return matches


def test_load_finished_matches_excludes_everything_at_or_after_cutoff(db):
    base = datetime(2026, 6, 1, tzinfo=timezone.utc)
    kickoffs = [base - timedelta(days=10), base - timedelta(seconds=1), base, base + timedelta(days=1)]
    for i, kickoff in enumerate(kickoffs):
        fixture = Fixture(
            sport="football", source="football_data", source_event_id=str(i),
            competition_code="PL", competition_name="Premier League",
            home_name=f"Home{i}", away_name=f"Away{i}", kickoff_utc=kickoff, status="FINISHED",
        )
        db.add(fixture)
        db.flush()
        db.add(Result(fixture_id=fixture.id, home_score=1, away_score=0))
    db.flush()

    loaded = load_finished_matches(db, "PL", as_of=base)
    loaded_ids = {(m.home, m.away) for m in loaded}

    assert ("Home0", "Away0") in loaded_ids    # 10 days before cutoff
    assert ("Home1", "Away1") in loaded_ids    # 1 second before cutoff
    assert ("Home2", "Away2") not in loaded_ids  # exactly at cutoff -- must be excluded
    assert ("Home3", "Away3") not in loaded_ids  # after cutoff


def test_load_finished_matches_is_sorted_oldest_first(db):
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i, offset in enumerate([5, 1, 3]):
        fixture = Fixture(
            sport="football", source="football_data", source_event_id=f"s{i}",
            competition_code="PD", competition_name="La Liga",
            home_name=f"H{i}", away_name=f"A{i}",
            kickoff_utc=base + timedelta(days=offset), status="FINISHED",
        )
        db.add(fixture)
        db.flush()
        db.add(Result(fixture_id=fixture.id, home_score=1, away_score=1))
    db.flush()

    loaded = load_finished_matches(db, "PD", as_of=base + timedelta(days=100))
    assert [m.date for m in loaded] == sorted(m.date for m in loaded)


def test_build_team_stats_depends_only_on_the_prefix_it_was_given():
    short = _gen_matches(20)
    longer = _gen_matches(20) + _gen_matches(30, start=_gen_matches(20)[-1].date + timedelta(days=3), score_seed=99)
    assert longer[:20] == short  # same prefix by construction

    stats_from_short = football.build_team_stats(short)
    stats_from_longer_truncated = football.build_team_stats(longer[:20])

    assert stats_from_short["teams"] == stats_from_longer_truncated["teams"]
    assert stats_from_short["elo"] == stats_from_longer_truncated["elo"]
    assert stats_from_short["base_rate"] == stats_from_longer_truncated["base_rate"]


def test_logreg_walk_forward_prediction_unaffected_by_later_matches():
    shared_prefix = _gen_matches(35)
    base = shared_prefix + _gen_matches(15, start=shared_prefix[-1].date + timedelta(days=3), score_seed=1)
    altered = shared_prefix + _gen_matches(15, start=shared_prefix[-1].date + timedelta(days=3), score_seed=7)
    assert base[:35] == altered[:35]
    assert base != altered  # the tails actually differ, or this test proves nothing

    rows_base = football_logreg.walk_forward(base, warmup=20)
    rows_altered = football_logreg.walk_forward(altered, warmup=20)

    # Rows aren't guaranteed dense (a match can be skipped -- too few training rows, etc.), so
    # match by kickoff date rather than list position. Every generated match has a distinct date.
    prefix_cutoff = shared_prefix[-1].date
    by_date_base = {row["date"]: row for row in rows_base if row["date"] <= prefix_cutoff}
    by_date_altered = {row["date"]: row for row in rows_altered if row["date"] <= prefix_cutoff}

    shared_dates = set(by_date_base) & set(by_date_altered)
    assert shared_dates, "expected at least one scored match before the tails diverge"
    for date in shared_dates:
        assert by_date_base[date]["markets"] == by_date_altered[date]["markets"], (
            f"the match on {date}'s prediction changed when only *later* matches were altered -- leakage"
        )


def test_deep_mlp_walk_forward_prediction_unaffected_by_later_matches():
    # Much longer shared prefix than the logreg test needs: the MLP's MIN_TRAIN_ROWS gate is
    # higher (30 vs 20) AND half of the scorable matches are reserved for fitting the calibration
    # temperature, not reported -- so the shared prefix has to be long enough that some of its
    # *reported* (post-split) predictions still fall before the tails diverge.
    shared_prefix = _gen_matches(90)
    base = shared_prefix + _gen_matches(15, start=shared_prefix[-1].date + timedelta(days=3), score_seed=1)
    altered = shared_prefix + _gen_matches(15, start=shared_prefix[-1].date + timedelta(days=3), score_seed=7)
    assert base[:90] == altered[:90]
    assert base != altered

    rows_base = football_mlp.walk_forward(base, warmup=20)[0]
    rows_altered = football_mlp.walk_forward(altered, warmup=20)[0]

    prefix_cutoff = shared_prefix[-1].date
    by_date_base = {row["date"]: row for row in rows_base if row["date"] <= prefix_cutoff}
    by_date_altered = {row["date"]: row for row in rows_altered if row["date"] <= prefix_cutoff}

    shared_dates = set(by_date_base) & set(by_date_altered)
    assert shared_dates, "expected at least one scored match before the tails diverge"
    for date in shared_dates:
        assert by_date_base[date]["markets"] == by_date_altered[date]["markets"], (
            f"the match on {date}'s prediction changed when only *later* matches were altered -- leakage"
        )
