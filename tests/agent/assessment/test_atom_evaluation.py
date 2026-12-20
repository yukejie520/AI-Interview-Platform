"""Offline A3 acceptance. All replies, adjudications, names and documents are scripted fixtures.

The reference reviewer does not read the proposed state or know what the first double returned.
Small synthetic phrase examples are test annotations, not a production semantic classifier.
"""
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest

from agent.assessment.atom_evaluation import (
    CHECKS, PROPOSE, REVIEW, FixtureFrame, Knowledge, Reply, RootClosure, assess_fixture, inspect_production,
)
from agent.assessment.frozen_rubric import VERSION, load_frozen_rubric
from agent.assessment.opportunity_index import (
    Task, Turn, Event, Fixture, Delivery, Revision, Confirmation, Window, Route, PathStatement,
)
from agent.evidence import digest
from agent.guard import ReviewFailure, ReviewTrace
from agent.ports import Failure, Origin
import test_opportunity_index as a2tests


TASK = Task("synthetic-chat", "fixture-task", "java-backend", "snap-1", VERSION)
ROOT = "main/01"
DEFAULT = "我把 int 赋给 Integer 时发生装箱，常见编译结果是 Integer.valueOf。"
AID = "JAVA_001-01"
PROMPT = "请明确说明 int 自动装箱为 Integer 的转换和常见调用入口。"  # Explicit synthetic delivered requirement.
SOURCE = "本合成资料：装箱把基本值转换为包装类型，Integer 常经 valueOf 转换；不能断言每次都创建新对象。"


def _e(i, payload, task, turn, root):
    return Event(task, root, turn, i, 1700000000 + i, f"e{i}", payload)


def frame(text=DEFAULT, aid=AID, *, follow=None, follow_atoms=None, close="CONFIRMED_COMPLETE",
          fair="FAIR_CLOSED", confirmed=True, source=True, root=ROOT, job=None):
    qid = aid.split("-")[0]
    task = replace(TASK, job_id=job or ("web-frontend" if qid.startswith("WEB") else "java-backend"))
    texts = [text] if follow is None else [text, follow]
    evs, turns, confs = [], [], []
    for n, t in enumerate(texts):
        turn = root if n == 0 else f"{root}/follow"
        ids = (aid,) if n == 0 or follow_atoms is None else follow_atoms
        actual = {"JAVA_025-06":"不论用了哪种机制，请说明可以复查的验证步骤。",
                  "JAVA_038-01":"请说明本人负责的具体工作，与团队其他人的任务区分。",
                  "WEB_001-01":"请按从内到外顺序说明盒模型各层及相对位置。",
                  "JAVA_001-09":"可补充一个三元表达式隐式拆箱的具体例子。"}.get(aid,PROMPT)
        if not ids: actual = "还有补充或需要更正的地方吗？"
        turns.append(Turn(root, turn, qid, "plan/" + turn, actual, ids))

        def add(payload):
            e = _e(len(evs) + 1, payload, task, turn, root)
            evs.append(e)
            return e.source_reference
        did = add(Delivery(ids, "DELIVERED", actual))
        if t is not None:
            h = digest(t)
            add(Revision(did, f"a{n}", 1, t, h))
            if confirmed:
                confs.append(add(Confirmation(did, f"a{n}", 1, h, f"confirm{n}", "CONFIRMED")))
        add(Window(did, fair))
    fx = Fixture(task, "plan-seal", tuple(turns), len(evs), tuple(evs))
    closures = (RootClosure(task, root, len(evs), "whole-root-receipt", tuple(confs), close),) if close else ()
    source_text = ("本合成资料：盒模型从内到外是内容、内边距、边框、外边距。" if qid.startswith("WEB") else SOURCE)
    docs = (Knowledge(root, aid, "source/1", "docs@1", "fixture:spec:3", source_text, digest(source_text),
                      "RAG", "CURRENT"),) if source else ()
    return FixtureFrame(fx, closures, docs)


class Actor:
    origin = Origin.TEST_DOUBLE

    def __init__(self, role, fn):
        self.role = role
        self.identity = "fixture/" + role
        self.fn = fn
        self.seen = []
        self.transport = lambda out, req: out

    def __call__(self, call):
        assert call.method == self.role
        b = json.loads(call.body)
        self.seen.append((call, b))
        raw = self.fn(b)
        trace = ReviewTrace(self.role, call.template, call.call_id, datetime(2026, 12, 20, tzinfo=timezone.utc))
        out = Reply(self.origin, call.binding, trace, raw if type(raw) is str else json.dumps(raw, ensure_ascii=False))
        return self.transport(out, call)


def proposer(state="MET", mutate=None, pick=lambda b: b["answers"][0], technical=False):
    def run(b):
        a = pick(b)
        focus = {"ref": a["revision_ref"], "start": 0, "end": len(a["text"]), "quote": a["text"]}
        val = dict(state=state, focus=[] if state in ("OMITTED", "INSUFFICIENT") else [focus],
                   sources=[] if state in ("OMITTED", "INSUFFICIENT") else [k["reference"] for k in b["knowledge"]],
                   knowledge_needed=technical, counter=None)
        return mutate(val, b) if mutate else val
    return Actor(PROPOSE, run)


def reviewer(finding="MET", mutate=None, vote=None, needed=False):
    def run(b):
        assert "state" not in b and "confidence" not in b and "rationale" not in b
        state = finding(b) if callable(finding) else finding
        val = dict(claim=b["claim"], finding=state, reviewed=[q["confirmation_ref"] for q in b["answers"]],
                   checks=dict.fromkeys(CHECKS, "pass"), knowledge_needed=needed,
                   source_verdicts={k["reference"]: dict(
                       verdict=vote or ("refutes_answer" if state == "INCORRECT" else "supports_anchor"),
                       start=0, end=len(k["text"]), quote=k["text"]) for k in b["knowledge"]
                       if k["reference"] in b["cited_sources"]})
        return mutate(val, b) if mutate else val
    return Actor(REVIEW, run)


class AtomAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = os.environ["ZHIMIAN_FROZEN_RUBRIC_ZIP"]

    def batch(self, f, p=None, r=None):
        return assess_fixture(self.archive, lambda: f, p or proposer(), r or reviewer())

    def row(self, f, p=None, r=None, aid=AID):
        b = self.batch(f, p, r)
        self.assertEqual(b.status, "FIXTURE_ONLY", b.reason)
        return b.rows[ROOT, aid]

    def test_three_anchors_and_distinct_calls(self):
        samples = {DEFAULT: "MET", "我知道基本值会变成包装对象，具体入口记不清。": "PARTIAL",
                   "装箱一定每次新建一个对象。": "INCORRECT"}
        for text, status in samples.items():
            with self.subTest(status=status):
                f, p, r = frame(text), proposer(status), reviewer(lambda b: samples[b["answers"][0]["text"]])
                row = self.row(f, p, r)
                self.assertEqual(row.state, status)
                self.assertTrue(row.verification.supported)
                self.assertNotEqual(row.verification.trace.call_id, row.proposal_trace.call_id)
                self.assertNotEqual(p.seen[0][0].template, r.seen[0][0].template)
                self.assertEqual(r.seen[0][1]["fields"][status.lower()], p.seen[0][1]["fields"][status.lower()])
                self.assertEqual(row.quotes[0].text, text)
                self.assertEqual(row.sources[0].version, "docs@1")
                self.assertFalse(hasattr(row, "score"))

    def test_full_original_with_unicode_and_repeated_phrase(self):
        raw = "🙂e\u0301\r\n 不是我做的；我做的是验证，后来又复查验证。 "
        def focus(v, b):
            q = b["answers"][0]; s=q["text"].rindex("验证")
            v["focus"]=[dict(ref=q["revision_ref"],start=s,end=s+2,quote="验证")]
            return v
        row = self.row(frame(raw, aid="JAVA_038-01",source=False),proposer(mutate=focus),aid="JAVA_038-01")
        q, = row.quotes
        self.assertEqual((q.text,q.start,q.end,q.text_hash),(raw,0,len(raw),digest(raw)))
        self.assertEqual(q.text[slice(*row.focus[0][1:])], "验证")

    def test_protection_negation_contrast_ownership_and_hypothetical(self):
        aid="JAVA_038-01"
        # The verifier reads whole utterances; it never sees the initial model's high judgement.
        annotations={"不是我部署的，是同事；我只看了演示。":"ownership",
                     "开始我说负责上线，但更正：没有参与。":"corrections",
                     "如果以后参加，我会部署；这不是以前的经历。":"qualifiers",
                     "我没有优化过任何生产服务。":"polarity"}
        for text,why in annotations.items():
            with self.subTest(why=why):
                f=frame(text,aid=aid,source=False)
                def derive(v,b):
                    actual=b["answers"][0]["text"]
                    v["checks"][annotations[actual]]="conflict";return v
                row=self.row(f,proposer(),reviewer(mutate=derive),aid)
                self.assertEqual(row.state,"INSUFFICIENT")
                self.assertFalse(row.verification.supported)
                self.assertNotEqual(row.state,"INCORRECT")
                self.assertFalse(row.quotes)

    def test_missing_knowledge_does_not_make_wrong(self):
        for state in ("MET","PARTIAL","INCORRECT"):
            r=reviewer(state); row=self.row(frame(source=False),proposer(state),r)
            self.assertEqual(row.state,"INSUFFICIENT"); self.assertFalse(r.seen)

    def test_source_hit_is_not_entailment_or_counterevidence(self):
        for v in ("unrelated","unknown","conflict","supports_anchor"):
            self.assertEqual(self.row(frame(),proposer("INCORRECT"),reviewer("INCORRECT",vote=v)).state,"INSUFFICIENT")
        for standing in ("CONFLICT","STALE"):
            f=frame();f=replace(f,knowledge=(replace(f.knowledge[0],standing=standing),))
            self.assertEqual(self.row(f).state,"INSUFFICIENT")

    def test_equivalent_solution_with_pinned_alternative_source(self):
        f=frame();f=replace(f,knowledge=(replace(f.knowledge[0],kind="APPROVED_ALTERNATIVE"),))
        self.assertEqual(self.row(f).sources[0].kind,"APPROVED_ALTERNATIVE")
        row=self.row(f,r=reviewer(mutate=lambda v,b:dict(v,checks={**v["checks"],"equivalents":"unknown"})))
        self.assertEqual(row.state,"INSUFFICIENT")

    def test_nontech_requires_source_if_reviewer_identifies_technical_claim(self):
        a="JAVA_038-01"; f=frame("我参加了复查。",aid=a,source=False)
        self.assertEqual(self.row(f,proposer(),reviewer(needed=True),a).state,"INSUFFICIENT")

    def test_omitted_only_after_confirmed_whole_root_including_untagged_followups(self):
        f=frame("这里只谈拆箱。",follow="我补充一个与装箱入口无关的风险。",follow_atoms=())
        p,r=proposer("OMITTED"),reviewer("OMITTED")
        row=self.row(f,p,r)
        self.assertEqual((row.state,row.reason),("OMITTED","explicit_requirement_not_addressed"))
        self.assertEqual(len(row.context_quotes),2)
        self.assertFalse(row.quotes or row.focus or row.sources)
        self.assertIn("whole-root-receipt",row.references)
        self.assertEqual(r.seen[0][1]["answers"][1]["turn"],ROOT+"/follow")

    def test_omission_not_inferred_from_blank_extractor_or_partial_read(self):
        for closure in (None,"OPEN"):
            self.assertEqual(self.row(frame(close=closure),proposer("OMITTED"),reviewer("OMITTED")).state,"INSUFFICIENT")
        for closure in ("EARLY_END", "SKIPPED"):
            self.assertEqual(self.row(frame(close=closure),proposer("OMITTED"),reviewer("OMITTED")).state,"NOT_OBSERVED")
        f=frame(follow="追问中解释了等价实现",follow_atoms=())
        self.assertEqual(self.row(f,proposer("OMITTED"),reviewer("MET")).state,"INSUFFICIENT")
        short=reviewer("OMITTED",mutate=lambda v,b:dict(v,reviewed=v["reviewed"][:1]))
        self.assertEqual(self.row(f,proposer("OMITTED"),short).state,"FAILED")
        abstain=self.row(f,proposer("INSUFFICIENT"));self.assertEqual(abstain.state,"INSUFFICIENT")

    def test_omission_stale_closure_and_optional(self):
        f=frame(follow="another",follow_atoms=())
        self.assertEqual(self.batch(replace(f,closures=(replace(f.closures[0],confirmation_refs=("e3",)),))).status,"FAILED")
        aid="JAVA_001-09";f=frame(aid=aid)
        self.assertEqual(self.row(f,proposer("OMITTED"),reviewer("OMITTED"),aid).state,"INSUFFICIENT")
        p=proposer("OMITTED",mutate=lambda v,b:dict(v,focus=[dict(ref="e2",start=0,end=1,quote=DEFAULT[0])]))
        self.assertEqual(self.row(frame(),p,reviewer("OMITTED")).state,"FAILED")

    def test_untagged_correction_prevents_cherry_picking(self):
        f=frame("我完成了部署。",aid="JAVA_038-01",follow="更正：我没部署，是同事做的。",follow_atoms=(),source=False)
        def check(v,b):
            if "没部署" in b["answers"][1]["text"]: v["checks"]["corrections"]="conflict"
            return v
        r=reviewer(mutate=check);row=self.row(f,proposer(),r,"JAVA_038-01")
        self.assertEqual(row.state,"INSUFFICIENT"); self.assertEqual(len(r.seen[0][1]["answers"]),2)

    def test_same_atom_main_followup_one_row_one_review(self):
        f=frame(follow=DEFAULT)
        p,r=proposer(),reviewer(); b=self.batch(f,p,r)
        self.assertEqual(sum(key==(ROOT,AID) for key in b.rows),1)
        self.assertEqual((len(p.seen),len(r.seen)),(1,1))
        self.assertEqual(len(b.rows[ROOT,AID].context_quotes),2)

    def test_window_unobserved_insufficient_and_failed(self):
        for fair,text,confirmed,state in (("UNRESOLVED",None,False,"INSUFFICIENT"),
                                         ("NOT_GRANTED",DEFAULT,True,"NOT_OBSERVED"),
                                         ("FAIR_CLOSED",DEFAULT,False,"NOT_OBSERVED")):
            p=proposer();res=self.row(frame(text,close=None,fair=fair,confirmed=confirmed),p)
            self.assertEqual(res.state,state); self.assertFalse(p.seen)
        f=frame();bad=replace(f.interview,through=f.interview.through+1)
        self.assertEqual(self.batch(replace(f,interview=bad)).status,"FAILED")

    def test_unknown_question_never_invents_an_atom(self):
        f=frame();i=f.interview
        t=replace(i.turns[0],question_id="JAVA_099",announced_atoms=())
        d=replace(i.events[0],payload=replace(i.events[0].payload,indicator_ids=()))
        b=self.batch(replace(f,knowledge=(),interview=replace(i,turns=(t,),events=(d,*i.events[1:]))))
        self.assertEqual(b.unsupported_roots,(ROOT,)); self.assertFalse(b.rows)

    def test_conditional_branch_scope_both_paths_and_pending(self):
        q="JAVA_025"; rub=load_frozen_rubric(self.archive,version=VERSION)
        menu=rub.questions[q]["activation"]
        for route,other in (("LOCK","NONLOCK"),("NONLOCK","LOCK")):
            active=menu["branches"][route]; ids=tuple(menu["common"])+tuple(active["ids"]);prompt=active["prompt"]
            f=frame(aid="JAVA_025-06",source=False); i=f.interview
            t=replace(i.turns[0],announced_atoms=ids,approved_prompt=prompt)
            rev=Revision("e3","a",1,DEFAULT,digest(DEFAULT))
            payloads=(PathStatement(route,route),Route("e1",route,"APPROVED"),Delivery(ids,"DELIVERED",prompt),
                      rev,Confirmation("e3","a",1,rev.text_hash,"c","CONFIRMED"),Window("e3","FAIR_CLOSED"))
            evs=tuple(_e(n,x,i.task,ROOT,ROOT) for n,x in enumerate(payloads,1))
            f=FixtureFrame(replace(i,turns=(t,),events=evs,through=6))
            p=proposer("OMITTED"); b=self.batch(f,p,reviewer("OMITTED"))
            self.assertEqual(b.status,"FIXTURE_ONLY",b.reason)
            self.assertEqual(b.rows[ROOT,menu["branches"][other]["ids"][0]].state,"NOT_APPLICABLE")
            self.assertEqual(b.rows[ROOT,"JAVA_025-04"].state,"NOT_APPLICABLE")
            self.assertEqual(b.rows[ROOT,active["ids"][0]].state,"INSUFFICIENT") # no closure
            self.assertNotIn(menu["branches"][other]["ids"][0],[v["atom"] for _,v in p.seen])
            complete=replace(f,closures=(RootClosure(i.task,ROOT,6,"receipt/closed",("e5",),"CONFIRMED_COMPLETE"),))
            yes=self.batch(complete,proposer("OMITTED"),reviewer("OMITTED"))
            self.assertEqual(yes.rows[ROOT,active["ids"][0]].state,"OMITTED")
            self.assertEqual(yes.rows[ROOT,menu["branches"][other]["ids"][0]].state,"NOT_APPLICABLE")
        f=frame("并发发两次同一请求，把入参和响应都记下来复查。",aid="JAVA_025-06",source=False); b=self.batch(f)
        self.assertEqual(b.rows[ROOT,"JAVA_025-06"].state,"MET")
        self.assertEqual(b.rows[ROOT,"JAVA_025-07"].state,"NOT_OBSERVED")

    def test_web_role_and_source_ref_integrity(self):
        f=frame("按从内到外：内容、内边距、边框、外边距。",aid="WEB_001-01")
        self.assertEqual(self.row(f,aid="WEB_001-01").state,"MET")
        bad=replace(f,knowledge=(replace(f.knowledge[0],text_hash="0"*64),))
        self.assertEqual(self.batch(bad).status,"FAILED")

    def test_strict_schema_duplicate_keys_span_ref_and_score_injection(self):
        changes=[lambda v,b:dict(v,score=100),lambda v,b:dict(v,sources=["arbitrary"]),
                 lambda v,b:dict(v,focus=[dict(v["focus"][0],quote="不是原话")]),
                 lambda v,b:dict(v,focus=[dict(v["focus"][0],start=False)]),
                 lambda v,b:dict(v,focus=[dict(v["focus"][0],ref="another-session")]),
                 lambda v,b:'{"state":"MET","state":"MET"}']
        for mut in changes:
            self.assertEqual(self.row(frame(),proposer(mutate=mut)).state,"FAILED")

    def test_replayed_call_wrong_version_and_source_identity(self):
        p,r=proposer(),reviewer(); r.identity=p.identity
        self.assertEqual(self.batch(frame(),p,r).status,"FAILED")
        self.assertEqual(self.batch(frame(),p,p).status,"FAILED")
        r=reviewer();r.origin=Origin.SERVICE
        self.assertEqual(self.batch(frame(),p,r).status,"FAILED")
        for op in (lambda out,req:replace(out,input_binding="previous"),
                   lambda out,req:replace(out,trace=replace(out.trace,call_id=p.seen[-1][0].call_id)),
                   lambda out,req:replace(out,trace=replace(out.trace,method_version="old"))):
            r=reviewer();r.transport=op; self.assertEqual(self.row(frame(),p,r).state,"FAILED")
        r=reviewer(mutate=lambda v,b:dict(v,claim="other-atom"));self.assertEqual(self.row(frame(),p,r).state,"FAILED")

    def test_review_fault_timeout_unknown_conflict_never_admitted(self):
        for exc in (TimeoutError(), ReviewFailure(Failure.MODEL_TIMEOUT),RuntimeError("private")):
            def fail(_): raise exc
            row=self.row(frame(),r=Actor(REVIEW,fail))
            self.assertEqual(row.state,"FAILED");self.assertNotIn("private",row.reason);self.assertFalse(row.quotes)
        for vote in ("conflict","unknown"):
            r=reviewer(mutate=lambda v,b:dict(v,checks={**v["checks"],"anchor":vote}))
            row=self.row(frame(),r=r); self.assertEqual(row.state,"INSUFFICIENT");self.assertFalse(row.verification.supported)

    def test_mutated_snapshot_invalidates_batch_and_original_zip_required(self):
        a=frame();z=replace(a,knowledge=());seq=iter([a,z,z])
        out=assess_fixture(self.archive,lambda:next(seq),proposer(),reviewer());self.assertEqual(out.status,"FAILED")
        with tempfile.TemporaryDirectory() as d:
            changed=Path(d)/"fake.zip";changed.write_bytes(b"not the approved zip")
            self.assertEqual(assess_fixture(changed,lambda:a,proposer(),reviewer()).status,"FAILED")

    def test_production_never_uses_fixture_even_if_supplied(self):
        existing = a2tests.ExistingPortBoundary()
        existing.setUp()
        for origin in (Origin.TEST_DOUBLE, Origin.SERVICE):
            existing.read.origin = origin
            existing.read.read_context.return_value = replace(existing.ctx, origin=origin)
            res = inspect_production(replace(existing.ports, origin=origin), existing.req)
            self.assertEqual((res.status, dict(res.rows)), ("BLOCKED", {}))
            self.assertFalse(existing.unused.mock_calls)
        res=inspect_production(frame(),None);self.assertEqual((res.status,dict(res.rows)),("FAILED",{}))
        res=assess_fixture(self.archive,lambda:object(),proposer(),reviewer())
        self.assertEqual(res.status,"FAILED")

    def test_omission_requires_explicit_notice_and_no_whole_question_refusal(self):
        for guard in ("explicit_notice", "not_whole_refusal"):
            item=frame("这一题我跳过。") if guard == "not_whole_refusal" else frame()
            def review_notice(v, b):
                self.assertEqual(b["fair_notices"][0]["payload"]["status"],"DELIVERED")
                v["checks"][guard]="unknown"
                return v
            out=self.row(item,proposer("OMITTED"),reviewer("OMITTED",mutate=review_notice))
            self.assertEqual(out.state,"INSUFFICIENT")
        r=reviewer()
        self.assertEqual(self.row(frame(close="SKIPPED"),r=r).state,"NOT_OBSERVED")
        self.assertFalse(r.seen)

    def test_bound_knowledge_passages_must_reproduce_original(self):
        row=self.row(frame())
        k=row.sources[0]
        self.assertEqual(row.source_focus,((k.reference,0,len(k.text)),))
        def tamper(v,b):
            v["source_verdicts"]["source/1"]["quote"]="not from source"
            return v
        self.assertEqual(self.row(frame(),r=reviewer(mutate=tamper)).state,"FAILED")

    def test_replacement_and_revocation_never_cite_old_text(self):
        f=frame(close=None)
        i=f.interview
        old=i.events[2].payload
        def extend(extra):
            ps=[e.payload for e in i.events[:3]]+extra+[i.events[3].payload]
            es=tuple(_e(n,x,i.task,ROOT,ROOT) for n,x in enumerate(ps,1))
            return replace(f,interview=replace(i,through=len(es),events=es))
        dead=extend([replace(old,status="REVOKED")])
        p=proposer()
        self.assertEqual(self.row(dead,p).state,"NOT_OBSERVED")
        self.assertFalse(p.seen)
        latest="更正：基本类型交给 Integer 时常见转换是 Integer.valueOf。"
        v2=Revision("e1","a0",2,latest,digest(latest),1)
        active=extend([v2,Confirmation("e1","a0",2,v2.text_hash,"confirm-v2","CONFIRMED")])
        row=self.row(active)
        self.assertEqual([(q.delivery_ref,q.revision_ref,q.confirmation_id,q.text) for q in row.context_quotes],
                         [("e1","e4","confirm-v2",latest)])
        p=proposer(mutate=lambda v,b:dict(v,focus=[dict(v["focus"][0],ref="e2")]))
        self.assertEqual(self.row(active,p).state,"FAILED")

    def test_counterquote_requires_disjoint_precise_refutation(self):
        text="我完全没有编写这份脚本。我又声称这同一份脚本由我独立编写。"
        aid="JAVA_038-01"; f=frame(text,aid=aid,source=False)
        def spans(v,b):
            cut=text.index("。")+1
            ref=b["answers"][0]["revision_ref"]
            v["focus"]=[dict(ref=ref,start=0,end=cut,quote=text[:cut])]
            v["counter"]=dict(ref=ref,start=cut,end=len(text),quote=text[cut:])
            return v
        row=self.row(f,proposer("INCORRECT",mutate=spans),reviewer("INCORRECT"),aid)
        self.assertEqual(row.state,"INCORRECT")
        self.assertEqual(text[slice(*row.counter[1:])],"我又声称这同一份脚本由我独立编写。")
        p=proposer("INCORRECT",mutate=lambda v,b:dict(v,counter=v["focus"][0]))
        self.assertEqual(self.row(f,p,reviewer("INCORRECT"),aid).state,"FAILED")

    def test_over_budget_reply_not_released_even_when_transport_returns_normally(self):
        f=frame()
        now=iter([0,1,2,32])
        b=assess_fixture(self.archive,lambda:f,proposer(),reviewer(),clock=lambda:next(now))
        self.assertEqual((b.rows[ROOT,AID].state,b.rows[ROOT,AID].reason),("FAILED","provider_timeout"))

    def test_unsupported_or_nonfair_followup_cannot_supply_substantive_focus(self):
        f=frame(follow="未获合理机会的补充",follow_atoms=(),close=None)
        i=f.interview; last=i.events[-1]
        i=replace(i,events=(*i.events[:-1],replace(last,payload=replace(last.payload,status="NOT_GRANTED"))))
        p=proposer(pick=lambda b:b["answers"][-1])
        self.assertEqual(self.row(replace(f,interview=i),p).state,"FAILED")

    def test_separate_root_instances_are_not_merged_or_best_selected(self):
        f=frame(close=None,source=False); i=f.interview
        other="main/02"; turn2=replace(i.turns[0],root=other,turn=other,plan_ref="plan/next")
        d=Delivery((AID,),"DELIVERED",turn2.approved_prompt)
        v=Revision("e5","other-answer",1,"我尚不能解释。",digest("我尚不能解释。"))
        c=Confirmation("e5","other-answer",1,v.text_hash,"other-confirm","CONFIRMED")
        xs=tuple(_e(n,x,i.task,other,other) for n,x in enumerate((d,v,c,Window("e5","FAIR_CLOSED")),5))
        b=self.batch(replace(f,interview=replace(i,turns=(*i.turns,turn2),events=(*i.events,*xs),through=8)))
        self.assertEqual(b.status,"FIXTURE_ONLY")
        self.assertEqual({k for k in b.rows if k[1]==AID},{(ROOT,AID),(other,AID)})

    def test_duplicate_confirmation_reuses_a2_canonical_receipt(self):
        f=frame(close=None)
        i=f.interview; replay=_e(5,i.events[2].payload,i.task,ROOT,ROOT)
        i=replace(i,events=(*i.events,replay),through=5)
        out=self.batch(replace(f,interview=i))
        self.assertEqual(len(out.snapshot_digest),64)
        q,=out.rows[ROOT,AID].quotes
        self.assertEqual((q.confirmation_id,q.confirmation_ref),("confirm0","e3"))
