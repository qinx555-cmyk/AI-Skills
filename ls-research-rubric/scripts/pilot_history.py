"""人工试答沿用项目私有台账。原卷按题面和条件锁定，判票按评分版分别封存。"""
import json
import os
from pathlib import Path
import tempfile

from blind_review import substantive
from evidence_trace import identity, read
from loop_guard import encode, log, sha, task_key, transaction, unique
from review_checks import attachment, require
import pilot_compare
import pilot_delta

INTAKE = 'manual-intake-v1'
ROUND = 'manual-pilot-v2'
LEGACY = 'manual-pilot-v1'
SCOPE = ('task_id', 'question_sha256', 'conditions_sha256')
MAX_PILOT_ROUNDS = 3


def pilot_round(batch):
    """按同一批三卷实际评分次数计，不使用制表版本号。"""
    n = batch.get('pilot_round', 2 if batch.get('previous') else 1)
    require(type(n) is int and 1 <= n <= MAX_PILOT_ROUNDS
            and (n > 1) == bool(batch.get('previous')), '真实试答轮次或前版凭据错误，最多三轮')
    return n


def active(db, task):
    row = db.execute("SELECT payload FROM events WHERE stage='pilot' AND task=? ORDER BY n DESC LIMIT 1",
                     (task_key(task),)).fetchone()
    return json.loads(row[0], object_pairs_hook=unique) if row else None


def update(db, state):
    if state != active(db, state['task_id']):
        log(db, task_key(state['task_id']), 'pilot', 'manual', state)


def seal(root, label, obj, *, read_only=False):
    """不可变文件与数据库指针分开。失败重试不会覆盖前次已收材料。"""
    data = (encode(obj) + '\n').encode()
    digest = sha(data)
    path = root / (label + '-' + digest[:20] + '.json')
    require(not path.is_symlink(), '试答凭据不得使用符号链接')
    if read_only:
        require(path.is_file(), '请先用 inspect_pilot.py --lock 封存本版九票，再做跨卷核查')
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=root) as tmp:
            tmp.write(data)
            tmp.flush()
            os.link(tmp.name, path)
    require(path.read_bytes() == data, label + ' 已被修改，须恢复原件')
    return dict(path=path.name, sha256=digest)


def same_scope(a, b):
    return all(a[k] == b[k] for k in SCOPE)


def check_origin(batch, file_for):
    origin = read(file_for(batch['origin'], '原始人工收卷'))
    require(origin['schema'] in (INTAKE, LEGACY) and same_scope(origin, batch)
            and batch['entries'] == origin['entries'], '判卷批次与原题、条件或最初三卷不符')


def bind(root, state, binding, entries):
    """须在收卷事务内运行。不得通过删前版引用、另存目录或复用版号跳过复判。"""
    previous = None
    original_revision = binding['revision']
    revisions = state.setdefault('revisions', [])
    if 'batch' in state:
        old = read(attachment(root, state['batch'], '上一判卷批次'))
        if identity(old['revision']) == identity(binding['revision']):
            skip = {'schema'}
            if 'rules' not in old:
                skip.add('rules')
            require(old.get('repair') == binding.get('repair'), '本版复验范围已锁定')
            if old['schema'] == LEGACY:
                skip.update(('scale_sha256', 'upstream_digest'))
            require(all(old.get(k) == v for k, v in binding.items() if k not in skip),
                    '本版原件变动，返修须用新评分版本重判原三卷')
            return state['batch']
        require('locked' in state and state.get('compared'),
                '请先用 inspect_pilot.py --lock 锁定前版九票并完成该版逐项对照')
        original_revision = old.get('original_revision', old['revision'])
        previous = state['locked']
        checked_snapshot(root, previous)
        if old.get('previous'):
            attachment(root, state['compared'], '前版逐项对照')
        require(identity(binding['revision']) not in revisions, '评分版本已用过，须另立版本')
    if 'repair' in binding:
        require(previous and 'rules' in binding, '首轮试答必须三卷九票，不能申请小改')
        pilot_delta.validate(root, binding, checked_snapshot(root, previous))
    n = max(len(revisions), pilot_round(old) if previous else 0) + 1
    require(n <= MAX_PILOT_ROUNDS, '同题同条件真实试答最多三轮，禁止开第四轮。保留已锁结果，未决项待核')
    batch = dict(binding, schema=ROUND, entries=entries, origin=state['origin'], previous=previous,
                 original_revision=original_revision, pilot_round=n)
    state['batch'] = seal(root, '判卷批次', batch)
    revisions.append(identity(binding['revision']))
    state.pop('locked', None)
    state.pop('compared', None)
    return state['batch']


def checked_snapshot(root, ref):
    snap = read(attachment(root, ref, '前版锁票记录'))
    for paper in snap['papers'].values():
        attachment(root, paper['grade'], '前版汇总判卷')
        for vote in paper['ballots'].values():
            attachment(root, vote, '前版匿名原票')
    return snap


def contexts(root, snap, required):
    """会话标识只在制作侧核对。不能只给旧票换一个批次字段。"""
    result = set()
    for paper in snap['papers'].values():
        for ref in paper['ballots'].values():
            vote = read(attachment(root, ref, '匿名原票'))
            key = vote.get('context_id')
            if key is None and not required:
                continue
            require(substantive(key) and identity(key) not in result, '复判九张票须有独立的本机上下文 context_id')
            result.add(identity(key))
    return result


def record_round(record, root, weights, caps, *, preview=False, replay=False, read_only=False):
    """锁定九票后的结果。跨版本比较使用已封存的直接前版，冻结回放不读写活动台账。"""
    pilot, task = record['pilot'], record['task_id']
    if pilot.get('source') != 'manual':
        if not replay:
            with transaction(root) as db:
                require(not active(db, task), '本题已启动人工收卷，不能换来源跳过原卷复判')
        return
    batch = read(attachment(root, pilot['batch'], '判卷批次'))
    if replay and batch['schema'] == LEGACY:
        return
    require(batch['task_id'] == task and batch['revision'] == record['revision']
            and all(batch[k] == record['review'][k] for k in ('answer_sha256', 'rubric_sha256')),
            '锁票记录与题号、评分版本或原件不符')
    snap = pilot_compare.snapshot(record, root, weights, caps)
    previous = batch.get('previous')
    if 'rules' in batch:
        pilot_delta.annotate(snap, record, batch)
    if 'repair' in batch:
        require(previous and 'rules' in batch, '缺锁定的前版和表格指纹')
        pilot_delta.validate(root, batch, checked_snapshot(root, previous), record)
    current_contexts = contexts(root, snap, batch['schema'] == ROUND)
    snap['traces'] = {t['run_id']: t['trace']['sha256'] for t in pilot['trials'] if 'trace' in t}
    comparison = pilot.get('revision_check')
    template = None
    if previous:
        prior = checked_snapshot(root, previous)
        for run, digest in prior.get('traces', {}).items():
            require(snap['traces'].get(run, digest) == digest, '不得替换原卷的真实 K 轨迹')
            snap['traces'][run] = digest
        require(current_contexts.isdisjoint(contexts(root, prior, False)), '返修不得复用前版盲判上下文')
        if comparison is None and preview:
            template = pilot_compare.draft(prior, snap)
        else:
            pilot_compare.verify(prior, snap, comparison)
    else:
        require('revision_check' not in pilot, '首轮不得混入其他批次的对照')
    if read_only:
        seal(Path(root), '三卷锁票', snap, read_only=True)
        return
    if replay:
        return
    with transaction(root) as db:
        state = active(db, task)
        require(state and state['root'] == str(Path(root).resolve()) and state.get('batch') == pilot['batch'],
                '不是本题当前判卷批次，请恢复原收卷目录及本轮记录')
        if 'pilot_round' in batch:
            require(pilot_round(batch) == len(state['revisions']), '试答轮次与同题收卷台账不符')
        used = state.setdefault('context_rounds', {})
        require(all(used.get(k, snap['batch_sha256']) == snap['batch_sha256'] for k in current_contexts),
                '返修不得复用历史盲判上下文')
        used.update(dict.fromkeys(current_contexts, snap['batch_sha256']))
        ref = seal(Path(root), '三卷锁票', snap)
        require(state.get('locked', ref) == ref, '已锁判定或原票变化，保留原件并另开评分版本复判')
        state['locked'] = ref
        if template is None:
            state['compared'] = seal(Path(root), '逐项对照', comparison) if previous else True
        update(db, state)
    return template
