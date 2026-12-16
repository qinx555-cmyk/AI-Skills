"""项目共用的返修台账。只写制作侧，历史冻结回放不产生新一轮。"""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import unicodedata
from zipfile import BadZipFile

STAGES = ('question', 'answer', 'rubric')
PROJECT = Path(__file__).resolve().parent
TESTS = ('original', 'neighbor', 'unseen')


class Blocked(ValueError):
    """流程尚未核结。重复调用验收不能把缺少复验单本身登记成新缺陷。"""


def need(condition, message):
    if not condition:
        raise Blocked(message)


def norm(text):
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())


def valid(value):
    return isinstance(value, str) and norm(value).strip('。.!！') not in {
        '', '无', '略', '待核', '同上', '通过', '不适用', '已核', '已修复', 'ok',
        'true', 'false', 'n/a', 'todo', 'tbd', '-', '?', 'pass', 'fail'}


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else encode(value).encode()).hexdigest()


def unique(pairs):
    obj = {}
    for key, value in pairs:
        need(key not in obj, '复验记录有重复键 ' + key)
        obj[key] = value
    return obj


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique)


def location(root):
    # 本项目不同轮次、不同私有子目录共用一个库。独立外部工作区各自保管，
    # 不把其他项目和临时合成测试的缺陷送入本项目。
    root = Path(root).resolve()
    project = PROJECT.resolve()
    home = project if project.parent in (root, *root.parents) else root
    return home / '.bench-local' / 'regression.sqlite3'


@contextmanager
def transaction(root):
    path = location(root)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        need(not path.parent.is_symlink() and not path.is_symlink(), '复验库不能使用符号链接')
        marker = path.with_suffix('.initialized')
        existing = marker.exists()
        need(not existing or (path.is_file() and path.stat().st_size > 0), '复验库缺失，请从原件恢复')
        if not path.exists():
            path.touch(mode=0o600)
        # 不用脚本入参指定另一份历史。所有写入者在同一事务中读取最新代次。
        with closing(sqlite3.connect(path, timeout=15)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if existing:
                need(db.execute('PRAGMA user_version').fetchone()[0] == 1, '复验库版本异常，请核实原件')
                need(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone(),
                     '复验历史表缺失')
            db.execute('''CREATE TABLE IF NOT EXISTS events (
                n INTEGER PRIMARY KEY, task TEXT, stage TEXT, kind TEXT, payload TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP)''')
            db.execute('CREATE INDEX IF NOT EXISTS by_task ON events(task,stage,n)')
            if not existing:
                db.execute('PRAGMA user_version=1')
                db.commit()
                marker.touch(mode=0o600)
                db.execute('BEGIN IMMEDIATE')
            yield db
    except (sqlite3.Error, OSError) as exc:
        raise Blocked(f'复验台账或凭据不可用，禁止放行。{exc}') from exc


def log(db, task, stage, kind, data):
    db.execute('INSERT INTO events(task,stage,kind,payload) VALUES(?,?,?,?)',
               (task, stage, kind, encode(data)))


def history(db, task, stage):
    cases, passed, used, epoch, targets = {}, None, set(), 0, {}
    for n, kind, raw in db.execute(
            'SELECT n,kind,payload FROM events WHERE stage=? AND task IN (?,?) ORDER BY n',
            (stage, task, '*')):
        data = json.loads(raw, object_pairs_hook=unique)
        if kind in ('failure', 'common'):
            cases[data['id']] = data
            epoch, passed = n, None
        elif kind == 'reopen':
            epoch, passed = n, None
        elif kind == 'pass':
            passed = data
            used.update(data['inputs'])
            targets.update(data.get('targets', {}))
        else:
            raise Blocked('未知复验事件，须核实台账')
    return cases, epoch, passed, used, targets


def add(db, task, stage, revision, findings, binding):
    cases, _, passed, _, _ = history(db, task, stage)
    for label, reason in findings:
        detail = reason if isinstance(reason, dict) else {}
        if isinstance(reason, dict) and 'stage' in reason:
            owner = reason['stage']
            need(owner in STAGES, '缺陷责任环节无效')
            if owner != stage:
                add(db, task, owner, revision, [(stage + '.' + label, reason)], binding)
        reason = reason if isinstance(reason, str) else encode(reason)
        need(valid(reason), label + ' 缺陷内容空白或占位')
        key = stage[0].upper() + '-' + sha([task, stage, label, reason])[:20]
        item = dict(id=key, origin=label, failure=reason, revision=revision, candidate=binding)
        if valid(detail.get('input')) and valid(detail.get('expected')):
            item.update(input=detail['input'], expected=detail['expected'])
        # 重复读取同一失败版本幂等。重新出现、版本变化或已通过后再退回均撤销旧结论。
        if not passed and cases.get(key) == item:
            continue
        log(db, task, stage, 'failure', item)
        cases[key] = item


def findings(record, prefix='record'):
    """收集明确的问题，不能用试答低分或尚未裁决的分歧替代已发现的制作缺陷。"""
    if not isinstance(record, dict):
        return
    for key, value in record.items():
        where = prefix + '.' + key
        if key == 'issues' and isinstance(value, list):
            for item in value:
                yield where, item
        elif key == 'status' and value in ('退回', '待核') and '.checks.' in prefix:
            yield prefix, record.get('reason') or ('检查项' + value)
        elif key == 'approved' and value is False and not record.get('issues'):
            yield prefix, '独立审核未批准，须补充原退回原因和复核依据'
        elif key == 'cause' and value in ('C', 'D', 'E', 'F', 'H'):
            yield prefix, dict(stage={'E': 'answer', 'F': 'question'}.get(value, 'rubric'),
                               reason=record.get('reason') or ('未核结归因 ' + value))
        elif isinstance(value, dict):
            yield from findings(value, where)
        elif isinstance(value, list):
            for i, child in enumerate(value):
                yield from findings(child, f'{where}[{i}]')


def task_key(task):
    need(valid(task) and norm(task) != '*', '缺少有效的固定题号')
    return norm(task)


def require_prior(db, task, stage, question=None, upstream=None):
    chain = {}
    for earlier in STAGES[:STAGES.index(stage)]:
        cases, _, passed, _, _ = history(db, task, earlier)
        if not cases:
            continue
        need(passed, f'{earlier} 有未复验缺陷，先退回上游')
        need(passed['context']['prior'] == chain, f'{earlier} 的上游复验已换版，须重新检查')
        if question is not None and earlier == 'question':
            need(passed['question'] == sha(question.strip()), '题面变动，原审题复验不能沿用')
        if upstream is not None and earlier == 'answer':
            need(passed['record'] == sha(upstream), '上游记录变动，须先按新定稿复验')
        path = Path(passed['path'])
        need(path.is_file() and not path.is_symlink(), f'{earlier} 缺逐项复验原件')
        result = verify_rechecks(path, passed['context'], cases, set(passed['reviewers']), set())
        need(result['form'] == passed['form'], f'{earlier} 原复验材料已变更')
        chain[earlier] = sha(passed)
    return chain


def check_upstream(root, upstream):
    """新试答发题前及评分放行前，核对有退回历史的上游。"""
    with transaction(root) as db:
        require_prior(db, task_key(upstream['task_id']), 'rubric', upstream['question'], upstream)


def skeleton(context, cases):
    return dict(context=context, defects=cases, rechecks={
        key: dict(cause='', fix='', reviewer='', evidence={'path': '', 'sha256': ''})
        for key in cases})


def verify_rechecks(path, context, cases, reviewers, used, failures=None, targets=None):
    try:
        form = read(path)
        need(form['context'] == context and form['defects'] == cases, '复验单任务、轮次、版本或缺陷原文已变动')
        checks = form['rechecks']
        need(isinstance(checks, dict) and checks.keys() == cases.keys(), '必须按继承编号逐项复验，不得增删')
        fresh, known, reviewers_used = set(), set(), set()
        originals, errors = {}, []

        def verify_one(key, row):
            need(all(valid(row.get(k)) for k in ('cause', 'fix', 'reviewer')),
                 key + ' 缺原因、修订或独立复验人')
            need(norm(row['reviewer']) in reviewers, key + ' 复验人须是本轮独立审核者')
            reviewers_used.add(norm(row['reviewer']))
            proof = row['evidence']
            rel = Path(proof['path'])
            file = (path.parent / rel).resolve()
            need(not rel.is_absolute() and path.parent in file.parents and file.is_file()
                 and file != path and sha(file.read_bytes()) == proof['sha256'],
                 key + ' 复验凭据缺失、越界或摘要不符')
            result = read(file)
            need(result['context'] == context and result['id'] == key and
                 result['reviewer'] == row['reviewer'], key + ' 复验凭据与本轮或审核人不符')
            tests = result['tests']
            need(isinstance(tests, dict) and set(tests) == set(TESTS), key + ' 须复验原失败、相邻正确及未见变体')
            defect = cases[key]
            need(tests['original']['input'] == defect.get('input', defect['failure']),
                 key + ' 原失败情形被替换')
            target = defect.get('expected', (targets or {}).get(key))
            originals[key] = tests['original']['expected']
            if target is not None:
                need(originals[key] == target, key + ' 原预期被替换')
            inputs = set()
            for name in TESTS:
                test = tests[name]
                need(all(valid(test.get(k)) for k in ('input', 'expected', 'actual', 'basis')),
                     f'{key}/{name} 缺实测依据')
                if test['expected'] != test['actual'] or test['passed'] is not True:
                    need(failures is not None and type(test['passed']) is bool,
                         f'{key}/{name} 预期不符或未通过')
                    failures.append(('recheck.' + name, dict(input=test['input'], expected=test['expected'],
                                    actual=test['actual'], basis=test['basis'])))
                inputs.add(sha(norm(test['input'])))
            need(result['approved'] is True or failures, key + ' 复验未批准')
            need(len(inputs) == 3, key + ' 三项实测输入重复')
            new = sha(norm(tests['unseen']['input']))
            need(new not in used and new not in known and not fresh.intersection(inputs),
                 key + ' 未见变体已用过')
            fresh.add(new)
            known.update(inputs)
        # 某项材料不全时，后续各项已实测的失败仍应进入下一轮。
        for key, row in checks.items():
            try:
                verify_one(key, row)
            except (KeyError, OSError, TypeError, AttributeError, ValueError) as exc:
                errors.append(str(exc))
        if errors:
            raise Blocked('、'.join(errors))
        return dict(form=sha(form), unseen=sorted(fresh), inputs=sorted(known),
                    reviewers=sorted(reviewers_used), targets=originals)
    except (KeyError, OSError, TypeError, AttributeError, ValueError) as exc:
        raise Blocked(f'逐项复验未通过 {path}。{exc}') from exc


class Gate:
    """整题校验成功后再核对全部既往失败。记录与凭据只留在制作侧。"""

    def __init__(self, root, stage, task, revision, files, record, reviewers, question):
        self.root, self.stage = Path(root).resolve(), stage
        self.task, self.revision = task_key(task), revision
        self.reviewers = {norm(x) for x in reviewers if valid(x)}
        self.question = question.strip()
        self.record = record
        self.reports = list(findings(record))
        self.files = [Path(x) for x in files]
        self.binding = self.fingerprint()

    def include(self, record, label):
        self.reports.extend(findings(record, label))

    def fingerprint(self):
        return sha([self.record, [sha(x.read_bytes()) if x.is_file() else None for x in self.files]])

    @contextmanager
    def capture(self):
        try:
            yield self
        except Blocked:
            raise
        except (ValueError, LookupError, TypeError, AttributeError, OSError, BadZipFile, SyntaxError,
                StopIteration, OverflowError) as exc:
            if not isinstance(exc, FileExistsError):
                details = self.reports or [('validator', str(exc) or type(exc).__name__)]
                with transaction(self.root) as db:
                    add(db, self.task, self.stage, self.revision, details, self.binding)
            raise

    def approve(self, upstream=None):
        need(self.fingerprint() == self.binding, '复验时文件变动，须重新验收')
        if self.reports:
            with transaction(self.root) as db:
                add(db, self.task, self.stage, self.revision, self.reports, self.binding)
            raise Blocked('仍有退回、待核或未决缺陷，已登记，须修订后逐项复验')
        with transaction(self.root) as db:
            prior = require_prior(db, self.task, self.stage, self.question, upstream)
            cases, epoch, passed, used, targets = history(db, self.task, self.stage)
            if not cases:
                return sha(prior) if prior else None
            if passed and (passed['context']['candidate'] != self.binding or
                           passed['context']['prior'] != prior or passed['context']['revision'] != self.revision):
                log(db, self.task, self.stage, 'reopen', dict(revision=self.revision, candidate=self.binding))
                db.commit()
                db.execute('BEGIN IMMEDIATE')
                cases, epoch, passed, used, targets = history(db, self.task, self.stage)
            context = dict(task=self.task, stage=self.stage, revision=self.revision,
                           epoch=epoch, candidate=self.binding, defects_sha256=sha(cases), prior=prior)
            path = self.root / f'regression-{self.stage}-{sha(context)[:20]}.json'
            need(not path.is_symlink(), '复验单不能是符号链接')
            if not path.exists():
                make_form(path, context, cases, targets)
                raise Blocked(f'已自动继承 {len(cases)} 项，逐项复验前禁止放行。请填写 {path}')
            same = passed and passed['context'] == context
            failures = []
            try:
                result = verify_rechecks(path, context, cases, self.reviewers,
                                         used - set(passed['unseen']) if same else used, failures, targets)
            finally:
                if failures:
                    add(db, self.task, self.stage, self.revision, failures, self.binding)
                    db.commit()
            need(not failures, '复验预期不符或未通过，已将失败实测带入下一轮')
            proof = dict(context=context, question=sha(self.question), record=sha(self.record),
                         path=str(path), **result)
            if same:
                need(proof == passed, '同一已核版本的复验凭据变动，请登记新一轮')
            else:
                log(db, self.task, self.stage, 'pass', proof)
            return sha(proof)


def make_form(path, context, cases, targets):
    form = skeleton(context, cases)
    directory = path.with_suffix('')
    directory.mkdir(mode=0o700, exist_ok=True)
    need(not directory.is_symlink(), '复验附件目录不能是符号链接')
    for key, row in form['rechecks'].items():
        proof = directory / (key + '.json')
        row['evidence']['path'] = str(proof.relative_to(path.parent))
        if proof.exists():
            continue
        tests = {k: dict(input='', expected='', actual='', basis='', passed=False) for k in TESTS}
        tests['original'].update(input=cases[key].get('input', cases[key]['failure']),
                                 expected=cases[key].get('expected', targets.get(key, '')))
        with proof.open('x', encoding='utf-8') as f:
            json.dump(dict(context=context, id=key, reviewer='', approved=False, tests=tests),
                      f, ensure_ascii=False, indent=2)
    with path.open('x', encoding='utf-8') as f:
        json.dump(form, f, ensure_ascii=False, indent=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('list', 'report', 'promote'))
    parser.add_argument('root', type=Path, help='本题核验记录所在目录')
    parser.add_argument('stage', choices=STAGES)
    parser.add_argument('task', help='固定题号，不含版本')
    parser.add_argument('--revision')
    parser.add_argument('--reason')
    parser.add_argument('--input', help='原失败输入，须与 --expected 一起提供')
    parser.add_argument('--expected', help='修订前固定的原预期')
    parser.add_argument('--id', help='本题已复验的缺陷编号')
    parser.add_argument('--rule', help='经独立核实、已脱敏的通用检查要求')
    parser.add_argument('--reviewer')
    args = parser.parse_args()
    task = task_key(args.task)
    need(args.root.is_dir(), '核验目录不存在')
    with transaction(args.root) as db:
        if args.command == 'report':
            need(valid(args.revision) and valid(args.reason), '请填写 --revision 和 --reason')
            detail = args.reason
            if args.input is not None or args.expected is not None:
                need(valid(args.input) and valid(args.expected), '原失败输入和预期须成对提供')
                detail = dict(reason=args.reason, input=args.input, expected=args.expected)
            add(db, task, args.stage, args.revision, [('review', detail)], None)
        cases, epoch, passed, _, _ = history(db, task, args.stage)
        if args.command == 'promote':
            need(passed and args.id in cases and cases[args.id]['origin'] != 'general',
                 '只能提炼本题已复验的具体缺陷')
            need(valid(args.rule) and valid(args.reviewer) and norm(args.reviewer) in passed['reviewers'] and
                 norm(args.rule) != norm(cases[args.id]['failure']), '缺脱敏后的新规则或审核人')
            key = 'G-' + sha([args.stage, norm(args.rule)])[:20]
            need(key not in cases, '通用规则已存在')
            log(db, '*', args.stage, 'common',
                dict(id=key, origin='general', failure=args.rule, reviewer=args.reviewer))
            print('已登记通用检查', key)
        else:
            print(json.dumps(dict(task=task, stage=args.stage, epoch=epoch, defects=cases,
                                  last_approval=passed), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
