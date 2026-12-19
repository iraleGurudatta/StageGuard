from datetime import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import main
from app.models import Base, Schedule


def test_automatic_pass_requires_enabled_saved_schedule(monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(main, 'SessionLocal', sessions)
    calls = []
    monkeypatch.setattr(main, 'get_aws_clients', lambda request: ('ec2', 'rds'))
    monkeypatch.setattr(main, 'reconcile_resources', lambda db, clients, dry_run: (
        calls.append(dry_run) or type('Result', (), {'errors': []})()
    ))
    main._scheduled_pass(main.app)
    assert calls == []
    with sessions.begin() as db:
        db.add(Schedule(name='weekday', cron_expression='0 9 * * 1-5', timezone='Asia/Kolkata',
                        active_start=time(9), active_end=time(19), weekdays=[0, 1, 2, 3, 4],
                        is_enabled=True))
    main._scheduled_pass(main.app)
    assert calls == [False]
    engine.dispose()
