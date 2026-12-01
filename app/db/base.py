"""Base declarativa y helper de tipo JSON portable (JSONB en PostgreSQL, JSON en SQLite)."""

from __future__ import annotations

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase


def JSONType():
    """JSON portable: JSONB nativo en PostgreSQL, JSON clásico en SQLite (tests)."""
    return JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass
