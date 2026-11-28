from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Integer, String, Table

from core.db import metadata


def _now():
    return datetime.now(timezone.utc)


crease_samples = Table('crease_samples', metadata,
    Column('code', String(64), primary_key=True),
    Column('flag', String(160), ForeignKey('flag_archive.code'), nullable=False),
    Column('depth', Float, nullable=False),
    Column('width', Float, nullable=False),
    Column('lines', Integer, nullable=False),
    Column('signed', Boolean, nullable=False),
    # 巡查实测时间；缺省由录入时刻补齐，已有库由 core.migrate 回填。
    Column('measured_at', DateTime(timezone=True), nullable=False, default=_now),
    CheckConstraint('depth > 0'),
    CheckConstraint('width > 0'),
    CheckConstraint('lines > 0'),
)
