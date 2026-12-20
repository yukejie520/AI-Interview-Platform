"""A5 contract exercise of actual A1/A2-R1/A3/A4 using explicitly synthetic data.

Statements below are fixture answers and source cards, not candidate records or live RAG
results. Annotated verdicts test gates and wire fidelity, not semantic-model accuracy.
"""
from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest

from agent.assessment.advice_handoff import encode_fixture, inspect_fixture, production_availability
from agent.assessment.atom_evaluation import FixtureFrame, Knowledge, PROPOSE, REVIEW, RootClosure, assess_fixture
from agent.assessment.frozen_rubric import ARCHIVE_SHA256, VERSION, load_frozen_rubric
from agent.assessment.opportunity_index import (
    COMMON_C_PROMPT, Confirmation, Delivery, Event, Fixture, PathStatement, Revision, Route, Task, Turn,
    Window, replay_fixture,
)
from agent.evidence import digest
from agent.ports import Origin
import test_advice_handoff as a4
import test_atom_evaluation as a3
import test_opportunity_index as a2


DIMS = {"T", "D", "L", "R", "C"}
JAVA = {
    "JAVA_001": {1: "我把 int 赋给 Integer，典型编译调用是 Integer.valueOf。",
                 3: "valueOf 对可缓存值可返回旧包装对象，显式 new 是另一个对象。"},
    "JAVA_008": {1: "我用同一个 volatile 停止标记，让轮询线程能看到发布的写。",
                 3: "对同一 volatile 变量的后续读可承接写建立的同步关系，看到发布前的写入。"},
    "JAVA_029": {1: "先锁定慢接口和出问题的时段，再在同一个慢请求的 trace 上找耗时的段。",
                 2: "控制同一并发负载，对照快慢两条链路，数据库 span 耗时出现差异。"},
    "JAVA_038": {1: "本课设里我写压测脚本，发布由组友做。",
                 2: "目标是让测试同学十分钟以内发现查询退化，不是重构库存系统。",
                 3: "使用相同固定样本，不随机抽取，否则前后的压测数据难以比较。"},
}
WEB = {
    "WEB_001": {1: "从内往外数：内容，内边距，边框，最外面是外边距。",
                3: "设置 border-box 的 100px 包含边框和 padding，边框盒宽度保持 100px。"},
    "WEB_006": {1: "函数创建时捕获词法绑定，外层函数已经返回也仍能访问这个绑定。",
                2: "工厂返回一个计数函数，之后的每次调用累加并读取同一个私有计数。"},
    "WEB_026": {1: "我先记录未优化版本的 LCP 分布，固定手机型号与冷缓存条件。",
                5: "我计划在同条件下并排展示优化前后 LCP 样本；没有实测前不报提升。"},
    "WEB_032": {1: "无依赖的请求可一起发；查用户详情先等用户 ID 的响应成功。",
                2: "为搜索请求分配递增代次，只允许仍是当前代次的响应写回。",
                5: "详情失败时保留已拿到的列表，详情区显示单独的重试入口。"},
    "WEB_039": {1: "关于缓存多久的分歧，我负责统计请求数，同伴负责界面。",
                2: "两案按同一套输入回放，以命中率与陈旧数据出现次数比较。",
                4: "我把两案公开记录在评审页，邀请双方按相同观察指标复测。"},
}
BRANCH_COMMON = {
    2: "同一业务单号最终只能对应一条订单记录。",
    6: "我同时发出两个相同业务单号的请求，再数对应订单行并记录请求响应。",
}
BRANCH = {
    "LOCK": {
        1: "我负责 Redis 锁获取和释放，数据库表约束不是我的职责。",
        3: "写入口有多个服务实例，我要让同一业务键进入共同受控的临界区。",
        7: "获取时只允许键不存在时设置，不覆盖正在持有的键。",
        8: "每次成功获取都分配独立的持有者标识。",
        9: "校验持有者标识和删除在同一个不可分操作中完成。",
        10: "租约过期的旧持有者可能继续执行，写端需要把陈旧写拒绝掉。",
    },
    "NONLOCK": {
        1: "我没采用分布式锁；我在订单表定义业务号唯一约束。",
        3: "所有订单写到同库，我让约束在写入点生效，而不依赖应用先查。",
        11: "并发写入时由数据库唯一索引裁决，不能用应用先查再写代替。",
        12: "业务单号不可为空，重放同一请求继续用相同单号。",
        13: "遇到同业务单号的唯一冲突时按原单号读取现有订单。",
        14: "数据库里能限制订单行，不代表库外扣款也只发生一次。",
    },
    None: {},
}


def fixture_suite(rub, job, branch=None, *, nonce="A5"):
    """Two curricula, five real frozen IDs each. Only explicitly announced points are evaluated."""
    is_java = job == "java-backend"
    bank = deepcopy(JAVA if is_java else WEB)
    if is_java:
        bank["JAVA_025"] = ({**BRANCH_COMMON, **BRANCH[branch]} if branch else {6: BRANCH_COMMON[6]})
    task = Task(f"synthetic/{job}/{nonce}",f"assessment/{nonce}",job,f"sealed/{nonce}",VERSION)
    events, turns, anchors, docs, receipts = [], [], {}, [], []
    for q, answers in bank.items():
        root = f"root/{q}"
        ids = tuple(f"{q}-{i:02}" for i in sorted(answers))
        branch_entry = rub.questions[q]["activation"]["branches"][branch] if q == "JAVA_025" and branch else None
        if branch_entry:
            notice = branch_entry["prompt"]
        elif q == "JAVA_025":
            notice = COMMON_C_PROMPT
        else:
            notice = "请逐项回答："+"；".join(rub.atoms[i].fields["label"] for i in ids)+"。"

        def event(turn, data):
            n = len(events)+1
            e = Event(task,root,turn,n,1700000000+n,f"receipt/{nonce}/{n}",data)
            events.append(e)
            return e.source_reference

        if branch_entry:
            sr = event(root,PathStatement(answers[1],branch))
            event(root,Route(sr,branch,"APPROVED"))
        cids = []
        dedup = ("JAVA_001",1) if is_java else ("WEB_032",2)
        round_pairs = [(root,ids,notice," ".join(answers.values()))]
        if q == dedup[0]:
            i = f"{q}-{dedup[1]:02}"
            round_pairs.append((root+"/follow",(i,),f"请再说明{rub.atoms[i].fields['label']}。",
                                "确认： "+answers[dedup[1]]))
        for turn, atoms, prompt, text in round_pairs:
            turns.append(Turn(root,turn,q,f"plan/{nonce}/{turn}",prompt,atoms))
            delivery = event(turn,Delivery(atoms,"DELIVERED",prompt))
            th = digest(text); answer = f"answer/{nonce}/{turn}"
            event(turn,Revision(delivery,answer,1,text,th))
            cids.append(event(turn,Confirmation(delivery,answer,1,th,f"confirm/{nonce}/{turn}","CONFIRMED")))
            event(turn,Window(delivery,"FAIR_CLOSED"))
        receipts.append((root,tuple(cids)))
        for i, text in answers.items():
            aid = f"{q}-{i:02}"
            atom = rub.atoms[aid]
            needs_source = atom.fields["d"] in {"T","D"} or atom.kind=="REQUIRED_IF"
            anchors[(root,aid)] = (text,needs_source)
            if needs_source:
                # Explicit synthetic support; not scraped reference and never actual RAG.
                src = "合成知识卡｜"+atom.fields["label"]+"："+text
                docs.append(Knowledge(root,aid,f"kb/{nonce}/{aid}","synthetic@v1",f"fixture:{q}:{i}",
                                      src,digest(src),"RAG","CURRENT"))
    through = len(events)
    close = tuple(RootClosure(task,root,through,f"complete/{nonce}/{root}",c,"CONFIRMED_COMPLETE") for root,c in receipts)
    return FixtureFrame(Fixture(task,"plan/"+nonce,tuple(turns),through,tuple(events)),close,tuple(docs)), anchors


def actors(anchors, prefix):
    """Independent scripted roles. The verifier reads annotation + full context, not proposer state."""
    proposer_points, reviewer_points = deepcopy(anchors), deepcopy(anchors)

    def propose(body):
        text, needs = proposer_points[(body["root"],body["atom"])]
        # Latest end of the complete dialogue is allowed to confirm the same point, not duplicate it.
        a = next(q for q in reversed(body["answers"]) if text in q["text"])
        start = a["text"].index(text)
        return dict(state="MET",focus=[dict(ref=a["revision_ref"],start=start,end=start+len(text),quote=text)],
                    counter=None,sources=[k["reference"] for k in body["knowledge"]],knowledge_needed=needs)

    def review(body):
        text, needs = reviewer_points[(body["root"],body["atom"])]
        assert "state" not in body
        f, = body["focus"]
        picked = next(q for q in body["answers"] if q["revision_ref"]==f["ref"])
        match = picked["text"][f["start"]:f["end"]]==text and f["quote"]==text
        votes = {}
        for k in body["knowledge"]:
            if k["reference"] in body["cited_sources"]:
                votes[k["reference"]] = dict(verdict="supports_anchor" if text in k["text"] else "unknown",
                                             start=0,end=len(k["text"]),quote=k["text"])
        return dict(claim=body["claim"],finding="MET" if match else "INSUFFICIENT",
                    reviewed=[q["confirmation_ref"] for q in body["answers"]],
                    checks=dict.fromkeys(a3.CHECKS,"pass" if match else "unknown"),knowledge_needed=needs,
                    source_verdicts=votes)

    p,v=a3.Actor(PROPOSE,propose),a3.Actor(REVIEW,review)
    p.identity=f"{prefix}/proposal";v.identity=f"{prefix}/review"
    return p,v


def exercise(archive, fixture, p, v, receiver_p, receiver_v, *, receiver_fixture=None):
    # Keep the receipt source separate from the wire. The receiver owns a separately materialized frame.
    registry = {}
    wire = encode_fixture(archive,lambda:fixture,a4.RecordingTransport(p,registry),a4.RecordingTransport(v,registry))
    recipient = deepcopy(fixture if receiver_fixture is None else receiver_fixture)
    received = inspect_fixture(wire,archive,lambda:recipient,deepcopy(registry).get,receiver_p,receiver_v)
    return json.loads(wire),received,registry


def pilot(archive, job, branch=None, nonce="A5"):
    rub = load_frozen_rubric(archive,version=VERSION)
    f,ann = fixture_suite(rub,job,branch,nonce=nonce)
    return f, ann, exercise(archive,f,*actors(ann,"sender"),*actors(ann,"recipient"))


class A5JointAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive=Path(os.environ["ZHIMIAN_FROZEN_RUBRIC_ZIP"])

    def narrow(self, f=None, p=None, v=None, rp=None, rv=None):
        f = f or a3.frame()
        p = p or a3.proposer();v=v or a3.reviewer();rp=rp or a3.proposer();rv=rv or a3.reviewer()
        rp.identity="recipient/"+rp.identity;rv.identity="recipient/"+rv.identity
        return f,exercise(self.archive,f,p,v,rp,rv)

    def recheck(self, d, f, registry, p=None, v=None, read_frame=None):
        p=p or a3.proposer();v=v or a3.reviewer()
        p.identity="recipient/"+p.identity;v.identity="recipient/"+v.identity
        return inspect_fixture(a4.raw(d),self.archive,read_frame or (lambda:deepcopy(f)),
                               registry if callable(registry) else registry.get,p,v)

    def test_two_roles_five_questions_and_five_actually_reviewed_dimensions_each(self):
        rub=load_frozen_rubric(self.archive,version=VERSION)
        self.assertEqual((len(rub.questions),len(rub.atoms),len(rub.legacy_ids),len(rub.added_ids)),(10,72,68,4))
        for job,branch in (("java-backend","LOCK"),("web-frontend",None)):
            with self.subTest(job=job):
                f,ann,(wire,rx,calls)=pilot(self.archive,job,branch)
                self.assertEqual(wire["snapshot"]["rubric_digest"],ARCHIVE_SHA256)
                self.assertEqual(wire["snapshot"]["task"]["rubric_version"],VERSION)
                ix=replay_fixture(rub,f.interview)
                self.assertEqual((ix.status,len(ix.rows)),("FIXTURE_ONLY",len(wire["records"])))
                states={(r["root"],r["indicator_id"]):r for r in wire["records"] if r["state"]=="MET"}
                self.assertEqual(states.keys(),ann.keys())
                self.assertEqual({r["dimension"] for r in states.values()},DIMS)
                self.assertEqual(len({r["question_id"] for r in states.values()}),5)
                self.assertEqual((wire["status"],rx.status,rx.checked_records),("FIXTURE_ONLY","FIXTURE_ONLY",len(ix.rows)))
                self.assertEqual(len(calls),2*len(states))
                for r in states.values():
                    self.assertEqual(r["opportunity"]["status"],"OPPORTUNITY")
                    self.assertEqual(r["review"]["verdict"],"supported")
                    self.assertTrue(r["full_quotes"] and r["opportunity"]["active_answers"])
                    self.assertNotEqual(r["review"]["proposal"]["call_id"],r["review"]["verification"]["call_id"])

    def test_java_two_exclusive_branches_and_unconfirmed_scope(self):
        active=None
        for path in ("LOCK","NONLOCK"):
            f,ann,(wire,rx,_)=pilot(self.archive,"java-backend",path)
            self.assertEqual(rx.status,"FIXTURE_ONLY")
            rows={a["indicator_id"]:a for a in wire["records"] if a["question_id"]=="JAVA_025"}
            target=range(7,11) if path=="LOCK" else range(11,15)
            inactive=range(11,15) if path=="LOCK" else range(7,11)
            self.assertEqual({rows[f"JAVA_025-{i:02}"]["state"] for i in target},{"MET"})
            self.assertEqual({rows[f"JAVA_025-{i:02}"]["state"] for i in inactive},{"NOT_APPLICABLE"})
            self.assertTrue(all(rows[f"JAVA_025-{i:02}"]["branch"]["path"]==path for i in target))
            self.assertTrue(all(rows[f"JAVA_025-{i:02}"]["state"]=="NOT_APPLICABLE" for i in (4,5)))
            active=f
        f,ann,(wire,rx,_)=pilot(self.archive,"java-backend")
        self.assertEqual(rx.status,"FIXTURE_ONLY")
        rows=[a for a in wire["records"] if a["question_id"]=="JAVA_025"]
        self.assertTrue(all(a["branch"] is None for a in rows))
        self.assertEqual([a["indicator_id"] for a in rows if a["state"]=="MET"],["JAVA_025-06"])
        self.assertTrue(all(a["state"]=="NOT_OBSERVED" and a["review"] is None
                            for a in rows if a["dimension"]=="R" and a["kind"]!="RETIRED_ALIAS"))
        route=next(e for e in active.interview.events if isinstance(e.payload,Route))
        bad=replace(route,payload=replace(route.payload,confirmed_path="LOCK")) # NONLOCK source statement.
        evs=tuple(bad if e is route else e for e in active.interview.events)
        bad_frame=replace(active,interview=replace(active.interview,events=evs))
        f,(d,rx,_)=self.narrow(bad_frame)
        self.assertEqual((d["status"],rx.status,d["records"]),("FAILED","FAILED",[]))

    def test_main_followup_duplicate_yields_single_advice_and_latest_focus(self):
        for job, aid in (("java-backend","JAVA_001-01"),("web-frontend","WEB_032-02")):
            f,ann,(wire,rx,reg)=pilot(self.archive,job,"LOCK" if job=="java-backend" else None)
            row,= [r for r in wire["records"] if r["indicator_id"]==aid]
            self.assertEqual(row["state"],"MET")
            self.assertEqual(len(row["opportunity"]["active_answers"]),2)
            self.assertEqual(len(row["context_anchors"]),2)
            self.assertEqual(len(row["focus"]),1)
            self.assertTrue(row["full_quotes"][0]["turn"].endswith("/follow"))
            self.assertEqual({k.method for k in reg if k.indicator_id==aid},{PROPOSE,REVIEW})
            self.assertEqual(sum(k.indicator_id==aid for k in reg),2)
            self.assertEqual(rx.status,"FIXTURE_ONLY")

    def test_quote_edit_with_recomputed_local_hash_rejected_on_originals(self):
        f,(wire,rx,reg)=self.narrow()
        a=a4.focus_record(wire);q=a["full_quotes"][0]
        q["text"]+=" 候选人未确认的追加内容。";q["end"]=len(q["text"]);q["text_hash"]=digest(q["text"])
        a["context_anchors"][0].update(end=q["end"],text_hash=q["text_hash"])
        a["opportunity"]["active_answers"][0]["answer_text_hash"]=q["text_hash"]
        self.assertEqual(self.recheck(wire,f,reg).reason,"evidence_or_judgement_mismatch")

    def test_source_replacement_with_recomputed_hash_never_overrides_source(self):
        f,(wire,rx,reg)=self.narrow()
        src=a4.focus_record(wire)["sources"][0]
        src.update(excerpt="来源不支持该说法。", locator="fixture:replaced:version",version="docs@new")
        src["end"]=len(src["excerpt"]);src["text_hash"]=digest(src["excerpt"])
        self.assertEqual(self.recheck(wire,f,reg).reason,"evidence_or_judgement_mismatch")
        f2=replace(f,knowledge=())
        d2=self.narrow(f2)[1][0]
        self.assertEqual(a4.focus_record(d2)["state"],"INSUFFICIENT")
        self.assertNotEqual(a4.focus_record(d2)["state"],"INCORRECT")

    def test_replay_review_and_cross_task_mixing_fail_at_recipient(self):
        f,ann,(left,rx,left_reg)=pilot(self.archive,"web-frontend",nonce="first")
        g,bnn,(right,ry,right_reg)=pilot(self.archive,"web-frontend",nonce="second")
        self.assertEqual((rx.status,ry.status),("FIXTURE_ONLY","FIXTURE_ONLY"))
        self.assertEqual(self.recheck(left,g,{**left_reg,**right_reg},*actors(bnn,"third")).reason,"scope_or_snapshot_mismatch")
        lp=next(r for r in left["records"] if r["state"]=="MET")
        rp=next(r for r in right["records"] if r["indicator_id"]==lp["indicator_id"])
        rp["review"]=deepcopy(lp["review"])
        self.assertEqual(self.recheck(right,g,{**left_reg,**right_reg},*actors(bnn,"third")).reason,
                         "missing_or_nonindependent_registered_call")
        f,(d,_,reg)=self.narrow()
        r=a4.focus_record(d)["review"]
        r["verification"]=deepcopy(r["proposal"])
        self.assertEqual(self.recheck(d,f,reg).reason,"duplicate_registered_call")

    def test_not_observed_insufficient_omitted_and_failed_stay_distinct(self):
        for state,f in (
            ("NOT_OBSERVED",a3.frame(confirmed=False,close=None)),
            ("NOT_OBSERVED",a3.frame(fair="NOT_GRANTED",close=None)),
            ("INSUFFICIENT",a3.frame(None,fair="UNRESOLVED",confirmed=False,close=None)),
            ("INSUFFICIENT",a3.frame(source=False)),
        ):
            with self.subTest(state=state,fair=f.interview.events[-1].payload.status):
                _,(d,rx,_)=self.narrow(f)
                r=a4.focus_record(d)
                self.assertEqual((d["status"],r["state"],rx.status),("FIXTURE_ONLY",state,"FIXTURE_ONLY"))
                self.assertIsNone(r["review"])
        f=a3.frame("这次只说明拆箱的行为。",follow="补充：也没说明装箱入口。",follow_atoms=())
        _,(wire,rx,_)=self.narrow(f,a3.proposer("OMITTED"),a3.reviewer("OMITTED"),
                                    a3.proposer("OMITTED"),a3.reviewer("OMITTED"))
        r=a4.focus_record(wire)
        self.assertEqual((r["state"],r["reason"],rx.status),("OMITTED","explicit_requirement_not_addressed","FIXTURE_ONLY"))
        self.assertFalse(r["full_quotes"] or r["sources"])
        self.assertEqual(len(r["context_anchors"]),2)
        f=replace(f,closures=())
        _,(wire,rx,_)=self.narrow(f,a3.proposer("OMITTED"),a3.reviewer("OMITTED"),
                                    a3.proposer("OMITTED"),a3.reviewer("OMITTED"))
        self.assertEqual(a4.focus_record(wire)["state"],"INSUFFICIENT")
        bad=replace(f,interview=replace(f.interview,through=f.interview.through+1))
        _,(wire,rx,_)=self.narrow(bad)
        self.assertEqual((wire["status"],rx.status,wire["records"]),("FAILED","FAILED",[]))

    def test_timeout_and_illegal_verifier_reply_create_no_admitted_trace(self):
        def timeout():
            def late(_): raise TimeoutError()
            return a3.Actor(REVIEW,late)
        def garbled():
            return a3.reviewer(mutate=lambda *_:'{"finding":"MET","finding":"MET"}')
        for factory,reason in ((timeout,"provider_timeout"),(garbled,"invalid_provider_json")):
            with self.subTest(reason=reason):
                f,(wire,rx,reg)=self.narrow(v=factory(),rv=factory())
                rec=a4.focus_record(wire)
                self.assertEqual((wire["status"],rec["state"],rec["reason"],rx.status),
                                 ("FIXTURE_ONLY","FAILED",reason,"FIXTURE_ONLY"))
                self.assertIsNone(rec["review"])
                self.assertFalse(rec["full_quotes"])
                self.assertEqual(self.recheck(wire,f,reg).status,"FAILED") # Receiver now has a different observation.

    def test_changed_version_or_snapshot_is_never_recovered_from_wire(self):
        f,(wire,rx,reg)=self.narrow()
        changed=replace(f.interview.task,rubric_version="1.2")
        bad=replace(f,interview=replace(f.interview,task=changed,
                    events=tuple(replace(x,task=changed) for x in f.interview.events)),
                    closures=tuple(replace(c,task=changed) for c in f.closures))
        self.assertEqual(self.recheck(wire,bad,reg).reason,"receiver_source_unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)/"wrong-digest.zip"
            archive.write_bytes(self.archive.read_bytes()+b"amended")
            d=json.loads(encode_fixture(archive,lambda:f,a3.proposer(),a3.reviewer()))
            self.assertEqual((d["status"],d["records"]),("FAILED",[]))
        view=[f]
        def drift(key):
            view[0]=replace(f,knowledge=())
            return reg[key]
        self.assertEqual(self.recheck(wire,f,drift,read_frame=lambda:view[0]).reason,"snapshot_changed")
        self.assertEqual(self.recheck(wire,f,lambda _key:None).status,"FAILED")
        self.assertEqual(self.recheck(wire,f,reg,v=a3.reviewer("PARTIAL")).status,"FAILED")

    def test_diagnostic_origin_and_invalid_wire_fields_never_upgrade(self):
        port=a2.ExistingPortBoundary();port.setUp()
        port.read.origin=Origin.SERVICE
        port.read.read_context.return_value=replace(port.ctx,origin=Origin.SERVICE)
        blocked=json.loads(production_availability(replace(port.ports,origin=Origin.SERVICE),port.req))
        self.assertEqual((blocked["status"],blocked["records"],blocked["snapshot"]),("BLOCKED",[],None))
        self.assertFalse(port.unused.mock_calls)
        f,(wire,_,reg)=self.narrow()
        self.assertEqual(self.recheck(blocked,f,reg).status,"BLOCKED")
        for status in ("BLOCKED","FAILED","SERVICE","READY"):
            edited=dict(wire,status=status)
            self.assertEqual(self.recheck(edited,f,reg).status,"FAILED")
        self.assertEqual(self.recheck(dict(blocked,status="FIXTURE_ONLY"),f,reg).status,"FAILED")
        for key in ("total_score","denominator","weighted_score","score","publish","api_contract"):
            d=deepcopy(wire);a4.focus_record(d)[key]=1
            self.assertEqual(self.recheck(d,f,reg).status,"FAILED")
        frame,ann=fixture_suite(load_frozen_rubric(self.archive,version=VERSION),"web-frontend")
        # Direct A3 runtime is exercised in addition to the A4 entries.
        p,v=actors(ann,"direct")
        r=assess_fixture(self.archive,lambda:frame,p,v)
        self.assertEqual(r.status,"FIXTURE_ONLY")
        self.assertFalse(hasattr(r,"score") or hasattr(r,"publish"))

    def test_explicit_supported_incorrect_is_distinct_from_disagreement(self):
        f=a3.frame("自动装箱每一次都会创建一个新的 Integer 对象。")
        for state, reviewer_state, expected in (
            ("INCORRECT","INCORRECT","INCORRECT"),("MET","INCORRECT","INSUFFICIENT"),
        ):
            _,(wire,rx,_)=self.narrow(f,a3.proposer(state),a3.reviewer(reviewer_state),
                                        a3.proposer(state),a3.reviewer(reviewer_state))
            rec=a4.focus_record(wire)
            self.assertEqual((rec["state"],rx.status),(expected,"FIXTURE_ONLY"))
            self.assertEqual(bool(rec["full_quotes"]),expected=="INCORRECT")
            self.assertEqual(len(rec["sources"]),int(expected=="INCORRECT"))

    def test_confirmed_answer_revision_changed_between_producer_and_recipient(self):
        f,(old,_,registry)=self.narrow(a3.frame(close=None))
        i=f.interview; first=i.events[1].payload
        text="更正：Integer 的自动装箱将 int 交给 valueOf。"
        second=Revision(first.delivery_id,first.answer_id,2,text,digest(text),1)
        conf=Confirmation(first.delivery_id,first.answer_id,2,second.text_hash,"confirmed-new","CONFIRMED")
        expanded=(*i.events[:3],a3._e(4,second,i.task,a3.ROOT,a3.ROOT),
                  a3._e(5,conf,i.task,a3.ROOT,a3.ROOT),replace(i.events[-1],seq=6,source_reference="e6"))
        current=replace(f,interview=replace(i,events=expanded,through=6))
        self.assertEqual(self.recheck(old,current,registry).reason,"scope_or_snapshot_mismatch")
        _,(new,rx,_)=self.narrow(current)
        q,=a4.focus_record(new)["full_quotes"]
        self.assertEqual((rx.status,q["version"],q["confirmation_id"],q["text"]),
                         ("FIXTURE_ONLY",2,"confirmed-new",text))
        self.assertNotIn(a3.DEFAULT,a4.raw(new).decode())
