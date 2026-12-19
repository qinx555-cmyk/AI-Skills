"""两参数在题面确定后收卷，四参数在内部质检后为原三卷建立本版判卷批次。"""
import argparse
import json
from pathlib import Path
import secrets
import sys

from evidence_trace import canonical, read
from loop_guard import transaction
from model_pilot import (SLOTS, file_hash, manual_binding, manual_trials, text_hash,
                         unique_files, verified_inputs)
from pilot_history import INTAKE, LEGACY, active, bind, same_scope, seal, update
from review_checks import attachment, require
from task_identity import parse_task_id


def prompt(status, task, question, conditions):
    if status['complete']:
        return (f"{task} 已收齐三份原卷（3/3）。题面与条件未变时沿用原卷，无需重新提交。"
                "前三项质检通过后先检查本版断点。仅补缺票，已有九票直接续作复核。")
    heading = ('题目或作答条件已修正，请按新版原题重新提交三份试答（0/3）。旧卷已保留。'
               if status['resubmit'] and not status['received'] else '题目已确定，现在可以提交三份试答。')
    missing = [s for s in SLOTS if s not in status['received']]
    template = '\n'.join(f'【模型 {s}】\n粘贴完整原始答案' for s in missing)
    return (f"{heading}\n题号 {task}　题面版本 {status['question_version']}　{status['status']}\n"
            f"请选三个不同模型，分别在独立新对话中只发送下方原题。统一作答条件为 {conditions.strip()}\n"
            f"\n可直接复制的原题\n\n{question.strip()}\n\n"
            "可在这里一次或分次粘贴、上传原始答案，模型名选填。尚缺的答卷如下。\n" + template)


def legacy_state(root, task):
    """在原目录续接旧版批次。先连同旧题面登记，变更时统一走重新收卷流程。"""
    old = root / '人工收卷.json'
    if not old.is_file():
        return None
    batch = read(old)
    require(batch['schema'] == LEGACY and batch['task_id'] == task, '旧收卷目录与题号不符')
    manual_trials(batch, complete=False)
    origin = dict(path=old.name, sha256=file_hash(old))
    state = dict(task_id=task, question_sha256=batch['question_sha256'],
                 conditions_sha256=batch['conditions_sha256'], root=str(root),
                 origin=origin, resubmit=False, retired=[])
    if len(batch['entries']) == 3:
        state.update(batch=origin, revisions=[batch['revision'].strip().casefold()])
    return state


def start(root, scope, state):
    retired = []
    if state:
        prior_root = Path(state['root'])
        prior = read(attachment(prior_root, state['origin'], '旧收卷记录'))
        retired = [*state['retired'], *(str(prior_root / row['submission']['path'])
                                        for row in prior['entries'].values())]
    state = dict(scope, root=str(root), retired=retired, resubmit=bool(state))
    return state, dict(scope, schema=INTAKE, intake_id=secrets.token_hex(16), entries={})


def receive(directory, task, question, conditions, responses, *, binding=None, coverage=None, reserved=()):
    parse_task_id(task)
    require(question.strip() and conditions.strip(), '须先确定完整题面和统一作答条件')
    scope = dict(task_id=task, question_sha256=text_hash(question), conditions_sha256=text_hash(conditions))
    root = directory.resolve()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    with transaction(root) as db:
        state = active(db, task) or legacy_state(root, task)
        changed = state and not same_scope(state, scope)
        require(not changed or (binding is None and not responses),
                '题目或作答条件已变，请先单独初始化新版并提醒用户重新提交三份试答（0/3）')
        if not state or changed:
            state, intake = start(root, scope, state)
        else:
            require(state['root'] == str(root), '同题同条件须沿用原收卷目录 ' + state['root'])
            intake = read(attachment(root, state['origin'], '原始人工收卷'))
        require(same_scope(scope, intake), '原始收卷题号、题面或作答条件不符')
        manual_trials(intake, complete=False)
        entries = intake['entries']
        before = len(entries)
        if binding and responses and 'pending' in state:
            require(binding == state['pending'], '收卷中的评分版本或原件已变动，请核实')
        for slot, filename in responses:
            require(slot in SLOTS, '仅接收 A、B、C 三份原卷')
            path = Path(filename).resolve()
            require(root in path.parents and path.is_file(), '请先将匿名原卷保存在本题私有目录')
            ref = dict(path=str(path.relative_to(root)), sha256=file_hash(path))
            if slot in entries:
                require(entries[slot]['submission'] == ref, '该编号已收卷，不得覆盖或替换')
            else:
                require(str(path) not in state['retired'], '题目已修订，请重新提交三份试答，禁止挪用旧卷')
                entries[slot] = dict(run_id=secrets.token_hex(16), submission=ref)
        check = unique_files(root, [*reserved, *(Path(p) for p in state['retired'] if Path(p).is_file())])
        for trial in manual_trials(intake, complete=False):
            path = check(trial['submission'], '人工原卷')
            require(path.read_text(encoding='utf-8-sig').strip(), '空白原卷不能计入进度')
        if 'origin' not in state or before != len(entries):
            if intake['schema'] == LEGACY:
                intake = dict(scope, schema=INTAKE, intake_id=secrets.token_hex(16), entries=entries)
            state['origin'] = seal(root, '人工收卷', intake)
        complete = len(entries) == len(SLOTS)
        ready = complete and binding is not None
        label = '试答已收齐' if complete else ('已收到试答' if entries else '待人工试答')
        status = dict(status=f'{label}（{len(entries)}/3）', ready=ready, complete=complete,
                      received=sorted(entries), question_version=scope['question_sha256'][:12],
                      resubmit=state['resubmit'] and not complete)
        status['prompt'] = prompt(status, task, question, conditions)
        if ready:
            state.pop('pending', None)
            batch = bind(root, state, binding, entries)
            from pilot_history import pilot_round, MAX_PILOT_ROUNDS
            status.update(pilot_round=pilot_round(read(attachment(root, batch, '试答批次'))),
                          max_pilot_rounds=MAX_PILOT_ROUNDS, workflow='pilot-focus-v1')
            if state.get('locked'):
                status['locked'] = state['locked']
                status['prompt'] = '本版已锁票，沿用原卷原票，从已完成处继续，禁止重复发卷。'
            if 'repair' in binding and not state.get('locked'):
                status['repair'] = binding['repair']
                status['prompt'] = ('按批准范围对三份原卷各作三份局部盲判，并重算全卷。'
                                    if binding['repair']['kind'] == 'local' else
                                    '沿用锁定原判，每卷 ballots 填空对象，提供本版汇总并复算。')
            status['pilot'] = dict(source='manual', batch=batch, coverage=coverage, trials=manual_trials(intake))
        elif binding:
            state['pending'] = binding
        update(db, state)
    return status


def intake(question, directory, task, conditions_file, response=()):
    return receive(directory, task, question.read_text(encoding='utf-8-sig'),
                   conditions_file.read_text(encoding='utf-8-sig'), response, reserved=[question, conditions_file])


def table_scale(path):
    from contextlib import closing
    from openpyxl import load_workbook
    from audit_1211 import HOME, rows
    from check_release import scoring_parameters

    with closing(load_workbook(path, read_only=True)) as book:
        home = rows(book[HOME], 4)
        data = rows(book[home[19][3]], 9)
    _, _, weights, caps, process, _ = scoring_parameters(home, data)
    return canonical([weights, caps, sorted(process)])


def collect(question, answer, rubric, directory, task, revision, conditions_file, upstream, response,
            other_scale=False, split=None, repair=None):
    question_text = question.read_text(encoding='utf-8-sig')
    original = verified_inputs(upstream, task, question_text, answer, None if other_scale else rubric)
    from granularity_review import align_book, load_split
    approved = load_split(split, task=task, question=question_text, upstream=original, answer=answer)
    if not other_scale:
        align_book(approved, rubric)
    plan = directory / '可答性.json'
    coverage = read(plan)
    conditions = conditions_file.read_text(encoding='utf-8-sig')
    binding = manual_binding(task, revision, question_text, file_hash(answer), file_hash(rubric),
                             conditions, coverage, original)
    binding['upstream_digest'] = canonical(original)
    binding['split_sha256'] = canonical(approved)
    if not other_scale:
        from pilot_delta import fingerprints
        binding['scale_sha256'] = table_scale(rubric)
        binding['rules'] = fingerprints(rubric)
    if repair:
        require(not other_scale and not response, '仅 1211 已锁定的原三卷可走局部返修')
        binding['repair'] = read(repair)
    return receive(directory, task, question_text, conditions, response, binding=binding, coverage=coverage,
                   reserved=[question, answer, rubric, conditions_file, upstream, plan, split])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('question', type=Path)
    parser.add_argument('answer', type=Path, nargs='?')
    parser.add_argument('rubric', type=Path, nargs='?')
    parser.add_argument('directory', type=Path)
    parser.add_argument('--task', required=True)
    parser.add_argument('--revision', help='当前评分版本，仅建立判卷批次时使用')
    parser.add_argument('--conditions-file', type=Path, required=True)
    parser.add_argument('--split', type=Path)
    parser.add_argument('--upstream', type=Path)
    parser.add_argument('--repair', type=Path, help='经独立确认的 layout、wording 或 local 复验范围。默认全量')
    parser.add_argument('--response', nargs=2, action='append', default=[], metavar=('编号', '匿名原卷.txt'))
    parser.add_argument('--other-scale', action='store_true', help='仅用于非 1211 量表，绑定其实际规则文件')
    args = parser.parse_args()
    if args.answer is None and not any((args.upstream, args.revision, args.other_scale, args.split, args.repair)):
        result = intake(args.question, args.directory, args.task, args.conditions_file, args.response)
    elif all((args.answer, args.rubric, args.upstream, args.revision)):
        result = collect(**vars(args))
    else:
        parser.error('提前收卷只给题面和目录。建立判卷批次另须提供答案、评分表、--revision 、--upstream 和 --split')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (OSError, LookupError, TypeError, ValueError, AttributeError) as exc:
        sys.exit('人工收卷未完成，' + str(exc))
