"""为已有数据库补上巡查所需列；新库由 ``metadata.create_all`` 直接建全。"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect, text


def _add_measured_at(engine):
    inspector = inspect(engine)
    if 'crease_samples' not in set(inspector.get_table_names()):
        return
    columns = {column['name'] for column in inspector.get_columns('crease_samples')}
    if 'measured_at' in columns:
        return
    postgres = engine.dialect.name == 'postgresql'
    column_type = 'TIMESTAMP WITH TIME ZONE' if postgres else 'DATETIME'
    with engine.begin() as conn:
        # 先带默认值加列，兼容已有行；回填后再去掉默认值。
        default = ' DEFAULT CURRENT_TIMESTAMP' if postgres else ' DEFAULT 0'
        conn.execute(text(f'ALTER TABLE crease_samples ADD COLUMN measured_at '
                          f'{column_type} NOT NULL{default}'))
        rows = conn.execute(text('SELECT code FROM crease_samples ORDER BY code')).scalars().all()
        # 老数据没有实测时间：按编号顺序以一小时为间隔回填，保证序列稳定。
        base = datetime.now(timezone.utc) - timedelta(hours=len(rows))
        for position, code in enumerate(rows):
            conn.execute(text('UPDATE crease_samples SET measured_at = :at WHERE code = :code'),
                         {'at': base + timedelta(hours=position), 'code': code})
        if postgres:
            conn.execute(text('ALTER TABLE crease_samples ALTER COLUMN measured_at DROP DEFAULT'))


def bootstrap(engine):
    _add_measured_at(engine)
