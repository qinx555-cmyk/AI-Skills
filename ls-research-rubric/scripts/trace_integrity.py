"""核对已由独立渠道验源的同卷调用记录。仅核对归属和结构，未替代平台验源或语义判卷。"""
from datetime import datetime
import hashlib
import json
import re


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "JSON 有重复键")
    return result


def token(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def identifiers(values):
    return (isinstance(values, list) and all(token(v) for v in values)
            and len(set(values)) == len(values))


def payload(value):
    # 只接受具有原始内容的调用，缺省字段或空壳对象不充当输入输出证据。
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(payload(v) for v in value.values())
    if isinstance(value, list):
        return any(payload(v) for v in value)
    return type(value) in (int, bool, float)


def verify_trace(raw_bytes, task_id, revision, run_id, submission_sha256,
                 verdicts, decisions, required_skills):
    """verdicts、decisions 只列已判 K。required_skills 取自外部冻结清单，包括待核 K。"""
    require(hashlib.sha256(raw_bytes).hexdigest() != submission_sha256, "答卷或其副本不能充当平台轨迹")
    trace = json.loads(raw_bytes.decode("utf-8-sig"), object_pairs_hook=unique)
    require(isinstance(trace, dict) and trace.get("schema") == "1211-trace-v1"
            and token(trace.get("source")) and trace.get("complete") is True,
            "缺少完整平台轨迹或来源")
    binding = dict(task_id=task_id, revision=revision, run_id=run_id, submission_sha256=submission_sha256)
    require(all(token(v) and trace.get(k) == v for k, v in binding.items())
            and re.fullmatch("[0-9a-f]{64}", submission_sha256), "平台轨迹与题号、版本、批次或答卷不符")
    require(isinstance(verdicts, dict) and verdicts and isinstance(decisions, dict)
            and isinstance(required_skills, dict) and decisions.keys() == verdicts.keys()
            and verdicts.keys() <= required_skills.keys(), "已判 K、轨迹依据与冻结技能未逐项对应")
    calls = trace.get("calls")
    require(isinstance(calls, list), "缺少平台调用事件列表")
    events = {}
    for call in calls:
        require(isinstance(call, dict) and token(call.get("call_id")) and token(call.get("skill"))
                and call["call_id"] not in events, "平台事件编号重复或缺调用名称")
        require(payload(call.get("input")) and payload(call.get("output")), "缺平台调用输入或返回内容")
        timestamp = call.get("started_at")
        try:
            when = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            require(when.utcoffset() is not None, "调用时间缺少时区")
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("调用时间无效或缺少时区") from exc
        events[call["call_id"]] = call["skill"]
    for key, bit in verdicts.items():
        decision, required = decisions[key], required_skills[key]
        require(type(bit) is int and bit in (0, 1) and isinstance(decision, dict)
                and token(decision.get("reason")), f"{key} 缺轨迹判据或理由")
        require(required and identifiers(required) and decision.get("required_skills") == required,
                f"{key} 指定技能与冻结清单不符")
        ids = decision.get("call_ids")
        require(identifiers(ids) and set(ids) <= events.keys(), f"{key} 调用编号与平台事件不符")
        if bit:
            require(set(required) <= {events[i] for i in ids}, f"{key} 所引事件未覆盖指定技能")
