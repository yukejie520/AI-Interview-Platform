"""A2 read-only opportunity inspection. No score, omission decision or writer.

inspect_current_port reads only the existing Agent port. replay_fixture is a
separate offline state machine over explicitly synthetic receipts; its output
type cannot express SERVICE evidence. No production receipt adapter exists.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from types import MappingProxyType

from agent.ports import AgentPorts, ContextRequest, Origin, PortError
from .frozen_rubric import FrozenRubric, VERSION

COMMON_C_PROMPT = "不论用了哪种机制，请说明可以复查的验证步骤。"  # Frozen EX17 common receipt.
GAPS = ("assessment_task_and_sealed_plan", "delivery_and_opportunity_receipts",
        "accepted_revision_and_revocation_history", "approved_branch_and_prompt_receipts")


@dataclass(frozen=True, slots=True)
class MessageLocator:
    interview_id: str
    job_id: str
    question_id: str | None
    parent_question_id: str | None
    message_id: str
    seq: int
    role: str
    event_timestamp: int


@dataclass(frozen=True, slots=True)
class PortInspection:
    status: str
    reason: tuple[str, ...]
    # I1 locators only, NOT answer/confirmation/delivery receipts.
    messages: tuple[MessageLocator, ...] = ()
    origin: Origin | None = None
    source_scope: ContextRequest | None = None  # Exact I1 scope; not an assessment-task ID.
    bank_version: str | None = None
    rubric_version: str | None = None


def inspect_current_port(ports: AgentPorts, request: ContextRequest) -> PortInspection:
    """No supplied origin flag or message (even from SERVICE) can unlock scoring."""
    if not isinstance(ports, AgentPorts):
        return PortInspection("FAILED", ("invalid_port",))
    try:
        ctx = ports.read_context(request)
    except PortError as exc:
        return PortInspection("FAILED", (exc.code.value,))
    except Exception:
        return PortInspection("FAILED", ("source_unavailable",))
    if ctx.rubric_version != VERSION:
        return PortInspection("FAILED", ("unconfirmed_rubric_version",), origin=ctx.origin)
    rows = tuple(MessageLocator(m.session_id, m.job_id, m.question_id, m.parent_question_id,
                                m.message_id, m.seq, m.role, m.at) for m in ctx.history)
    return PortInspection("BLOCKED", GAPS, rows, ctx.origin, ctx.scope,
                          ctx.question_bank_version, ctx.rubric_version)


# Internal, synthetic replay vocabulary only; not a new Port, API or database schema.
@dataclass(frozen=True, slots=True)
class Task:
    interview_id: str
    task_id: str
    job_id: str
    snapshot: str
    rubric_version: str


@dataclass(frozen=True, slots=True)
class Turn:
    root: str             # Occurrence, not bank ID. The main turn has turn == root.
    turn: str
    question_id: str      # Bank ID of the main question; inherited by its follow-ups.
    plan_ref: str
    approved_prompt: str = field(repr=False)
    announced_atoms: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PathStatement:
    candidate_reported_path: str   # Confirmed selection message, separate from marker words.
    primary_path: str              # Primary boundary stated by candidate, or UNRESOLVED.


@dataclass(frozen=True, slots=True)
class Route:
    statement_reference: str       # Reviewed before any branch-specific delivery.
    confirmed_path: str
    review_status: str


@dataclass(frozen=True, slots=True)
class Delivery:
    indicator_ids: tuple[str, ...]  # Atom-specific notice, NOT inferred from question text.
    status: str                     # GENERATED | FAILED | DELIVERED
    prompt: str = field(default="", repr=False)  # First branch delivery: frozen full prompt.


@dataclass(frozen=True, slots=True)
class Window:
    delivery_id: str
    status: str                     # FAIR_CLOSED | NOT_GRANTED | UNRESOLVED; no heuristic.


@dataclass(frozen=True, slots=True)
class Revision:
    delivery_id: str
    answer_id: str
    version: int
    text: str = field(repr=False)
    text_hash: str
    replaces: int | None = None
    status: str = "ACCEPTED"        # DRAFT and LATE_REJECTED are audit-only.


@dataclass(frozen=True, slots=True)
class Confirmation:
    delivery_id: str
    answer_id: str
    version: int
    text_hash: str
    confirmation_id: str
    status: str                     # CONFIRMED | REVOKED


@dataclass(frozen=True, slots=True)
class Event:
    task: Task
    root: str
    turn: str
    seq: int                        # Backend order, never client time or input list position.
    event_timestamp: int
    source_reference: str           # Unique receipt locator in this synthetic stream.
    payload: PathStatement | Route | Delivery | Window | Revision | Confirmation


@dataclass(frozen=True, slots=True)
class Fixture:
    task: Task
    plan_source: str
    turns: tuple[Turn, ...]
    through: int
    events: tuple[Event, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Binding:
    delivery_id: str
    answer_id: str
    answer_version: int
    answer_text_hash: str
    confirmation_id: str
    revision_reference: str
    confirmation_reference: str


@dataclass(frozen=True, slots=True)
class Opportunity:
    status: str
    reason: str
    active_answers: tuple[Binding, ...]
    references: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SyntheticIndex:
    status: str
    reason: str
    task: Task
    rows: Mapping[tuple[str, str], Opportunity]
    receipts: tuple[Event, ...]    # Ordered replay with source locators and timestamps.
    superseded_by: Mapping[tuple[str, str, int], int]
    turns: tuple[Turn, ...] = ()
    unsupported_roots: tuple[str, ...] = ()
    reserved_by_root: tuple[tuple[str, tuple[str, ...]], ...] = ()
    fixture_only = True


class _Invalid(ValueError):
    pass


def _require(ok, code):
    if not ok:
        raise _Invalid(code)


def _str(value):
    return type(value) is str and bool(value.strip())


def _nat(value):
    return type(value) is int and value >= 0


def replay_fixture(rubric: FrozenRubric, sample: Fixture) -> SyntheticIndex:
    """Never authoritative. Conflicts poison the whole snapshot, not just one row."""
    try:
        return _replay(rubric, sample)
    except UnicodeError:
        return SyntheticIndex("FAILED", "invalid_answer_encoding", sample.task,
                              MappingProxyType({}), (), MappingProxyType({}))
    except _Invalid as exc:
        return SyntheticIndex("FAILED", str(exc), sample.task, MappingProxyType({}),
                              (), MappingProxyType({}))


def _replay(rubric, sample):
    t = sample.task
    _require(isinstance(t, Task) and all(_str(s) for s in
             (t.interview_id, t.task_id, t.snapshot, t.job_id)) and
             t.rubric_version == rubric.version == VERSION, "invalid_task_or_version")
    _require(_str(sample.plan_source) and type(sample.turns) is tuple and sample.turns and
             type(sample.events) is tuple and _nat(sample.through), "missing_snapshot_plan")
    turns, roots = {}, {}
    plan_refs = set()
    for p in sample.turns:
        _require(isinstance(p, Turn) and all(map(_str, (p.root, p.turn, p.plan_ref, p.question_id)))
                 and p.turn not in turns and p.plan_ref not in plan_refs and p.plan_ref != sample.plan_source, "invalid_plan_turn")
        turns[p.turn] = p
        plan_refs.add(p.plan_ref)
        if p.turn == p.root:
            roots[p.root] = p.question_id
    for p in turns.values():
        _require(roots.get(p.root) == p.question_id, "broken_plan_parent")
        _require(_str(p.approved_prompt) and type(p.announced_atoms) is tuple and
                 all(map(_str, p.announced_atoms)) and len(p.announced_atoms) == len(set(p.announced_atoms)),
                 "invalid_frozen_notice")
    questions = {r: rubric.lookup(t.job_id, q).question for r, q in roots.items()}
    for p in turns.values():
        q = questions[p.root]
        allowed = {a["id"] for a in q["atoms"] if rubric.atoms[a["id"]].kind != "RETIRED_ALIAS"} if q else set()
        _require(set(p.announced_atoms) <= allowed, "plan_has_foreign_indicator")
    # Unknown bank IDs are unsupported. Never invent atoms; still check task/receipt boundaries.
    by_ref, by_seq = {}, {}
    for e in sample.events:
        _require(isinstance(e, Event) and e.task == t and _str(e.root) and _str(e.turn) and e.turn in turns
                 and turns[e.turn].root == e.root, "cross_scope_or_wrong_question")
        _require(_nat(e.seq) and 1 <= e.seq <= sample.through and _nat(e.event_timestamp)
                 and _str(e.source_reference) and e.source_reference not in plan_refs
                 and e.source_reference != sample.plan_source, "invalid_receipt")
        _require(by_ref.get(e.source_reference, e) == e and by_seq.get(e.seq, e) == e,
                 "conflicting_duplicate")
        by_ref[e.source_reference] = by_seq[e.seq] = e
    # Through is an explicitly complete, task-local fixture stream, not the I1 message seq.
    _require(len(by_seq) == sample.through, "missing_authority_record")
    ordered = tuple(by_seq[i] for i in range(1, len(by_seq) + 1))
    routes, deliveries, windows, revisions, current, confirms, replaced = {}, {}, {}, {}, {}, {}, {}
    answer_owner, confirmation_owner = {}, {}
    delivered_turns, branch_prompts, statements = set(), set(), {}
    for e in ordered:
        x, turn, root = e.payload, e.turn, e.root
        q = questions[root]
        if type(x) is PathStatement:
            _require(roots[root] == "JAVA_025" and turn == root and root not in routes and
                     _str(x.candidate_reported_path) and x.primary_path in ("LOCK", "NONLOCK", "UNRESOLVED"),
                     "invalid_candidate_path_statement")
            statements[root] = e
        elif type(x) is Route:
            stmt = statements.get(root)
            _require(roots[root] == "JAVA_025" and turn == root and root not in routes
                     and stmt and stmt.source_reference == x.statement_reference and x.review_status == "APPROVED"
                     and stmt.payload.primary_path == x.confirmed_path
                     and x.confirmed_path in ("LOCK", "NONLOCK"), "invalid_or_conflicting_route")
            routes[root] = e
        elif type(x) is Delivery:
            _require(isinstance(x.prompt, str) and x.status in ("GENERATED", "FAILED", "DELIVERED") and
                     type(x.indicator_ids) is tuple and all(map(_str, x.indicator_ids))
                     and len(set(x.indicator_ids)) == len(x.indicator_ids), "invalid_delivery")
            if q is None:
                _require(not x.indicator_ids, "unsupported_indicator")
            for atom_id in x.indicator_ids:
                a = rubric.atoms.get(atom_id)
                _require(a is not None and atom_id in {i["id"] for i in q["atoms"]}
                         and a.kind != "RETIRED_ALIAS", "unexpected_or_retired_indicator")
                if a.kind == "REQUIRED_IF" and x.status == "DELIVERED":
                    _require(root in routes and routes[root].payload.confirmed_path == a.fields["branch"],
                             "branch_delivery_before_or_against_lock")
            if x.status == "DELIVERED":
                _require(turn == root or root in delivered_turns, "followup_before_main_delivery")
                p = turns[turn]
                _require(x.prompt == p.approved_prompt and set(x.indicator_ids) == set(p.announced_atoms),
                         "delivery_does_not_match_frozen_notice")
                if roots[root] == "JAVA_025" and root not in branch_prompts and x.indicator_ids:
                    if not any(rubric.atoms[a].kind == "REQUIRED_IF" for a in x.indicator_ids):
                        _require(x.indicator_ids == ("JAVA_025-06",) and x.prompt == COMMON_C_PROMPT,
                                 "missing_separate_common_notice")
                if any(rubric.atoms[a].kind == "REQUIRED_IF" for a in x.indicator_ids) and root not in branch_prompts:
                    branch = q["activation"]["branches"][routes[root].payload.confirmed_path]
                    _require(set(x.indicator_ids) == set(branch["ids"]) | set(q["activation"]["common"])
                             and x.prompt == branch["prompt"], "missing_full_branch_notice")
                    branch_prompts.add(root)
                _require(turn not in delivered_turns, "two_delivery_receipts_for_turn")
                delivered_turns.add(turn)
            deliveries[e.source_reference] = e
        elif type(x) in (Window, Revision, Confirmation):
            _require(_str(x.delivery_id), "invalid_delivery_reference")
            d = deliveries.get(x.delivery_id)
            _require(d is not None and d.turn == turn and d.root == root and
                     d.payload.status == "DELIVERED", "missing_or_wrong_delivery")
            if type(x) is Window:
                _require(x.status in ("FAIR_CLOSED", "NOT_GRANTED", "UNRESOLVED") and
                         x.delivery_id not in windows, "conflicting_window")
                windows[x.delivery_id] = e
                continue
            _require(_str(x.answer_id) and _nat(x.version) and x.version > 0 and
                     answer_owner.setdefault(x.answer_id, x.delivery_id) == x.delivery_id,
                     "answer_identity_conflict")
            key = (x.delivery_id, x.answer_id, x.version)
            if type(x) is Revision:
                _require(type(x.text) is str and x.text.strip() and
                         sha256(x.text.encode("utf-8")).hexdigest() == x.text_hash,
                         "answer_hash_mismatch")
                _require(x.status in ("ACCEPTED", "DRAFT", "LATE_REJECTED") and
                         (x.replaces is None or (_nat(x.replaces) and x.replaces > 0)),
                         "invalid_revision")
                if x.status != "ACCEPTED":
                    continue
                if key in revisions:
                    _require(revisions[key].payload == x, "contradictory_revision")
                    continue  # Idempotent old replay never resets the head.
                old = current.get(x.delivery_id)
                if old is None:
                    _require(x.version == 1 and x.replaces is None, "unknown_first_revision")
                else:
                    _require(old[1] == x.answer_id and x.replaces == old[2] and
                             x.version == old[2] + 1, "broken_version_lineage")
                    replaced[old] = x.version
                _require(x.delivery_id not in windows, "accepted_after_window_closed")
                current[x.delivery_id], revisions[key] = key, e
            else:
                rev = revisions.get(key)
                _require(rev is not None and x.text_hash == rev.payload.text_hash and
                         _str(x.confirmation_id) and
                         confirmation_owner.setdefault(x.confirmation_id, key) == key,
                         "confirmation_not_bound_to_revision")
                old = confirms.get(key)
                if old and old.payload == x:
                    continue
                if x.status == "REVOKED":
                    _require(old and old.payload.status == "CONFIRMED" and
                             old.payload.confirmation_id == x.confirmation_id, "unknown_revocation")
                else:
                    _require(x.status == "CONFIRMED" and old is None and
                             key == current.get(x.delivery_id) and x.delivery_id not in windows,
                             "stale_or_conflicting_confirmation")
                confirms[key] = e
        else:
            raise _Invalid("unknown_event_type")
    _require(delivered_turns == {w.turn for w in windows.values()}, "missing_window_disposition")
    rows = {}
    for root, q in questions.items():
        if q is None:
            continue
        route = routes.get(root)
        for raw in q["atoms"]:
            aid = raw["id"]
            atom = rubric.atoms[aid]
            refs = [sample.plan_source, turns[root].plan_ref]
            if route:
                refs.extend((route.payload.statement_reference, route.source_reference))
            candidates = [d for d in deliveries.values() if d.root == root and
                          aid in d.payload.indicator_ids]
            eligible, missing, unconfirmed = [], False, False
            for d in candidates:
                did = d.source_reference
                refs.extend([turns[d.turn].plan_ref, did])
                if d.payload.status != "DELIVERED":
                    continue
                win, key = windows.get(did), current.get(did)
                if win:
                    refs.append(win.source_reference)
                if key:
                    rev, c = revisions[key], confirms.get(key)
                    refs.append(rev.source_reference)
                    if c:
                        refs.append(c.source_reference)
                if win.payload.status == "UNRESOLVED":
                    missing = True  # A real unresolved disposition differs from a missing source row.
                    continue
                if win.payload.status == "NOT_GRANTED" or not key:
                    continue
                if not c or c.payload.status != "CONFIRMED":
                    unconfirmed = True
                else:
                    eligible.append(Binding(did, key[1], key[2], rev.payload.text_hash,
                                            c.payload.confirmation_id, rev.source_reference,
                                            c.source_reference))
            if atom.kind == "RETIRED_ALIAS":
                st, why = "NOT_APPLICABLE", "retired_alias"
            elif roots[root] == "JAVA_025" and raw["d"] == "R" and route is None:
                st, why = "NOT_OBSERVED", "branch_not_confirmed"
            elif atom.kind == "REQUIRED_IF" and route.payload.confirmed_path != raw["branch"]:
                st, why = "NOT_APPLICABLE", "inactive_branch"
            elif missing:
                st, why = "INSUFFICIENT", "window_disposition_unverified"
            elif unconfirmed:
                st, why = "NOT_OBSERVED", "confirmation_missing_or_revoked"
            elif eligible:
                st, why = "OPPORTUNITY", "confirmed_reply_with_fair_window"
            else:
                st, why = "NOT_OBSERVED", "no_verifiable_answer_opportunity"
            rows[(root, aid)] = Opportunity(st, why, tuple(eligible) if st == "OPPORTUNITY" else (),
                                             tuple(dict.fromkeys(refs)))
    return SyntheticIndex("FIXTURE_ONLY", "", t, MappingProxyType(rows), ordered,
                          MappingProxyType(replaced), sample.turns,
                          tuple(r for r, q in questions.items() if q is None),
                          tuple((r, tuple(q["activation"]["pending"])) for r, q in questions.items()
                                if roots[r] == "JAVA_025" and r not in routes))
