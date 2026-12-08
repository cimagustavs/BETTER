"""Correctness tests for models/registry.py -- champion/challenger status and rollback."""
from db.models import ModelStatus
from models import registry

SPORT, FAMILY = "football", "poisson_elo_form"


def test_register_model_creates_a_shadow_row(db):
    model = registry.register_model(db, sport=SPORT, family=FAMILY, version="v1", metrics={"log_loss": 1.1})
    assert model.status == ModelStatus.SHADOW.value
    assert registry.get_champion(db, SPORT, FAMILY) is None


def test_promote_makes_a_model_champion(db):
    model = registry.register_model(db, sport=SPORT, family=FAMILY, version="v1", metrics={})
    registry.promote(db, model)
    champion = registry.get_champion(db, SPORT, FAMILY)
    assert champion is not None and champion.id == model.id


def test_promoting_a_new_model_retires_the_old_champion(db):
    first = registry.register_model(db, sport=SPORT, family=FAMILY, version="v1", metrics={})
    registry.promote(db, first)
    second = registry.register_model(db, sport=SPORT, family=FAMILY, version="v2", metrics={})
    registry.promote(db, second)

    assert first.status == ModelStatus.RETIRED.value
    champion = registry.get_champion(db, SPORT, FAMILY)
    assert champion.id == second.id


def test_different_families_have_independent_champions(db):
    logreg = registry.register_model(db, sport=SPORT, family="logreg", version="v1", metrics={})
    registry.promote(db, logreg)
    poisson = registry.register_model(db, sport=SPORT, family=FAMILY, version="v1", metrics={})
    registry.promote(db, poisson)

    assert registry.get_champion(db, SPORT, "logreg").id == logreg.id
    assert registry.get_champion(db, SPORT, FAMILY).id == poisson.id


def test_rollback_restores_the_previous_champion(db):
    first = registry.register_model(db, sport=SPORT, family=FAMILY, version="v1", metrics={})
    registry.promote(db, first)
    second = registry.register_model(db, sport=SPORT, family=FAMILY, version="v2", metrics={})
    registry.promote(db, second)

    restored = registry.rollback(db, SPORT, FAMILY)

    assert restored.id == first.id
    assert registry.get_champion(db, SPORT, FAMILY).id == first.id
    assert second.status == ModelStatus.RETIRED.value


def test_rollback_with_no_champion_returns_none(db):
    assert registry.rollback(db, SPORT, FAMILY) is None


def test_rollback_with_nothing_to_roll_back_to_returns_none(db):
    only = registry.register_model(db, sport=SPORT, family=FAMILY, version="v1", metrics={})
    registry.promote(db, only)
    assert registry.rollback(db, SPORT, FAMILY) is None
    assert registry.get_champion(db, SPORT, FAMILY).id == only.id


def test_retire_clears_champion_status(db):
    model = registry.register_model(db, sport=SPORT, family=FAMILY, version="v1", metrics={})
    registry.promote(db, model)
    registry.retire(db, model)
    assert model.status == ModelStatus.RETIRED.value
    assert registry.get_champion(db, SPORT, FAMILY) is None


# --- competition_code isolation (added 2026-12-08, "every big league") ------

def test_different_competitions_have_independent_champions(db):
    pl = registry.register_model(db, sport=SPORT, family=FAMILY, competition_code="PL", version="v1", metrics={})
    registry.promote(db, pl)
    pd = registry.register_model(db, sport=SPORT, family=FAMILY, competition_code="PD", version="v1", metrics={})
    registry.promote(db, pd)

    assert registry.get_champion(db, SPORT, FAMILY, "PL").id == pl.id
    assert registry.get_champion(db, SPORT, FAMILY, "PD").id == pd.id


def test_promoting_one_competitions_challenger_does_not_retire_another_competitions_champion(db):
    pl = registry.register_model(db, sport=SPORT, family=FAMILY, competition_code="PL", version="v1", metrics={})
    registry.promote(db, pl)
    pd_challenger = registry.register_model(
        db, sport=SPORT, family=FAMILY, competition_code="PD", version="v1", metrics={},
    )

    registry.promote(db, pd_challenger)

    assert pl.status == ModelStatus.CHAMPION.value  # untouched by PD's promotion
    assert registry.get_champion(db, SPORT, FAMILY, "PL").id == pl.id


def test_a_competition_with_no_champion_yet_does_not_see_another_competitions_champion(db):
    pl = registry.register_model(db, sport=SPORT, family=FAMILY, competition_code="PL", version="v1", metrics={})
    registry.promote(db, pl)

    assert registry.get_champion(db, SPORT, FAMILY, "PD") is None


def test_rollback_is_scoped_to_its_own_competition(db):
    pl_first = registry.register_model(db, sport=SPORT, family=FAMILY, competition_code="PL", version="v1", metrics={})
    registry.promote(db, pl_first)
    pl_second = registry.register_model(db, sport=SPORT, family=FAMILY, competition_code="PL", version="v2", metrics={})
    registry.promote(db, pl_second)
    pd = registry.register_model(db, sport=SPORT, family=FAMILY, competition_code="PD", version="v1", metrics={})
    registry.promote(db, pd)

    restored = registry.rollback(db, SPORT, FAMILY, "PL")

    assert restored.id == pl_first.id
    assert registry.get_champion(db, SPORT, FAMILY, "PL").id == pl_first.id
    assert registry.get_champion(db, SPORT, FAMILY, "PD").id == pd.id  # untouched
