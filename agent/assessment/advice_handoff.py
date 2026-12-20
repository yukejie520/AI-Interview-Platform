"""A4 internal handoff proposal. Only synthetic JSON travels; no writer, service adapter or score."""
from dataclasses import asdict, dataclass
import json

from ..evidence import digest
from ..guard import ReviewTrace
from ..llm_adapter import _parse
from ..ports import Origin
from .atom_evaluation import Call, Reply, PROPOSE, REVIEW, assess_fixture, inspect_production
from .frozen_rubric import ARCHIVE_SHA256, VERSION, load_frozen_rubric
from .opportunity_index import Route, Task, replay_fixture


SCHEMA = "zhimian.atom-advice.fixture/1"
MAX_BYTES = 2_000_000
ENVELOPE_KEYS = {"schema", "status", "reason", "snapshot", "unsupported_roots", "records"}
KNOWN_STATUS = {"FIXTURE_ONLY", "BLOCKED", "FAILED"}
REVIEWED_STATES = {"MET", "PARTIAL", "INCORRECT", "OMITTED"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _require(ok, code):
    if not ok:
        raise _Rejected(code)


class _Rejected(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Exchange:
    """Independently read fixture transport record. Never included in encoded JSON."""

    identity: str
    call: Call
    reply: Reply


@dataclass(frozen=True, slots=True)
class Lookup:
    """Receiver-owned scope plus requested call ID. The registry must check every component."""

    task: Task
    snapshot_digest: str
    root: str
    indicator_id: str
    method: str
    call_id: str


@dataclass(frozen=True, slots=True)
class Inspection:
    """Diagnostics only; never holds approved records or eligibility for scoring."""

    status: str
    reason: str
    checked_records: int = 0


class _Observed:
    """Locally bind A3 result traces to what its two ports actually saw."""

    def __init__(self, actor):
        self.actor = actor
        self.origin = actor.origin
        self.identity = actor.identity
        self.calls = {}

    def __call__(self, call):
        reply = self.actor(call)
        self.calls[call.call_id] = Exchange(self.identity, call, reply)
        return reply


def _empty(status, reason):
    return dict(schema=SCHEMA, status=status, reason=reason, snapshot=None, unsupported_roots=[], records=[])


def _encode(d):
    raw = _json(d).encode("utf8")
    _require(len(raw) <= MAX_BYTES, "handoff_too_large")
    return raw


def production_availability(ports, request) -> bytes:
    """No DTO carries live evidence; the current ContextPort is a locator-only boundary."""
    r = inspect_production(ports, request)
    return _encode(_empty(r.status, r.reason))


def _quote_anchor(q):
    d = asdict(q)
    del d["text"]
    return d


def _span(span):
    ref, start, end = span
    return dict(reference=ref, start=start, end=end)


def _stamp(x):
    t = x.reply.trace
    return dict(call_id=t.call_id, method=t.method, template=t.method_version,
                checked_at=t.checked_at.isoformat(), input_binding=x.call.binding,
                response_digest=digest(x.reply.raw))


def _project(archive_path, read_frame, proposal, reviewer):
    p, v = _Observed(proposal), _Observed(reviewer)
    result = assess_fixture(archive_path, read_frame, p, v)
    if result.status != "FIXTURE_ONLY":
        return _empty("FAILED", result.reason), None, p, v
    rubric = load_frozen_rubric(archive_path, version=VERSION)
    frame = read_frame()
    _require(digest(_json(asdict(frame))) == result.snapshot_digest, "snapshot_changed")
    ix = replay_fixture(rubric, frame.interview)
    _require(ix.status == "FIXTURE_ONLY" and ix.task == result.task, "source_replay_failed")
    terms = {t.root: t.question_id for t in ix.turns if t.turn == t.root}
    branches = {e.root: dict(path=e.payload.confirmed_path, receipt=e.source_reference,
                             candidate_statement_receipt=e.payload.statement_reference,
                             review_status=e.payload.review_status)
                for e in ix.receipts if type(e.payload) is Route}
    records = []
    for key, row in sorted(result.rows.items()):
        root, aid = key
        a = rubric.atoms[aid]
        o = ix.rows[key]
        checks = row.verification
        traced = checks is not None and checks.trace is not None and row.proposal_trace is not None
        _require(row.state not in REVIEWED_STATES or (traced and checks.supported), "missing_review_trace")
        # Only carry confirmed full messages needed as substantive citations, including counterquotes.
        # Recipient must resolve ALL confirmation anchors for context and whole-root omission checks.
        cited = {q.revision_ref for q in row.quotes}
        if row.counter:
            cited.add(row.counter[0])
        source_range = {ref: (s, e) for ref, s, e in row.source_focus}
        sources = []
        for k in row.sources:
            start, end = source_range[k.reference]
            sources.append(dict(reference=k.reference, version=k.version, locator=k.locator, kind=k.kind,
                                text_hash=k.text_hash, start=start, end=end, excerpt=k.text[start:end]))
        records.append(dict(
            root=root, question_id=terms[root], indicator_id=aid, dimension=a.fields["d"], kind=a.kind,
            state=row.state, reason=row.reason, branch=branches.get(root),
            opportunity=dict(status=o.status, reason=o.reason, references=list(o.references),
                             active_answers=[asdict(b) for b in o.active_answers]),
            review_references=list(row.references), context_anchors=[_quote_anchor(q) for q in row.context_quotes],
            full_quotes=[asdict(q) for q in row.context_quotes if q.revision_ref in cited],
            focus=[_span(s) for s in row.focus], counter=_span(row.counter) if row.counter else None, sources=sources,
            review=(dict(claim_digest=checks.claim_id, verdict=checks.verdict.value,
                         proposal=_stamp(p.calls[row.proposal_trace.call_id]), verification=_stamp(v.calls[checks.trace.call_id]))
                    if traced else None),
        ))
    snapshot = dict(task=asdict(ix.task), through=frame.interview.through, plan_reference=frame.interview.plan_source,
                    digest=result.snapshot_digest, rubric_digest=ARCHIVE_SHA256, offset_unit="unicode_code_point")
    return dict(schema=SCHEMA, status="FIXTURE_ONLY", reason="offline_advice_only", snapshot=snapshot,
                unsupported_roots=list(result.unsupported_roots), records=records), ix.task, p, v


def encode_fixture(archive_path, read_frame, proposer, reviewer) -> bytes:
    """The exporter itself calls A3; callers cannot pass a user-built Result or set its origin."""
    try:
        wire, *_ = _project(archive_path, read_frame, proposer, reviewer)
        _require(wire["status"] != "FIXTURE_ONLY" or
                 digest(_json(asdict(read_frame()))) == wire["snapshot"]["digest"], "snapshot_changed")
        return _encode(wire)
    except _Rejected as e:
        return _encode(_empty("FAILED", str(e)))
    except Exception:
        return _encode(_empty("FAILED", "fixture_export_failed"))


def _load(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "invalid_size_or_type")
    d = _parse(raw.decode("utf8"), MAX_BYTES, 24)
    _require(type(d) is dict and set(d) == ENVELOPE_KEYS and d["schema"] == SCHEMA, "invalid_envelope")
    _require(type(d["status"]) is str and d["status"] in KNOWN_STATUS and type(d["reason"]) is str
             and 0 < len(d["reason"]) <= 256 and type(d["records"]) is list, "invalid_envelope")
    if d["status"] != "FIXTURE_ONLY":
        _require(d["snapshot"] is None and d["unsupported_roots"] == [] and d["records"] == [], "diagnostic_has_payload")
    else:
        _require(type(d["snapshot"]) is dict and type(d["unsupported_roots"]) is list, "invalid_fixture_payload")
    return d


def _body(x):
    return _parse(x.call.body, 1_000_000, 20)


def _payload(x):
    return _parse(x.reply.raw, 100_000, 20)


def _claim(p):
    return digest(_json([_body(p), _payload(p), p.call.call_id]))


def _record(read_call, key, independent, offered, *, forbidden):
    _require(type(key.call_id) is str and len(key.call_id) == 32 and
             all(c in "0123456789abcdef" for c in key.call_id), "invalid_call_id")
    r = read_call(key)
    _require(type(r) is Exchange and type(r.call) is Call and type(r.reply) is Reply
             and type(r.reply.trace) is ReviewTrace and r.reply.origin is Origin.TEST_DOUBLE
             and type(r.identity) is str and bool(r.identity.strip())
             and r.identity not in forbidden, "missing_or_nonindependent_registered_call")
    a, t = r.call, r.reply.trace
    _require(a.call_id == t.call_id == key.call_id and a.method == t.method == key.method
             and a.template == t.method_version == independent.call.template
             and a.instruction == independent.call.instruction
             and a.binding == r.reply.input_binding == digest(_json([a.template, a.call_id, a.body]))
             and _json(_stamp(r)) == _json(offered), "unbound_registered_call")
    return r


def _recheck(wire, expected, task, read_call, p, v):
    _require(_json(wire["snapshot"]) == _json(expected["snapshot"]), "scope_or_snapshot_mismatch")
    _require(len(wire["records"]) == len(expected["records"]), "record_set_mismatch")
    used_calls = set()
    for offered, wanted in zip(wire["records"], expected["records"], strict=True):
        _require(type(offered) is dict and set(offered) == set(wanted), "unexpected_record_field")
        _require(_json({k:x for k,x in offered.items() if k != "review"}) ==
                 _json({k:x for k,x in wanted.items() if k != "review"}), "evidence_or_judgement_mismatch")
        old, new = offered["review"], wanted["review"]
        if new is None:
            _require(old is None, "unexpected_review_trace")
            continue
        _require(type(old) is dict and set(old) == set(new) and old["verdict"] == new["verdict"], "review_verdict_mismatch")
        calls = []
        by_role = (("proposal", PROPOSE, p), ("verification", REVIEW, v))
        for label, method, ours in by_role:
            stamp = old[label]
            _require(type(stamp) is dict and set(stamp) == set(new[label]), "unexpected_trace_field")
            kid = stamp["call_id"]
            _require(type(kid) is str and kid not in used_calls, "duplicate_registered_call")
            key = Lookup(task, expected["snapshot"]["digest"], wanted["root"], wanted["indicator_id"], method, kid)
            calls.append(_record(read_call, key, ours.calls[new[label]["call_id"]], stamp,
                                 forbidden={p.identity, v.identity, *(x.identity for x in calls)}))
            used_calls.add(kid)
        rp, rv = calls
        fresh_p, fresh_v = p.calls[new["proposal"]["call_id"]], v.calls[new["verification"]["call_id"]]
        claim = _claim(rp)
        _require(old["claim_digest"] == _body(rv)["claim"] == _payload(rv)["claim"] == claim,
                 "claim_binding_mismatch")
        # The random call IDs produce distinct valid claims. Normalize ONLY that one field for review comparison.
        _require(_json(_body(rp)) == _json(_body(fresh_p)) and _json(_payload(rp)) == _json(_payload(fresh_p))
                 and _json(dict(_body(rv), claim=claim)) == _json(dict(_body(fresh_v), claim=claim))
                 and _json(dict(_payload(rv), claim=claim)) == _json(dict(_payload(fresh_v), claim=claim)),
                 "independent_recheck_mismatch")
    _require(wire["reason"] == expected["reason"] and _json(wire["unsupported_roots"]) ==
             _json(expected["unsupported_roots"]), "batch_metadata_mismatch")


def inspect_fixture(raw, archive_path, read_frame, read_call, proposer, reviewer) -> Inspection:
    """Consume with receiver-owned test sources and independent test adjudicators, never producer DTOs.

    A received BLOCKED/FAILED is just a diagnostic notice, not verified service provenance.
    Any mismatch rejects the whole fixture envelope; no rows are committed or returned.
    """
    try:
        d = _load(raw)
        if d["status"] != "FIXTURE_ONLY":
            return Inspection(d["status"], "diagnostic_only")
        expected, task, p, v = _project(archive_path, read_frame, proposer, reviewer)
        _require(expected["status"] == "FIXTURE_ONLY", "receiver_source_unavailable")
        _recheck(d, expected, task, read_call, p, v)
        _require(digest(_json(asdict(read_frame()))) == expected["snapshot"]["digest"], "snapshot_changed")
        return Inspection("FIXTURE_ONLY", "independent_fixture_match", len(expected["records"]))
    except _Rejected as e:
        return Inspection("FAILED", str(e))
    except Exception:
        return Inspection("FAILED", "invalid_or_unavailable_handoff")
