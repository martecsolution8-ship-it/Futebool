"""Feed de notificações da app Android: derivado de prognósticos publicados."""
from datetime import datetime, timedelta, timezone

from app.models.intelligence import ModelVersion, Prediction, PredictionStatus
from test_published_picks import _picks  # noqa: F401  (garante o mesmo ambiente de teste)
from test_strength_engine import _league


def _make_pick(db, fixture, status, correct=None, published=True):
    model = db.query(ModelVersion).first()
    if model is None:
        model = ModelVersion(code="t", version="1", algorithm="x")
        db.add(model); db.commit()
    now = datetime.now(timezone.utc)
    p = Prediction(fixture_id=fixture.id, model_version_id=model.id, market="1X2", selection="HOME",
                   probability=0.6, confidence=0.6, data_quality=0.8,
                   rationale={"published_pick": published}, status=status, is_correct=correct,
                   generated_at=now, settled_at=now if status == PredictionStatus.SETTLED else None)
    db.add(p); db.commit()
    return p


def test_first_call_returns_only_server_time(client):
    body = client.get("/api/v1/intelligence/app-notifications").json()
    assert body["items"] == [] and body["server_time"] > 0


def test_new_pick_won_and_lost_are_reported(client, db):
    from app.models.sports import Fixture
    _league(db)
    fixtures = db.query(Fixture).limit(3).all()
    _make_pick(db, fixtures[0], PredictionStatus.PENDING)
    _make_pick(db, fixtures[1], PredictionStatus.SETTLED, correct=True)
    _make_pick(db, fixtures[2], PredictionStatus.SETTLED, correct=False)
    since = int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp() * 1000)
    items = client.get(f"/api/v1/intelligence/app-notifications?since={since}").json()["items"]
    assert {i["type"] for i in items} == {"new_pick", "pick_won", "pick_lost"}
    assert len({i["id"] for i in items}) == 3


def test_unpublished_and_old_items_are_ignored(client, db):
    from app.models.sports import Fixture
    _league(db)
    fx = db.query(Fixture).first()
    _make_pick(db, fx, PredictionStatus.PENDING, published=False)
    since = int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp() * 1000)
    assert client.get(f"/api/v1/intelligence/app-notifications?since={since}").json()["items"] == []
