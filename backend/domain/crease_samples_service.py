from datetime import datetime, timezone

from core.records import get, insert, need, update
from domain.crease_samples_model import crease_samples
from domain.flag_archive_model import flag_archive
from domain import patrol_reviews_service as patrol


def capture_crease(conn, user, data):
    asset = get(conn, flag_archive, data.flag, lock=True)
    need(not asset['displayed'], '旗面仍在仪典现场')
    need(0 < data.depth <= 20 and 0 < data.width <= 100 and 1 <= data.lines <= 20, '折痕读数越界')
    fields = data.model_dump()
    # 实测时间缺失时按录入时刻记；晚到补录必须显式给出原实测时间。
    # 统一归一化为 UTC，避免带偏移的时间在按时间排序时错位。
    measured = fields.get('measured_at') or datetime.now(timezone.utc)
    fields['measured_at'] = measured.astimezone(timezone.utc)
    row = insert(conn, crease_samples, **fields, signed=False)
    # 补录即使尚未签认，也不改变巡查序列；签认时才真正触发复查重排。
    return row


def verify_crease(conn, user, data):
    row = get(conn, crease_samples, data.sample, lock=True)
    need(not get(conn, flag_archive, row['flag'])['displayed'], '旗面仍在仪典现场')
    update(conn, crease_samples, data.sample, signed=True)
    # 签认后该样条才进入巡查序列；插入若落在两张已派单之间，就地停领拆分。
    patrol.recompute_flag(conn, row['flag'])
    return get(conn, crease_samples, data.sample)
