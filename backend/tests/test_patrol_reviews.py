import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

# 测试用独立 SQLite 库；core.db 在导入时读取环境变量，须先设置。
_DB = os.path.join(tempfile.mkdtemp(prefix='patrol-test-'), 'test.db')
os.environ.setdefault('DATABASE_URL', f'sqlite+pysqlite:///{_DB}')
os.environ.setdefault('REDIS_URL', 'redis://127.0.0.1:6399/0')
os.environ.setdefault('JWT_SECRET', 'test-secret')
os.environ.setdefault('SEED_DEMO', 'false')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import delete, select  # noqa: E402

from core.db import metadata, engine, transaction  # noqa: E402
import core.audit  # noqa: E402,F401  注册 audit_trail 表
from domain import patrol_reviews_service as patrol  # noqa: E402
from domain.crease_samples_model import crease_samples  # noqa: E402
from domain.crease_samples_service import capture_crease, verify_crease  # noqa: E402
from domain.crease_samples_schemas import CaptureCrease, VerifyCrease  # noqa: E402
from domain.flag_archive_model import flag_archive  # noqa: E402
from domain.patrol_reviews_model import (correction_slips, patrol_checks,  # noqa: E402
                                         review_recomputes, review_tickets)

BASE = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
USER = {'sub': 'reviewer@demo.test', 'role': 'reviewer'}


def hour(n):
    return BASE + timedelta(hours=n)


@pytest.fixture(autouse=True)
def clean():
    metadata.create_all(engine)
    with transaction() as conn:
        for table in (correction_slips, review_tickets, patrol_checks,
                      review_recomputes, crease_samples, flag_archive):
            conn.execute(delete(table))
    yield


def flag(conn, code, material='提花棉', heritage=False):
    conn.execute(flag_archive.insert().values(code=code, material=material,
                                              heritage=heritage, displayed=False))


def crease(conn, code, flag_code, at, depth=3.1, width=10.1, lines=5, signed=True):
    conn.execute(crease_samples.insert().values(
        code=code, flag=flag_code, depth=depth, width=width, lines=lines,
        signed=signed, measured_at=at))


def reference_series(conn, code='FLAG-REF', shifts=(0, 1, 2, 3, 4, 5, 6)):
    """同面料另一面旗：小幅往返的正常历史。"""
    flag(conn, code)
    values = [3.10, 3.12, 3.11, 3.13, 3.12, 3.14, 3.13]
    for index, shift in enumerate(shifts):
        crease(conn, f'{code[:-4]}-{index}', code, hour(shift), depth=values[index])


def add_capture(conn, code, flag_code, at, **kw):
    capture_crease(conn, USER, CaptureCrease(code=code, flag=flag_code,
                                             depth=kw.get('depth', 3.1),
                                             width=kw.get('width', 10.1),
                                             lines=kw.get('lines', 5),
                                             measured_at=at))


def tickets(conn):
    return [dict(row) for row in conn.execute(select(review_tickets).order_by(
        review_tickets.c.code)).mappings()]


def test_late_sample_splits_pending_ticket_and_dispatches_both_segments():
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')
        crease(conn, 'A1', 'FLAG-A', hour(0))
        crease(conn, 'A3', 'FLAG-A', hour(10), depth=3.9)

    with transaction() as conn:
        patrol.recompute_flag(conn, 'FLAG-A')
        found = tickets(conn)
        assert len(found) == 1 and found[0]['status'] == 'pending'
        original = found[0]['code']

    # 晚到记录：实测时间落在 A1 与 A3 之间，本身也与两侧都超界。
    with transaction() as conn:
        add_capture(conn, 'A2', 'FLAG-A', hour(5), depth=6.0)
        add_verify = verify_crease(conn, USER, VerifyCrease(sample='A2'))
        assert add_verify['signed'] is True

    with transaction() as conn:
        found = tickets(conn)
        by_code = {row['code']: row for row in found}
        assert by_code[original]['status'] == 'cancelled'
        assert by_code[original]['active_key'] is None
        children = [row for row in found if row['parent_code'] == original]
        assert len(children) == 2
        assert all(row['status'] == 'pending' for row in children)
        assert {(row['left_sample'], row['right_sample']) for row in children} == {
            ('A1', 'A2'), ('A2', 'A3')}
        # 拆分沿用原判据：每段上界与原单完全一致。
        assert all(row['baseline']['upper'] == by_code[original]['baseline']['upper']
                   for row in children)


def test_claimed_ticket_archived_with_correction_slip_for_both_segments():
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')
        crease(conn, 'A1', 'FLAG-A', hour(0))
        crease(conn, 'A3', 'FLAG-A', hour(10), depth=3.9)

    with transaction() as conn:
        patrol.recompute_flag(conn, 'FLAG-A')
        original = tickets(conn)[0]['code']
        patrol.claim_ticket(conn, {'sub': 'operator@demo.test', 'role': 'operator'},
                            type('D', (), {'ticket': original}))

    with transaction() as conn:
        add_capture(conn, 'A2', 'FLAG-A', hour(5), depth=3.11)
        verify_crease(conn, USER, VerifyCrease(sample='A2'))

    with transaction() as conn:
        found = {row['code']: row for row in tickets(conn)}
        assert found[original]['status'] == 'archived'
        slips = [dict(row) for row in conn.execute(select(correction_slips)).mappings()]
        assert len(slips) == 1
        slip = slips[0]
        assert slip['ticket_code'] == original
        assert slip['holder'] == 'operator@demo.test'
        # 插入点左侧平稳、右侧仍超界：更正单须逐段说明“各要不要查”。
        assert slip['left_required'] is False
        assert slip['right_required'] is True
        assert '无需复查' in slip['note']
        assert '需要复查' in slip['note']
        assert len(slip['segments']) == 2
        assert slip['segments'][0]['required'] is False
        assert slip['segments'][1]['required'] is True
        assert slip['segments'][1]['ticket_code'] is not None
        assert slip['left_ticket_code'] is None
        assert slip['right_ticket_code'] == slip['segments'][1]['ticket_code']


def test_second_backfill_during_recompute_uses_latest_neighbours():
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')
        crease(conn, 'A1', 'FLAG-A', hour(0))
        crease(conn, 'A4', 'FLAG-A', hour(12), depth=3.9)

    with transaction() as conn:
        patrol.recompute_flag(conn, 'FLAG-A')
        first = tickets(conn)[0]['code']

    # 第一次复算：插入 A3，把 A1→A4 拆成 A1→A3、A3→A4。
    with transaction() as conn:
        add_capture(conn, 'A3', 'FLAG-A', hour(9), depth=3.12)
        verify_crease(conn, USER, VerifyCrease(sample='A3'))

    # 第二次复算前又补录 A2，落在 A1→A3 之间：派单必须按最新相邻巡查。
    with transaction() as conn:
        add_capture(conn, 'A2', 'FLAG-A', hour(4), depth=6.0)
        verify_crease(conn, USER, VerifyCrease(sample='A2'))
        patrol.recompute_flag(conn, 'FLAG-A')

    with transaction() as conn:
        found = [row for row in tickets(conn) if row['status'] in ('pending', 'claimed')]
        pairs = {(row['left_sample'], row['right_sample']) for row in found}
        # 第二次补录后最新相邻关系是 A1→A2、A2→A3、A3→A4；
        # A1→A3 与 A1→A4 都已不相邻，不能留在活跃集合里。
        assert pairs == {('A1', 'A2'), ('A2', 'A3'), ('A3', 'A4')}
        assert first not in {row['code'] for row in found}
        cancelled = {row['code']: row['status'] for row in tickets(conn)}
        assert cancelled[first] in ('cancelled', 'archived')


def test_retry_recompute_is_idempotent_and_resumes_job():
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')
        crease(conn, 'A1', 'FLAG-A', hour(0))
        crease(conn, 'A3', 'FLAG-A', hour(10), depth=3.9)

    class Data:
        flag = 'FLAG-A'
        token = None

    first = patrol.recompute_job(transaction, USER, Data())
    assert first['status'] == 'completed'
    token = first['token']
    with transaction() as conn:
        before = tickets(conn)
        count_before = len(before)
        assert count_before == 1

    # 同一作业号续跑：已完成直接返回，不新增待办。
    class Resume(Data):
        token = None

    resumed = Resume()
    resumed.token = token
    repeat = patrol.recompute_job(transaction, USER, resumed)
    assert repeat['status'] == 'completed'
    with transaction() as conn:
        assert len(tickets(conn)) == count_before

    # 同一范围重新发起新作业：判定记录已在，仍不新增待办。
    fresh = patrol.recompute_job(transaction, USER, Data())
    assert fresh['status'] == 'completed' and fresh['token'] != token
    with transaction() as conn:
        assert len(tickets(conn)) == count_before


def test_resume_after_interruption_keeps_cursor_and_avoids_duplicates():
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')
        crease(conn, 'A1', 'FLAG-A', hour(0))
        crease(conn, 'A3', 'FLAG-A', hour(10), depth=3.9)

    class Data:
        flag = None
        token = None

    calls = {'n': 0}
    real = patrol.recompute_flag

    def flaky(conn, flag_code):
        calls['n'] += 1
        if calls['n'] == 2:
            raise RuntimeError('worker killed mid-job')
        return real(conn, flag_code)

    patrol.recompute_flag = flaky
    try:
        with pytest.raises(RuntimeError):
            patrol.recompute_job(transaction, USER, Data())
    finally:
        patrol.recompute_flag = real

    with transaction() as conn:
        job = conn.execute(select(review_recomputes)).mappings().one()
        assert job['status'] == 'failed'
        assert job['cursor'] == 1
        token = job['code']
        after_crash = tickets(conn)

    class Resume(Data):
        token = None

    resumed = Resume()
    resumed.token = token
    final = patrol.recompute_job(transaction, USER, resumed)
    assert final['status'] == 'completed'
    with transaction() as conn:
        after_retry = tickets(conn)
        # 重试不新增待办：编号集合与中断时一致（中断前那一面旗已提交）。
        assert {row['code'] for row in after_retry} == {row['code'] for row in after_crash}


def test_insufficient_reference_blocks_dispatch_without_error():
    with transaction() as conn:
        flag(conn, 'FLAG-A', material='生丝')
        crease(conn, 'A1', 'FLAG-A', hour(0))
        crease(conn, 'A3', 'FLAG-A', hour(10), depth=3.9)

    with transaction() as conn:
        summary = patrol.recompute_flag(conn, 'FLAG-A')
        assert summary['insufficient_reference'] is True
        assert tickets(conn) == []


def test_backfill_outside_ticket_window_leaves_ticket_untouched():
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')
        crease(conn, 'A1', 'FLAG-A', hour(10))
        crease(conn, 'A3', 'FLAG-A', hour(20), depth=3.9)

    with transaction() as conn:
        patrol.recompute_flag(conn, 'FLAG-A')
        original = tickets(conn)[0]['code']

    # 晚到记录早于原单左端点，不落在被复查区间内，原单保持待领取。
    with transaction() as conn:
        add_capture(conn, 'A0', 'FLAG-A', hour(0), depth=3.12)
        verify_crease(conn, USER, VerifyCrease(sample='A0'))

    with transaction() as conn:
        found = {row['code']: row for row in tickets(conn)}
        assert found[original]['status'] == 'pending'
        assert found[original]['active_key'] == 'FLAG-A|A1|A3'


def test_second_backfill_splits_split_child_and_cascades():
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A', material='提花棉')
        crease(conn, 'P0', 'FLAG-A', hour(0))
        crease(conn, 'P4', 'FLAG-A', hour(40), depth=3.95)

    with transaction() as conn:
        patrol.recompute_flag(conn, 'FLAG-A')
        root = [row for row in tickets(conn) if row['status'] == 'pending'][0]['code']

    # 连续两次晚到补录，每次都会拆一次当前活跃单。
    with transaction() as conn:
        add_capture(conn, 'P2', 'FLAG-A', hour(20), depth=6.2)
        verify_crease(conn, USER, VerifyCrease(sample='P2'))
    with transaction() as conn:
        add_capture(conn, 'P1', 'FLAG-A', hour(10), depth=3.12)
        verify_crease(conn, USER, VerifyCrease(sample='P1'))

    with transaction() as conn:
        series = [row['code'] for row in patrol.ordered_signed(conn, 'FLAG-A')]
        assert series == ['P0', 'P1', 'P2', 'P4']
        active = [row for row in tickets(conn) if row['status'] in ('pending', 'claimed')]
        pairs = {(row['left_sample'], row['right_sample']) for row in active}
        # 最新相邻对：P0→P1 平稳、P1→P2 超界、P2→P4 超界。
        assert pairs == {('P1', 'P2'), ('P2', 'P4')}
        statuses = {row['code']: row['status'] for row in tickets(conn)}
        assert statuses[root] == 'cancelled'
        # 没有两段重复覆盖同一对相邻巡查。
        assert len(active) == len(pairs)


def test_stopped_ticket_cannot_be_claimed():
    from fastapi import HTTPException

    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')
        crease(conn, 'A1', 'FLAG-A', hour(0))
        crease(conn, 'A3', 'FLAG-A', hour(10), depth=3.9)
    with transaction() as conn:
        patrol.recompute_flag(conn, 'FLAG-A')
        original = tickets(conn)[0]['code']
    with transaction() as conn:
        add_capture(conn, 'A2', 'FLAG-A', hour(5), depth=3.11)
        verify_crease(conn, USER, VerifyCrease(sample='A2'))
    with transaction() as conn:
        with pytest.raises(HTTPException) as caught:
            patrol.claim_ticket(conn, USER, type('D', (), {'ticket': original}))
        assert caught.value.status_code == 409


def test_learning_uses_only_other_flags_of_same_material():
    with transaction() as conn:
        flag(conn, 'FLAG-REF', material='提花棉')
        for index, value in enumerate([3.10, 3.12, 3.11, 3.13, 3.12]):
            crease(conn, f'R{index}', 'FLAG-REF', hour(index), depth=value)
        flag(conn, 'FLAG-OTHER', material='生丝')
        for index, value in enumerate([1.0, 9.0, 1.0, 9.0, 1.0]):
            crease(conn, f'O{index}', 'FLAG-OTHER', hour(index), depth=value)
        flag(conn, 'FLAG-A', material='提花棉')

    with transaction() as conn:
        baseline = patrol.learn_baseline(conn, {'code': 'FLAG-A', 'material': '提花棉'})
        assert baseline['reference_flags'] == ['FLAG-REF']
        # 上界紧贴同面料小波动，而不是被生丝旗的大幅摆动拉宽。
        assert baseline['upper']['depth'] < 1.0


def test_split_segments_keep_original_criterion_even_if_learning_changes():
    """晚到样条改变了参照样本；已拆分分段的判定不得被重新学习的范围覆盖。"""
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')
        crease(conn, 'A1', 'FLAG-A', hour(0))
        crease(conn, 'A3', 'FLAG-A', hour(10), depth=3.9)

    with transaction() as conn:
        patrol.recompute_flag(conn, 'FLAG-A')
        original = tickets(conn)[0]
        assert original['status'] == 'pending'

    with transaction() as conn:
        add_capture(conn, 'A2', 'FLAG-A', hour(5), depth=3.12)
        verify_crease(conn, USER, VerifyCrease(sample='A2'))

    with transaction() as conn:
        split_checks = [row for row in patrol.list_checks(conn)
                        if row['parent_ticket'] == original['code']]
        assert len(split_checks) == 2
        frozen = split_checks[0]['baseline']['upper']

    # 再补一条同面料、变化很大的参照样条，重新学习上界会明显变宽。
    with transaction() as conn:
        flag(conn, 'FLAG-WIDE', material='提花棉')
        crease(conn, 'W1', 'FLAG-WIDE', hour(0), depth=1.0)
        crease(conn, 'W2', 'FLAG-WIDE', hour(1), depth=9.0)
        crease(conn, 'W3', 'FLAG-WIDE', hour(2), depth=1.0)
        patrol.recompute_flag(conn, 'FLAG-A')

    with transaction() as conn:
        after = [row for row in patrol.list_checks(conn)
                 if row['parent_ticket'] == original['code']]
        # 拆分判定没有新增第二条，也没有被新范围改写。
        assert len(after) == 2
        assert all(row['baseline']['upper'] == frozen for row in after)
        shown = patrol.list_series(conn, 'FLAG-A')[0]
        moved = [adj for adj in shown['adjacent'] if adj['source'] == 'settled']
        assert len(moved) == 2


def test_measured_at_normalised_to_utc_so_offsets_do_not_reorder():
    with transaction() as conn:
        reference_series(conn)
        flag(conn, 'FLAG-A')

    # 10:00+08:00 实际早于 03:00Z；若按字符串/本地时间排序会颠倒。
    with transaction() as conn:
        add_capture(conn, 'Z1', 'FLAG-A', datetime(2026, 11, 1, 10, 0,
                                                   tzinfo=timezone(timedelta(hours=8))))
    with transaction() as conn:
        add_capture(conn, 'Z2', 'FLAG-A', datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc))
        verify_crease(conn, USER, VerifyCrease(sample='Z1'))
        verify_crease(conn, USER, VerifyCrease(sample='Z2'))
        order = [row['code'] for row in patrol.ordered_signed(conn, 'FLAG-A')]
        assert order == ['Z1', 'Z2']
        stored = next(row for row in patrol.ordered_signed(conn, 'FLAG-A')
                      if row['code'] == 'Z1')['measured_at']
        # SQLite 读回为 naive；值必须已是 UTC 10:00+08:00 → 02:00。
        if stored.tzinfo is not None:
            stored = stored.astimezone(timezone.utc)
        assert (stored.hour, stored.minute) == (2, 0)
