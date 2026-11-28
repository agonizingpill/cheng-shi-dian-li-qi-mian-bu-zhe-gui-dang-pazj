"""巡查复查：按实测时间串起签认样条，学习同面料正常折痕变化范围并派单。

判据
----
* 只有已签认的样条进入巡查序列，序列按 ``measured_at``（实测时间）排序，
  因此晚到的读数会落在它真实发生的位置，而不是录入顺序。
* “变化”指相邻两次巡查在 depth / width / lines 上的绝对差。
* 正常范围只用**同面料其他旗面**的历史相邻变化估计，每个量纲各自取
  中位数 + 3 × 1.4826 × MAD；任一量纲的变化超出自己的范围即“超界”。
  估计结果在派单时冻结进复查单，拆分时原样沿用，即“沿用原判据”。

流程
----
* 判定结果逐对写入 ``patrol_checks``（flag + 相邻样条唯一），重复复算不会
  重新判定，也不会重复派单。
* 晚到样条插进某张活跃复查单的两个端点之间时，原单先停领：未领取的撤销，
  已领取的留档；随后按当前最新相邻巡查把区间拆成若干段，逐段用原判据复算，
  超界段派新的复查单。原单已被领取时，额外给原保管员发一张更正单，逐段注明
  是否需要复查。
* 复算作业的进度写在 ``review_recomputes``；进程中断后可用同一作业号重试，
  每次都按数据库里的最新序列整轮复算，判定记录、活跃唯一键和样条端点唯一性
  共同保证不会重复派单。
"""

from datetime import datetime, timezone
from hashlib import sha1
from statistics import median
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, select

from core.records import get, insert, need, update
from domain.crease_samples_model import crease_samples
from domain.flag_archive_model import flag_archive
from domain.patrol_reviews_model import (correction_slips, patrol_checks,
                                         review_recomputes, review_tickets)

ACTIVE = ('pending', 'claimed')
MIN_REFERENCE_CHANGES = 2
DIMENSIONS = ('depth', 'width', 'lines')
# 数值比较容差：读数按 mm 记录，0.001 足够吸收浮点噪声。
EPSILON = 1e-9


def now():
    return datetime.now(timezone.utc)


def _code(prefix, seed):
    return prefix + sha1(seed.encode('utf-8')).hexdigest()[:12].upper()


def _pair_key(flag, left, right):
    return f'{flag}|{left}|{right}'


# --------------------------------------------------------------------------- 序列

def ordered_signed(conn, flag):
    """一面旗的签认样条，按实测时间串起来。"""
    query = select(crease_samples).where(and_(
        crease_samples.c.flag == flag,
        crease_samples.c.signed.is_(True),
    )).order_by(crease_samples.c.measured_at, crease_samples.c.code)
    return [dict(row) for row in conn.execute(query).mappings()]


def pair_change(left, right):
    """相邻两次巡查的变化：逐量纲绝对差，外加一个便于排序的强度指标。"""
    delta = {key: float(right[key]) - float(left[key]) for key in DIMENSIONS}
    absolute = {key: abs(value) for key, value in delta.items()}
    return absolute, delta


# --------------------------------------------------------------------------- 学习

def _bound(values):
    """稳健上界：中位数 + 3 × 1.4826 × MAD。

    同面料历史很少、MAD 退化为 0 时，改用 1.5 倍中位数兜底，
    避免把正常的小幅波动全部判成超界。
    """
    center = median(values)
    spread = 1.4826 * median(sorted(abs(value - center) for value in values))
    scale = spread if spread > EPSILON else center * 1.5
    return center + 3 * scale


def _baseline(per_dimension, material, reference_flags):
    upper = {key: _bound(values) for key, values in per_dimension.items()}
    return {
        'material': material,
        'reference_flags': sorted(reference_flags),
        'count': min(len(values) for values in per_dimension.values()),
        'upper': upper,
        'samples': {key: sorted(values) for key, values in per_dimension.items()},
    }


def learn_baseline(conn, flag):
    """用同面料其他旗以往相邻签认样条的变化，学出正常变化范围。"""
    others = conn.execute(select(flag_archive.c.code).where(and_(
        flag_archive.c.material == flag['material'],
        flag_archive.c.code != flag['code'],
    )).order_by(flag_archive.c.code)).scalars().all()
    per_dimension = {key: [] for key in DIMENSIONS}
    references = []
    for code in others:
        rows = ordered_signed(conn, code)
        if len(rows) < 2:
            continue
        references.append(code)
        for left, right in zip(rows, rows[1:]):
            absolute, _ = pair_change(left, right)
            for key in DIMENSIONS:
                per_dimension[key].append(absolute[key])
    if any(len(values) < MIN_REFERENCE_CHANGES for values in per_dimension.values()):
        return None
    return _baseline(per_dimension, flag['material'], references)


def screen(absolute, baseline):
    """任一量纲变化超界即需复查；给出各量纲占上界的比例。"""
    ratios, exceeded = {}, []
    for key in DIMENSIONS:
        limit = baseline['upper'][key]
        if absolute[key] > limit + EPSILON:
            exceeded.append(key)
        if limit > EPSILON:
            ratios[key] = absolute[key] / limit
        else:
            ratios[key] = 0.0 if absolute[key] <= EPSILON else float('inf')
    score = max(ratios.values())
    return bool(exceeded), score, exceeded


# --------------------------------------------------------------------------- 记录

def _check(conn, flag, left, right, parent=''):
    query = select(patrol_checks).where(and_(
        patrol_checks.c.flag == flag,
        patrol_checks.c.left_sample == left,
        patrol_checks.c.right_sample == right,
        patrol_checks.c.parent_ticket == (parent or ''),
    ))
    row = conn.execute(query).mappings().first()
    return dict(row) if row else None


def _settled_check(conn, flag, left, right):
    """这一对相邻巡查是否已经定案（常规判定或某张原单的分段判定）。"""
    query = select(patrol_checks).where(and_(
        patrol_checks.c.flag == flag,
        patrol_checks.c.left_sample == left,
        patrol_checks.c.right_sample == right,
    )).order_by(patrol_checks.c.created_at.desc(), patrol_checks.c.code.desc())
    row = conn.execute(query.limit(1)).mappings().first()
    return dict(row) if row else None


def _active_ticket(conn, flag, left, right, lock=False):
    query = select(review_tickets).where(and_(
        review_tickets.c.flag == flag,
        review_tickets.c.left_sample == left,
        review_tickets.c.right_sample == right,
        review_tickets.c.status.in_(ACTIVE),
    ))
    if lock:
        query = query.with_for_update()
    row = conn.execute(query).mappings().first()
    return dict(row) if row else None


def _record_check(conn, flag, material, left, right, baseline, absolute, delta,
                  required, parent=None):
    parent = parent or ''
    existing = _check(conn, flag, left['code'], right['code'], parent)
    if existing:
        return existing
    _, score, exceeded = screen(absolute, baseline)
    row = {
        'code': _code('PC-', f'{_pair_key(flag, left["code"], right["code"])}|{parent}|1'),
        'flag': flag,
        'material': material,
        'left_sample': left['code'],
        'right_sample': right['code'],
        'left_at': left['measured_at'],
        'right_at': right['measured_at'],
        'score': score,
        'upper': baseline['upper'],
        'baseline': baseline,
        'detail': {'absolute': absolute, 'delta': delta, 'exceeded': exceeded},
        'required': required,
        'parent_ticket': parent,
        'created_at': now(),
    }
    insert(conn, patrol_checks, **row)
    return row


def _new_ticket_code(conn, flag, left, right, parent):
    """同一对巡查可能因撤销后再次超界而重新派单，序号保证编号不撞。"""
    rows = conn.execute(select(review_tickets.c.code).where(and_(
        review_tickets.c.flag == flag,
        review_tickets.c.left_sample == left,
        review_tickets.c.right_sample == right,
    ))).all()
    return _code('RV-', f'{_pair_key(flag, left, right)}|{parent or "patrol"}|{len(rows) + 1}')


def _dispatch(conn, flag, left, right, baseline, score, detail, parent, origin):
    """派一张复查单；同一对活跃巡查永远只有一张。"""
    existing = _active_ticket(conn, flag, left['code'], right['code'], lock=True)
    if existing:
        return existing, False
    stamp = now()
    row = {
        'code': _new_ticket_code(conn, flag, left['code'], right['code'], parent),
        'flag': flag,
        'material': baseline['material'],
        'left_sample': left['code'],
        'right_sample': right['code'],
        'left_at': left['measured_at'],
        'right_at': right['measured_at'],
        'status': 'pending',
        'claimed_by': None,
        'claimed_at': None,
        'origin': origin,
        'parent_code': parent,
        'delta': detail,
        'baseline': baseline,
        'score': score,
        'active_key': _pair_key(flag, left['code'], right['code']),
        'created_at': stamp,
        'updated_at': stamp,
    }
    insert(conn, review_tickets, **row)
    return row, True


# --------------------------------------------------------------------------- 更正

def _correct(conn, ticket, inserted, segments):
    """给原保管员发更正单：逐段说明要不要查。"""
    code = _code('CORR-', ticket['code'])
    existing = conn.execute(select(correction_slips).where(
        correction_slips.c.code == code)).mappings().first()
    if existing:
        return dict(existing)
    lines = []
    for segment in segments:
        verdict = (f"需要复查，已派 {segment['ticket_code']}" if segment['required']
                   else '无需复查')
        lines.append(f"{segment['left_sample']} → {segment['right_sample']}：{verdict}")
    note = (f"原复查单 {ticket['code']}（{ticket['left_sample']} → {ticket['right_sample']}）"
            f"因晚到记录 {', '.join(inserted)} 插入而停领，原单留档。"
            f"拆出的 {len(segments)} 段沿用原判据复算：" + '；'.join(lines) + '。')
    row = {
        'code': code,
        'ticket_code': ticket['code'],
        'holder': ticket['claimed_by'],
        'flag': ticket['flag'],
        'inserted_sample': inserted[0],
        'left_sample': ticket['left_sample'],
        'right_sample': ticket['right_sample'],
        'left_required': segments[0]['required'],
        'right_required': segments[-1]['required'],
        'left_ticket_code': segments[0]['ticket_code'],
        'right_ticket_code': segments[-1]['ticket_code'],
        'segments': segments,
        'note': note,
        'created_at': now(),
    }
    insert(conn, correction_slips, **row)
    return row


# --------------------------------------------------------------------------- 复算

def _split(conn, ticket, series, index):
    """原单停领，按最新相邻巡查拆段并沿用原判据复算。

    每一小段先落到 ``patrol_checks``（同一对巡查只判定一次）；判定为超界的段
    再派新单。若该对巡查已经被另一张单覆盖，``_dispatch`` 直接复用，不重复派单。
    """
    left_index = index[ticket['left_sample']]
    right_index = index[ticket['right_sample']]
    if left_index > right_index:
        left_index, right_index = right_index, left_index
    baseline = ticket['baseline']
    claimed = ticket['status'] == 'claimed'
    terminal = 'archived' if claimed else 'cancelled'
    update(conn, review_tickets, ticket['code'], status=terminal,
           active_key=None, updated_at=now())
    segments = []
    for position in range(left_index, right_index):
        left, right = series[position], series[position + 1]
        absolute, delta = pair_change(left, right)
        required, _, exceeded = screen(absolute, baseline)
        check = _record_check(conn, ticket['flag'], baseline['material'], left, right,
                              baseline, absolute, delta, required, ticket['code'])
        child = None
        if check['required']:
            child, _ = _dispatch(conn, ticket['flag'], left, right, check['baseline'],
                                 check['score'], check['detail'], ticket['code'], 'split')
        segments.append({
            'left_sample': left['code'],
            'right_sample': right['code'],
            'absolute': absolute,
            'delta': delta,
            'exceeded': exceeded,
            'required': check['required'],
            'ticket_code': child['code'] if child else None,
            'check_code': check['code'],
        })
    inserted = [row['code'] for row in series[left_index + 1:right_index]]
    correction = _correct(conn, ticket, inserted, segments) if claimed else None
    return {
        'ticket': ticket['code'],
        'previous_status': ticket['status'],
        'status': terminal,
        'segments': segments,
        'correction': correction['code'] if correction else None,
    }


def recompute_flag(conn, flag_code):
    """把一面旗的复查单与最新相邻巡查对齐；可重复调用，不新增待办。"""
    flag = get(conn, flag_archive, flag_code, lock=True)
    series = ordered_signed(conn, flag_code)
    index = {row['code']: position for position, row in enumerate(series)}
    summary = {
        'flag': flag_code,
        'material': flag['material'],
        'samples': len(series),
        'dispatched': [],
        'split': [],
        'insufficient_reference': False,
    }

    # 1) 已派出的活跃单：端点不再相邻就停领，按最新序列拆段复算。
    #    按创建时间从早到晚处理，保证外层层层拆分时判据的归属稳定。
    tickets = conn.execute(select(review_tickets).where(and_(
        review_tickets.c.flag == flag_code,
        review_tickets.c.status.in_(ACTIVE),
    )).order_by(review_tickets.c.created_at, review_tickets.c.code)
        .with_for_update()).mappings().all()
    for raw in tickets:
        ticket = dict(raw)
        left_index = index.get(ticket['left_sample'])
        right_index = index.get(ticket['right_sample'])
        if left_index is None or right_index is None:
            # 端点样条被撤签等极端情况：同样停领，避免悬挂待办。
            terminal = 'archived' if ticket['status'] == 'claimed' else 'cancelled'
            update(conn, review_tickets, ticket['code'], status=terminal,
                   active_key=None, updated_at=now())
            summary['split'].append({'ticket': ticket['code'],
                                     'previous_status': ticket['status'],
                                     'status': terminal,
                                     'segments': [], 'correction': None})
            continue
        if abs(right_index - left_index) == 1:
            continue
        result = _split(conn, ticket, series, index)
        summary['split'].append(result)
        summary['dispatched'].extend(segment['ticket_code']
                                      for segment in result['segments']
                                      if segment['ticket_code'])

    # 2) 再按当前最新序列逐对判定尚未判定过的相邻巡查（含补录产生的新邻接）。
    #    已被拆分判定的分段视为已定案，不再用重新学习的判据覆盖。
    baseline = None
    for position in range(len(series) - 1):
        left, right = series[position], series[position + 1]
        if _active_ticket(conn, flag_code, left['code'], right['code']):
            continue
        check = _settled_check(conn, flag_code, left['code'], right['code'])
        if check is None:
            if baseline is None:
                baseline = learn_baseline(conn, flag)
            if baseline is None:
                summary['insufficient_reference'] = True
                continue
            absolute, delta = pair_change(left, right)
            required, _, _ = screen(absolute, baseline)
            check = _record_check(conn, flag_code, flag['material'], left, right,
                                  baseline, absolute, delta, required, None)
        if check['required']:
            ticket, created = _dispatch(conn, flag_code, left, right,
                                        check['baseline'], check['score'],
                                        check['detail'], None, 'patrol')
            if created:
                summary['dispatched'].append(ticket['code'])
    return summary


# --------------------------------------------------------------------------- 作业

def get_job(conn, token, lock=False):
    query = select(review_recomputes).where(review_recomputes.c.code == token)
    if lock:
        query = query.with_for_update()
    row = conn.execute(query).mappings().first()
    if row is None:
        raise HTTPException(404, detail='复算作业不存在')
    return dict(row)


def job_view(job):
    return {
        'token': job['code'],
        'status': job['status'],
        'flag': job['flag'],
        'flags': job['flags'],
        'cursor': job['cursor'],
        'total': len(job['flags']),
        'results': job['results'],
        'last_error': job['last_error'],
        'finished_at': job['finished_at'],
    }


def view_job(conn, user, token):
    job = get_job(conn, token)
    if job['owner'] != user['sub'] and user['role'] != 'reviewer':
        raise HTTPException(403, detail='仅提交人和复核员可查看该作业')
    return job_view(job)


def _finish(conn, job, user):
    finished = now()
    update(conn, review_recomputes, job['code'], status='completed',
           cursor=len(job['flags']), updated_at=finished, finished_at=finished,
           last_error=None)
    from core.audit import record
    record(conn, user, 'patrol_reviews.recompute_completed')
    return get_job(conn, job['code'])


def recompute_job(conn_factory, user, data):
    """启动或续跑一次复算作业。

    ``conn_factory`` 是每次开新事务的回调（生产上就是 ``core.db.transaction``）。
    每个旗面单独提交，进程在任意位置中断都只会回滚当前旗面；重试同一作业号时
    按数据库里的最新序列整轮复算，判定记录和活跃唯一键保证不会重复派单。
    """
    with conn_factory() as conn:
        if data.token:
            job = get_job(conn, data.token, lock=True)
            if job['owner'] != user['sub'] and user['role'] != 'reviewer':
                raise HTTPException(403, detail='仅提交人和复核员可续跑该作业')
            if job['status'] == 'completed':
                return job_view(job)
            if data.flag and data.flag != job['flag']:
                raise HTTPException(409, detail='该作业号属于另一次复算')
            token = job['code']
            update(conn, review_recomputes, token, status='running', cursor=0,
                   last_error=None, updated_at=now())
        else:
            if data.flag:
                get(conn, flag_archive, data.flag)
                flags = [data.flag]
            else:
                flags = conn.execute(select(flag_archive.c.code).order_by(
                    flag_archive.c.code)).scalars().all()
            token = 'RC' + uuid4().hex[:12].upper()
            insert(conn, review_recomputes, code=token, owner=user['sub'],
                   flag=data.flag, status='running', cursor=0, flags=list(flags),
                   results=[], last_error=None, created_at=now(), updated_at=now(),
                   finished_at=None)
            from core.audit import record
            record(conn, user, 'patrol_reviews.recompute_started')

    while True:
        try:
            with conn_factory() as conn:
                job = get_job(conn, token, lock=True)
                if job['status'] == 'completed':
                    return job_view(job)
                flags = job['flags']
                results = {item['flag']: item for item in job['results']}
                position = job['cursor']
                if position >= len(flags):
                    return job_view(_finish(conn, job, user))
                flag_code = flags[position]
                summary = recompute_flag(conn, flag_code)
                results[flag_code] = summary
                update(conn, review_recomputes, token, cursor=position + 1,
                       results=[results[key] for key in flags if key in results],
                       updated_at=now())
                from core.audit import record
                record(conn, user, 'patrol_reviews.recompute_flag')
        except Exception as exc:
            # 上面的 with 已回滚当前旗面；另开事务记录失败，作业保持可续跑。
            with conn_factory() as mark:
                update(mark, review_recomputes, token, status='failed',
                       last_error=str(exc), updated_at=now())
            raise


# --------------------------------------------------------------------------- 查询

def claim_ticket(conn, user, data):
    ticket = get(conn, review_tickets, data.ticket, lock=True)
    need(ticket['status'] == 'pending',
         '该复查单已停领，请按最新的相邻巡查或更正单处理')
    return update(conn, review_tickets, data.ticket, status='claimed',
                  claimed_by=user['sub'], claimed_at=now(), updated_at=now())


def list_tickets(conn):
    return [dict(row) for row in conn.execute(select(review_tickets).order_by(
        review_tickets.c.flag, review_tickets.c.left_at,
        review_tickets.c.code)).mappings()]


def list_corrections(conn):
    return [dict(row) for row in conn.execute(select(correction_slips).order_by(
        correction_slips.c.created_at, correction_slips.c.code)).mappings()]


def list_checks(conn):
    return [dict(row) for row in conn.execute(select(patrol_checks).order_by(
        patrol_checks.c.flag, patrol_checks.c.left_at,
        patrol_checks.c.code)).mappings()]


def list_series(conn, flag=None):
    query = select(flag_archive)
    if flag:
        query = query.where(flag_archive.c.code == flag)
    output = []
    for raw in conn.execute(query.order_by(flag_archive.c.code)).mappings():
        row = dict(raw)
        samples = ordered_signed(conn, row['code'])
        baseline = learn_baseline(conn, row)
        adjacent = []
        for left, right in zip(samples, samples[1:]):
            absolute, delta = pair_change(left, right)
            # 展示已定案的判定（可能是拆分沿用的原判据）；未判定过才用当前学习范围。
            settled = _settled_check(conn, row['code'], left['code'], right['code'])
            if settled:
                exceeded, source = settled['required'], 'settled'
            else:
                exceeded, source = bool(baseline and screen(absolute, baseline)[0]), 'current'
            adjacent.append({
                'left_sample': left['code'],
                'right_sample': right['code'],
                'left_at': left['measured_at'],
                'right_at': right['measured_at'],
                'absolute': absolute,
                'delta': delta,
                'exceeds': exceeded,
                'source': source,
            })
        output.append({
            'flag': row['code'],
            'material': row['material'],
            'samples': samples,
            'adjacent': adjacent,
            'baseline': baseline,
        })
    return output
