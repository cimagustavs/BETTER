"""Engine/session wiring. One DATABASE_URL drives local Docker Postgres, Railway's Postgres
add-on, or a Supabase project interchangeably -- they're all just Postgres connection strings,
so picking a host for production is a deployment decision, not a code decision."""
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/better"
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Session:
    return SessionLocal()
