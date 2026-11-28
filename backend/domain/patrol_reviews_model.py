from datetime import datetime, timezone

from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Integer, JSON,
                        String, Table, Text, UniqueConstraint)

from core.db import metadata


def _now():
    return datetime.now(timezone.utc)


# 每对相邻签认巡查在同一判据来源下只判定一次；复算和重试都以此为准。
# parent_ticket 为空串表示常规巡查判定，否则表示某张复查单拆分出的分段判定。
patrol_checks = Table('patrol_checks', metadata,
    Column('code', String(64), primary_key=True),
    Column('flag', String(160), ForeignKey('flag_archive.code'), nullable=False),
    Column('material', String(160), nullable=False),
    Column('left_sample', String(160), ForeignKey('crease_samples.code'), nullable=False),
    Column('right_sample', String(160), ForeignKey('crease_samples.code'), nullable=False),
    Column('left_at', DateTime(timezone=True), nullable=False),
    Column('right_at', DateTime(timezone=True), nullable=False),
    Column('score', Float, nullable=False),
    Column('upper', JSON, nullable=False),
    Column('baseline', JSON, nullable=False),
    Column('detail', JSON, nullable=False),
    Column('required', Boolean, nullable=False),
    Column('parent_ticket', String(64), nullable=False, default=''),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_now),
    UniqueConstraint('flag', 'left_sample', 'right_sample', 'parent_ticket',
                     name='patrol_checks_pair'),
)


# 复查单：一次相邻巡查变化超出同面料正常范围时派出。
# active_key 只在一张单仍在流程中（pending/claimed）时有值，
# 用唯一约束保证重复复算或重试不会新增待办。
review_tickets = Table('review_tickets', metadata,
    Column('code', String(64), primary_key=True),
    Column('flag', String(160), ForeignKey('flag_archive.code'), nullable=False),
    Column('material', String(160), nullable=False),
    Column('left_sample', String(160), ForeignKey('crease_samples.code'), nullable=False),
    Column('right_sample', String(160), ForeignKey('crease_samples.code'), nullable=False),
    Column('left_at', DateTime(timezone=True), nullable=False),
    Column('right_at', DateTime(timezone=True), nullable=False),
    Column('status', String(16), nullable=False),          # pending/claimed/archived/cancelled
    Column('claimed_by', String(100), nullable=True),
    Column('claimed_at', DateTime(timezone=True), nullable=True),
    Column('origin', String(16), nullable=False),          # patrol / split
    Column('parent_code', String(64), nullable=True),      # 拆分前的原复查单
    Column('delta', JSON, nullable=False),
    Column('baseline', JSON, nullable=False),              # 判据快照，拆分时原样沿用
    Column('score', Float, nullable=False),
    Column('active_key', String(255), nullable=True, unique=True),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_now),
    Column('updated_at', DateTime(timezone=True), nullable=False, default=_now),
)


# 更正单：原复查单已被领受后又拆成两段时发给原保管员。
correction_slips = Table('correction_slips', metadata,
    Column('code', String(64), primary_key=True),
    Column('ticket_code', String(64), ForeignKey('review_tickets.code'), nullable=False),
    Column('holder', String(100), nullable=False),
    Column('flag', String(160), ForeignKey('flag_archive.code'), nullable=False),
    Column('inserted_sample', String(160), ForeignKey('crease_samples.code'), nullable=False),
    Column('left_sample', String(160), ForeignKey('crease_samples.code'), nullable=False),
    Column('right_sample', String(160), ForeignKey('crease_samples.code'), nullable=False),
    Column('left_required', Boolean, nullable=False),
    Column('right_required', Boolean, nullable=False),
    Column('left_ticket_code', String(64), nullable=True),
    Column('right_ticket_code', String(64), nullable=True),
    Column('segments', JSON, nullable=False),
    Column('note', Text, nullable=False),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_now),
)


# 复算作业：记录游标，进程中断后可用同一作业号续算。
review_recomputes = Table('review_recomputes', metadata,
    Column('code', String(64), primary_key=True),
    Column('owner', String(100), nullable=False),
    Column('flag', String(160), nullable=True),
    Column('status', String(16), nullable=False),          # running / completed
    Column('cursor', Integer, nullable=False),
    Column('flags', JSON, nullable=False),
    Column('results', JSON, nullable=False),
    Column('last_error', Text, nullable=True),
    Column('created_at', DateTime(timezone=True), nullable=False, default=_now),
    Column('updated_at', DateTime(timezone=True), nullable=False, default=_now),
    Column('finished_at', DateTime(timezone=True), nullable=True),
)
