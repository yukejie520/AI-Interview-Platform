"""A4 handoff acceptance. Every participant, receipt and source below is synthetic."""
from copy import deepcopy
from dataclasses import replace
import json
import os
import unittest

from agent.assessment.advice_handoff import (
    Exchange, Lookup, MAX_BYTES, encode_fixture, inspect_fixture, production_availability,
)
from agent.assessment.atom_evaluation import PROPOSE, REVIEW
from agent.assessment.frozen_rubric import VERSION, load_frozen_rubric
from agent.assessment.opportunity_index import Fixture, PathStatement, Route, Task
from agent.evidence import digest
from agent.ports import Origin
import test_atom_evaluation as prior
import test_opportunity_index as a2


def raw(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf8")


def focus_record(wire):
    return next(a for a in wire["records"] if a["indicator_id"] == prior.AID)


class RecordingTransport:
    """Independent fixture registry receives transport observations, not HTTP/DTO self-reports."""
    origin = Origin.TEST_DOUBLE

    def __init__(self, actor, read_only_registry):
        self.identity = actor.identity
        self.actor = actor
        self.records = read_only_registry

    def __call__(self, call):
        reply = self.actor(call)
        b = json.loads(call.body)
        ref = Lookup(Task(**b["scope"]), b["snapshot_digest"], b["root"], b["atom"], call.method, call.call_id)
        self.records[ref] = Exchange(self.identity, call, reply)
        return reply


class A4Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = os.environ["ZHIMIAN_FROZEN_RUBRIC_ZIP"]

    def producer(self, frame=None, p=None, r=None):
        f = prior.frame() if frame is None else frame
        records = {}
        proposal = RecordingTransport(p or prior.proposer(), records)
        review = RecordingTransport(r or prior.reviewer(), records)
        sent = encode_fixture(self.archive, lambda: f, proposal, review)
        return sent, records, f

    def receiver(self, wire, registry, f, p=None, r=None, *, read_frame=None):
        p, r = p or prior.proposer(), r or prior.reviewer()
        p.identity = "peer/" + p.identity
        r.identity = "peer/" + r.identity
        return inspect_fixture(wire if type(wire) is bytes else raw(wire), self.archive,
                               read_frame or (lambda: f), registry if callable(registry) else registry.get, p, r)

    def test_actual_round_trip_both_roles_no_credential_or_raw_provider_payload(self):
        for f in (prior.frame(), prior.frame("从内到外：内容、内边距、边框、外边距。", aid="WEB_001-01")):
            with self.subTest(role=f.interview.task.job_id):
                sent, registry, f = self.producer(f)
                d = json.loads(sent)
                self.assertEqual(d["status"], "FIXTURE_ONLY")
                self.assertEqual(d["snapshot"]["task"]["rubric_version"], VERSION)
                self.assertEqual(d["snapshot"]["task"]["job_id"], f.interview.task.job_id)
                self.assertEqual(d["snapshot"]["offset_unit"], "unicode_code_point")
                x = next(q for q in d["records"] if q["state"] == "MET")
                self.assertEqual(x["question_id"], f.interview.turns[0].question_id)
                self.assertEqual(x["opportunity"]["status"], "OPPORTUNITY")
                self.assertEqual(x["full_quotes"][0]["text"], f.interview.events[1].payload.text)
                self.assertTrue(x["sources"][0]["text_hash"])
                self.assertNotEqual(x["review"]["proposal"]["call_id"], x["review"]["verification"]["call_id"])
                self.assertFalse(any(k in sent for k in (b'"score"',b'"publish"',b'"system_text"',b'"rationale"',b'"authority"')))
                out = self.receiver(sent, registry, f)
                self.assertEqual((out.status,out.checked_records),("FIXTURE_ONLY",len(d["records"])))
                self.assertFalse(hasattr(out, "records"))

    def test_supported_partial_and_incorrect_carry_peer_recheck_and_evidence(self):
        for state,text in [("PARTIAL","我知道装箱是基本类型到包装对象，不确定入口。"),
                           ("INCORRECT","自动装箱每次都会 new 一个新的 Integer。")]:
            f=prior.frame(text)
            sent,g,f=self.producer(f,prior.proposer(state),prior.reviewer(state))
            s=focus_record(json.loads(sent))
            self.assertEqual(s["state"],state)
            self.assertEqual((s["review"]["verdict"],s["full_quotes"][0]["end"]),("supported",len(text)))
            self.assertEqual(self.receiver(sent,g,f,prior.proposer(state),prior.reviewer(state)).status,"FIXTURE_ONLY")

    def test_omission_context_locators_no_fabricated_quotation_or_overcollection(self):
        f=prior.frame("我只谈了包装对象占用空间。",follow="补充：其他符号略过。",follow_atoms=())
        sent,g,f=self.producer(f,prior.proposer("OMITTED"),prior.reviewer("OMITTED"))
        x=focus_record(json.loads(sent))
        self.assertEqual(x["state"],"OMITTED")
        self.assertIn("whole-root-receipt",x["review_references"])
        self.assertEqual(len(x["context_anchors"]),2)
        self.assertFalse(x["full_quotes"] or x["focus"] or x["sources"])
        self.assertNotIn("补充：其他符号略过。".encode(),sent)
        self.assertEqual(self.receiver(sent,g,f,prior.proposer("OMITTED"),prior.reviewer("OMITTED")).status,"FIXTURE_ONLY")

    def test_full_quote_and_focus_use_original_code_points(self):
        s = "前🙂e\u0301\r\n我把 int 转成 Integer 调用 valueOf，不是 new。"
        def narrow(payload, body):
            q=body["answers"][0]; start=s.index("valueOf")
            return dict(payload, focus=[dict(ref=q["revision_ref"],start=start,end=start+7,quote="valueOf")])
        p=lambda:prior.proposer(mutate=narrow)
        sent,g,f=self.producer(prior.frame(s),p())
        d=json.loads(sent);x=focus_record(d);q=x["full_quotes"][0];sub=x["focus"][0]
        self.assertEqual(q["text"][sub["start"]:sub["end"]],"valueOf")
        self.assertEqual(q["text_hash"],digest(s))
        self.assertEqual(self.receiver(sent,g,f,p()).status,"FIXTURE_ONLY")
        sub["start"]+=1;sub["end"]+=1 # Typical incorrect UTF-16-style offset.
        self.assertEqual(self.receiver(d,g,f).status,"FAILED")

    def test_unsupported_question_and_noneligible_atoms_never_create_opportunity(self):
        f=prior.frame(source=False); i=f.interview
        t=replace(i.turns[0],question_id="JAVA_099",announced_atoms=())
        d=replace(i.events[0],payload=replace(i.events[0].payload,indicator_ids=()))
        f=replace(f,interview=replace(i,turns=(t,),events=(d,*i.events[1:])))
        wire,g,f=self.producer(f)
        self.assertEqual(json.loads(wire)["unsupported_roots"],[prior.ROOT])
        self.assertEqual(self.receiver(wire,g,f).checked_records,0)
        forged=json.loads(wire);forged["unsupported_roots"]=[]
        self.assertEqual(self.receiver(forged,g,f).status,"FAILED")

    def test_nonadmission_statuses_are_not_promoted(self):
        samples = [(prior.frame(fair="UNRESOLVED",close=None),"INSUFFICIENT"),
                   (prior.frame(confirmed=False,close=None),"NOT_OBSERVED"),
                   (prior.frame(source=False),"INSUFFICIENT")]
        for f, state in samples:
            sent,g,f=self.producer(f)
            r=focus_record(json.loads(sent))
            self.assertEqual(r["state"],state)
            self.assertIsNone(r["review"])
            self.assertEqual(self.receiver(sent,g,f).status,"FIXTURE_ONLY")
        p=prior.proposer()
        p.transport=lambda *_: (_ for _ in ()).throw(TimeoutError())
        sent,g,f=self.producer(p=p)
        self.assertEqual(focus_record(json.loads(sent))["state"],"FAILED")

    def test_diagnostics_no_production_egress_even_with_service_origin(self):
        a=a2.ExistingPortBoundary();a.setUp()
        a.read.origin=Origin.SERVICE
        a.read.read_context.return_value=replace(a.ctx,origin=Origin.SERVICE)
        wire=production_availability(replace(a.ports,origin=Origin.SERVICE),a.req)
        d=json.loads(wire)
        self.assertEqual((d["status"],d["records"],d["snapshot"]),("BLOCKED",[],None))
        self.assertFalse(a.unused.mock_calls)
        def fail(*_): self.fail("diagnostics must not read a fixture or transcript")
        self.assertEqual(inspect_fixture(wire,self.archive,fail,fail,None,None).status,"BLOCKED")
        d["records"]=[{}]
        self.assertEqual(inspect_fixture(raw(d),self.archive,fail,fail,None,None).status,"FAILED")
        w=json.loads(production_availability(None,None))
        self.assertEqual((w["status"],w["records"]),("FAILED",[]))
        w["status"]="SERVICE"
        self.assertEqual(inspect_fixture(raw(w),self.archive,fail,fail,None,None).status,"FAILED")

    def test_closed_json_syntax_limits_and_forged_authority_fields(self):
        sent,reg,f=self.producer()
        for wire in (sent.decode(),b'[]',b'\xff',b'{"schema":NaN}',b'{"schema":0,'+sent[1:],
                     b'['*(MAX_BYTES+1),b'['*50+b']'*50):
            self.assertEqual(self.receiver(wire,reg,f).status,"FAILED")
        for forbidden in ("score","total_score","weight","denominator","publish","production","source_authority"):
            d=json.loads(sent); focus_record(d)[forbidden]=0
            self.assertEqual(self.receiver(d,reg,f).status,"FAILED")
        d=json.loads(sent);d["schema"]="future-or-formal";self.assertEqual(self.receiver(d,reg,f).status,"FAILED")

    def test_full_record_set_requires_exact_order_scope_and_rubric(self):
        sent,g,f=self.producer()
        for attr in ("task_id","job_id","interview_id","snapshot","rubric_version"):
            j=json.loads(sent);j["snapshot"]["task"][attr]="another"
            self.assertEqual(self.receiver(j,g,f).status,"FAILED")
        for attr in ("rubric_digest","digest","through","plan_reference","offset_unit"):
            j=json.loads(sent);j["snapshot"][attr]="wrong"
            self.assertEqual(self.receiver(j,g,f).status,"FAILED")
        for edit in (lambda xs:xs[:-1], lambda xs:xs+xs[:1], lambda xs:xs[::-1]):
            j=json.loads(sent);j["records"]=edit(j["records"])
            self.assertEqual(self.receiver(j,g,f).status,"FAILED")

    def test_fresh_peer_reads_same_authority_by_task_not_payload(self):
        sent,g,f=self.producer()
        i=f.interview
        t=replace(i.task,interview_id="totally-different")
        f2=replace(f,interview=replace(i,task=t,events=tuple(replace(e,task=t) for e in i.events)),
                   closures=tuple(replace(c,task=t) for c in f.closures))
        self.assertEqual(self.receiver(sent,g,f2).reason,"scope_or_snapshot_mismatch")
        self.assertEqual(self.receiver(sent,g,f,p=prior.proposer("PARTIAL"),r=prior.reviewer("PARTIAL")).status,"FAILED")
        self.assertEqual(self.receiver(sent,{},f).reason,"missing_or_nonindependent_registered_call")

    def test_recomputed_answer_and_source_digests_do_not_replace_originals(self):
        sent,g,f=self.producer();d=json.loads(sent)
        rec=focus_record(d);q=rec["full_quotes"][0];q["text"]+="添加自述。"
        q["end"]=len(q["text"]);q["text_hash"]=digest(q["text"])
        rec["opportunity"]["active_answers"][0]["answer_text_hash"]=q["text_hash"]
        rec["context_anchors"][0]["text_hash"]=q["text_hash"];rec["context_anchors"][0]["end"]=q["end"]
        self.assertEqual(self.receiver(d,g,f).reason,"evidence_or_judgement_mismatch")
        d["snapshot"]["digest"]=digest(raw(rec).decode())
        self.assertEqual(self.receiver(d,g,f).reason,"scope_or_snapshot_mismatch")
        for field,value in (("version","latest"),("locator","other-source"),("text_hash","0"*64),
                            ("reference","copied"),("excerpt","改写的资料"),("start",False)):
            j=json.loads(sent);q=focus_record(j)["sources"][0];q[field]=value
            if field=="excerpt":q["text_hash"]=digest(value);q["end"]=len(value)
            self.assertEqual(self.receiver(j,g,f).reason,"evidence_or_judgement_mismatch")

    def test_revision_confirmation_delivery_and_opportunity_are_not_interchangeable(self):
        sent,g,f=self.producer()
        for field in ("confirmation_ref","confirmation_id","revision_ref","delivery_ref","answer_id","version"):
            j=json.loads(sent);focus_record(j)["full_quotes"][0][field]="spoof"
            self.assertEqual(self.receiver(j,g,f).status,"FAILED")
        j=json.loads(sent);focus_record(j)["opportunity"]["references"]=[]
        self.assertEqual(self.receiver(j,g,f).status,"FAILED")

    def test_trace_digest_or_replayed_call_claims_not_accepted(self):
        sent,g,f=self.producer()
        for attr in ("call_id","method","template", "response_digest","input_binding","checked_at"):
            j=json.loads(sent);focus_record(j)["review"]["verification"][attr]="5"*32
            self.assertEqual(self.receiver(j,g,f).status,"FAILED")
        j=json.loads(sent);r=focus_record(j)["review"];r["verification"]=deepcopy(r["proposal"])
        self.assertEqual(self.receiver(j,g,f).reason,"duplicate_registered_call")
        j=json.loads(sent);focus_record(j)["review"]["claim_digest"]="0"*64
        self.assertEqual(self.receiver(j,g,f).reason,"claim_binding_mismatch")

    def test_even_locally_recomputed_trace_cannot_override_peer_recheck(self):
        sent,g,f=self.producer()
        g=dict(g)
        x=json.loads(sent);stamp=focus_record(x)["review"]["verification"]
        key=next(k for k in g if k.method==REVIEW);r=g[key]
        body=json.loads(r.reply.raw);body["checks"]["polarity"]="unknown"
        forged=raw(body).decode()
        g[key]=replace(r,reply=replace(r.reply,raw=forged))
        stamp["response_digest"]=digest(forged)
        self.assertEqual(self.receiver(x,g,f).reason,"independent_recheck_mismatch")

    def test_registry_rejects_wrong_scope_identity_or_origin(self):
        sent,g,f=self.producer()
        def substitute(change):
            return lambda key: change(g[key]) if key.method == REVIEW else g[key]
        for edit in (lambda x:replace(x,identity="fixture/"+PROPOSE),
                     lambda x:replace(x,identity="peer/fixture/"+REVIEW),
                     lambda x:replace(x,reply=replace(x.reply,origin=Origin.SERVICE)),
                     lambda x:replace(x,call=replace(x.call,call_id="different-stream"))):
            self.assertEqual(self.receiver(sent,substitute(edit),f).status,"FAILED")

    def test_receiver_detects_snapshot_change_during_registration_lookup(self):
        sent,g,f=self.producer()
        current=[f]
        def read(key):
            current[0]=replace(f,knowledge=())
            return g[key]
        out=self.receiver(sent,read,f,read_frame=lambda:current[0])
        self.assertEqual((out.status,out.reason),("FAILED","snapshot_changed"))

    def test_real_fixture_branch_and_tampered_branch_receipt(self):
        rubrique=load_frozen_rubric(self.archive,version=VERSION)
        menu=rubrique.questions["JAVA_025"]["activation"]
        for branch in ("LOCK","NONLOCK"):
            r=prior.ROOT;f=prior.frame(aid="JAVA_025-06",source=False)
            p=menu["branches"][branch]
            atoms=tuple(menu["common"])+tuple(p["ids"])
            tr=replace(f.interview.turns[0],approved_prompt=p["prompt"],announced_atoms=atoms)
            a="我用并发同键请求验证；记录请求和响应。"
            rev=prior.Revision("e3","a",1,a,digest(a))
            payloads=(PathStatement(branch,branch),Route("e1",branch,"APPROVED"),prior.Delivery(atoms,"DELIVERED",p["prompt"]),
                      rev,prior.Confirmation("e3","a",1,rev.text_hash,"c","CONFIRMED"),prior.Window("e3","FAIR_CLOSED"))
            evs=tuple(prior._e(n,x,f.interview.task,r,r) for n,x in enumerate(payloads,1))
            f=prior.FixtureFrame(Fixture(f.interview.task,"plan",(tr,),6,evs))
            sent,g,f=self.producer(f)
            j=json.loads(sent)
            self.assertEqual(self.receiver(j,g,f).status,"FIXTURE_ONLY")
            inactive=menu["branches"]["NONLOCK" if branch=="LOCK" else "LOCK"]["ids"][0]
            self.assertEqual(next(x for x in j["records"] if x["indicator_id"]==inactive)["state"],"NOT_APPLICABLE")
            j["records"][0]["branch"]["path"]=("NONLOCK" if branch=="LOCK" else "LOCK")
            self.assertEqual(self.receiver(j,g,f).status,"FAILED")

    def test_producer_detects_changed_snapshot_on_final_export(self):
        f=prior.frame(); frames=iter([f]*4+[replace(f,knowledge=())])
        wire=json.loads(encode_fixture(self.archive,lambda:next(frames),prior.proposer(),prior.reviewer()))
        self.assertEqual((wire["status"],wire["reason"],wire["records"]),("FAILED","snapshot_changed",[]))

    def test_unknown_verifier_vote_round_trip_is_not_admitted(self):
        def veto(value, body):
            value["checks"]["equivalents"]="unknown"
            return value
        sent,g,f=self.producer(r=prior.reviewer(mutate=veto))
        x=focus_record(json.loads(sent))
        self.assertEqual((x["state"],x["review"]["verdict"]),("INSUFFICIENT","insufficient"))
        self.assertFalse(x["full_quotes"] or x["focus"] or x["sources"])
        self.assertEqual(self.receiver(sent,g,f,r=prior.reviewer(mutate=veto)).status,"FIXTURE_ONLY")
        self.assertEqual(self.receiver(sent,g,f).status,"FAILED")

    def test_complex_synthetic_snapshot_diagnostics_do_not_leak_candidate_text(self):
        f=prior.frame()
        original=f.interview.events[1]
        dishonest=replace(original,payload=replace(original.payload,text_hash="0"*64))
        f=replace(f,interview=replace(f.interview,events=(f.interview.events[0],dishonest,*f.interview.events[2:])))
        raw_wire,_,_=self.producer(f)
        sent=json.loads(raw_wire)
        self.assertEqual((sent["status"],sent["records"],sent["snapshot"]),("FAILED",[],None))
        self.assertNotIn(prior.DEFAULT.encode(),raw_wire)
