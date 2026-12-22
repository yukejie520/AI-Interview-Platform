"""A07-B 手动入口。注入获批的 Agent、合成场景和任务，返回可 JSON 序列化的脱敏记录。
不读取环境或密钥，不自动发现提供方，不调用提交入口。一个样本一次运行。
"""

import json
from dataclasses import replace
from hashlib import sha256

from agent.decision import _check_fields, SchemaError
from agent.guard import ReviewFailure
from agent.llm_adapter import _parse, _InvalidJSON
from agent.ports import AgentPorts, Origin, PortError
from agent.semantic_verifier import IndependentVerifier, _constrain


def run_case(case, agent, snapshot, task, *, model_version, **options):
    """调用方提供合成会话及真实版本（未知填 None）。保留调用 ID，禁止写入用户文本。"""
    verifier = agent.verifier
    if type(verifier) is not IndependentVerifier or verifier.origin != agent.adapter.ports.origin:
        raise ValueError("independent_verifier_required")
    if (snapshot.job_id != case["job"] or snapshot.state.current.text != case["question"]
            or task.answer is None or task.answer.final_text != case["answer"]
            or options["plan"].categories[snapshot.state.current.main_index] != case["category"]):
        raise ValueError("case_input_mismatch")

    calls = []
    result = {"id": case["id"], "job": case["job"], "category": case["category"],
              "inputSource": "synthetic", "origin": agent.adapter.ports.origin.value,
              "calls": calls, "observedVerdict": None, "policyVerdict": None, "sameProposal": False}

    class ObservedVerifier(IndependentVerifier):
        def _evaluate(self, claim):
            try:
                verdict, trace = super()._evaluate(claim)
            except ReviewFailure as exc:
                if calls and calls[-1]["purpose"] == "verification":
                    calls[-1]["error"] = exc.code.value
                    calls[-1]["parseFailed"] = isinstance(exc.__context__, _InvalidJSON)
                raise
            result["observedVerdict"] = verdict.value
            result["policyVerdict"] = _constrain(verdict, claim, self.require_knowledge).value
            calls[-1].update(valid=True, output={"assessment": verdict.value})
            return verdict, trace

    def observe(adapter):
        ports = adapter.ports

        class ObservedPorts(AgentPorts):
            def generate(self, request):
                version = (model_version.get(request.purpose)
                           if isinstance(model_version, dict) else model_version)
                row = dict(callId=request.call.call_id, purpose=request.purpose,
                           template=request.template_version, model=None, version=version,
                           origin=ports.origin.value, parseFailed=False,
                           elapsedMs=None, inputTokens=None, outputTokens=None,
                           output=None, valid=False, error=None)
                calls.append(row)
                try:
                    response = ports.generate(request)
                except Exception as error:
                    row["error"] = error.code.value if isinstance(error, PortError) else "provider_error"
                    raise
                row.update(model=response.model_id, elapsedMs=response.elapsed_ms,
                           inputTokens=response.input_tokens, outputTokens=response.output_tokens)
                if request.purpose == "decision":
                    try:
                        data = _parse(response.raw_text, adapter.max_response_chars, adapter.max_depth)
                        allowed = json.loads(request.input_text)["task"]["allowedActions"]
                        _check_fields(data, "follow_up" in allowed)
                    except (ValueError, SchemaError) as exc:
                        row["parseFailed"] = isinstance(exc, _InvalidJSON)
                        row["error"] = "invalid_structure"
                    else:
                        text = data["proposedText"]
                        result["sameProposal"] = text == case["proposal"]
                        row.update(valid=True, output={
                            "action": data["suggestedAction"], "refs": len(data["knowledgeRefs"]),
                            "proposalSha256": sha256(text.encode()).hexdigest(),
                        })
                return response

        return replace(adapter, ports=ObservedPorts(
            origin=ports.origin, context=ports.context, llm=ports.llm,
            questions=ports.questions, knowledge=ports.knowledge))

    monitored = ObservedVerifier(observe(verifier.adapter), verifier.budget, verifier.timeout_ms,
                                 verifier.require_knowledge)
    outcome = replace(agent, adapter=observe(agent.adapter), verifier=monitored).run(
        snapshot, task, **options)
    check = outcome.verification
    actual = outcome.decision.value if outcome.decision else None
    expected = case["expected"]
    differences = []
    if expected is not None:
        if not result["sameProposal"]:
            differences.append("different_proposal_needs_review")
        elif result["observedVerdict"] != expected:
            differences.append("assessment_mismatch")
        if (expected == "supported") != (actual == "follow_up"):
            differences.append("action_mismatch")
    elif case["reject"] not in (outcome.reason, outcome.fallback) or actual == "follow_up":
        differences.append("rejection_mismatch")
    result.update(quarantined=(verifier.origin is Origin.SERVICE
                               and result["policyVerdict"] == "supported"),
                  reviewCallId=check.trace.call_id if check and check.trace else None,
                  status=check.status if check else None,
                  verdict=check.verdict.value if check and check.verdict else None,
                  action=actual, reason=outcome.reason, fallback=outcome.fallback,
                  retrievalStatus=outcome.retrieval_status,
                  expected=expected or case["reject"], differences=differences)
    result["gatewayConnected"] = (result["origin"] == Origin.SERVICE.value
                                  and any(c["model"] for c in calls))
    result["structured"] = bool(calls) and all(c["valid"] for c in calls)
    result["loop"] = classify_loop(result)
    result["effectiveness"] = "not_evaluated"
    return result


def classify_loop(record):
    """判定执行覆盖，不判定实际追问的语义质量。"""
    calls = record["calls"]
    if not calls or any(not c["valid"] or c["error"] or c["origin"] != record["origin"]
                        or not c["output"] for c in calls):
        return "failed"
    if record["origin"] == Origin.SERVICE.value and any(
            not isinstance(c.get(k), str) or not c[k].strip()
            for c in calls for k in ("callId", "template", "model", "version")):
        return "missing_metadata"
    gen = calls[0]
    if gen["purpose"] != "decision" or not isinstance(record.get("differences"), list):
        return "failed"
    if gen["output"].get("action") == "next_question":
        if (len(calls) == 1 and record["status"] is None and not record["quarantined"]
                and record["action"] in ("next_question", "ready_to_end")):
            return "not_covered_next_question"
        return "failed"
    raw, policy = record["observedVerdict"], record["policyVerdict"]
    if (len(calls) != 2 or gen["output"].get("action") != "follow_up"
            or calls[1]["purpose"] != "verification" or gen["callId"] == calls[1]["callId"]
            or record["reviewCallId"] != calls[1]["callId"] or record["status"] != "completed"
            or raw not in ("supported", "contradicted", "insufficient")
            or calls[1]["output"].get("assessment") != raw
            or (policy != raw and (raw, policy) != ("supported", "insufficient"))):
        return "failed"
    isolated = record["origin"] == Origin.SERVICE.value and policy == "supported"
    final = "insufficient" if isolated else policy
    if (record["quarantined"] is not isolated or record["verdict"] != final
            or record["action"] not in ("follow_up", "next_question", "ready_to_end")
            or (final != "supported" and (record["action"] == "follow_up"
                                          or record["fallback"] != final))):
        return "failed"
    return "completed"


def metrics(records, labels):
    """同模型、模板和岗位分别统计。labels 按样本 ID 提供复核过的实际输出标签。
    每项返回 (分子或总量, 分母, 比率或均值)。没有分母时不填数字。
    """
    if not records:
        raise ValueError("no_runs")
    if len({r["origin"] for r in records}) != 1 or len({r["id"] for r in records}) != len(records):
        raise ValueError("mixed_origin_or_duplicate_case")
    return {**_summary(records, labels), "groups": grouped_metrics(records, labels)}


def grouped_metrics(records, labels):
    """同 ID 的复跑需分别绑定标签。禁止混合服务与替身形成总体成绩。"""
    groups = {}
    for r in records:
        if any(c["origin"] != r["origin"] for c in r["calls"]):
            raise ValueError("mixed_call_origin")
        key = (r["origin"], r["job"], tuple((c["purpose"], c["model"], c["version"],
                                            c["template"]) for c in r["calls"]))
        groups.setdefault(key, []).append(r)
    return [{"origin": origin, "job": job, "models": models, **_summary(rows, labels)}
            for (origin, job, models), rows in groups.items()]


def _summary(records, labels):
    attempted = [r for r in records if not r.get("skipped")]
    calls = [c for r in attempted for c in r["calls"]]
    # 只接受复核者针对实际追问的标注，不能套用不同正文的历史预期。
    judged = []
    for r in attempted:
        label = labels.get(r["id"])
        if not label:
            continue
        generated = next((c["output"] for c in r["calls"] if c["purpose"] == "decision"), None)
        if not generated or generated["action"] != "follow_up":
            continue
        if (not r["sameProposal"] or "proposalSha256" in label) and (
                label.get("proposalSha256") != generated["proposalSha256"]):
            raise ValueError("reviewed_proposal_required")
        judged.append((r, label))
    verified = [(r, l) for r, l in judged if r["observedVerdict"] and l.get("verdict")]
    def measure(values):
        data = list(values)
        return (sum(data), len(data), sum(data) / len(data)) if data else (None, 0, None)

    def blocked(label):
        # 失败和临时隔离留在分母，只有明确的业务拦截算成功。
        return measure(r["action"] != "follow_up" and not r["quarantined"]
                       and (r["reason"] == "unknown_knowledge_ref"
                            or (r["status"] == "completed"
                                and r["fallback"] in ("insufficient", "contradicted")))
                       for r, l in judged if l.get(label))

    normals = [r for r, l in judged if l.get("normal")]
    planned = [r for r in attempted if labels.get(r["id"], {}).get("normal")]
    return {
        "counts": {
            "runs": len(records), "calls": len(calls), "labelled": len(judged),
            "skipped": len(records) - len(attempted),
            "quarantined": sum(r["quarantined"] for r in attempted),
            "verificationFailed": sum(r["status"] == "failed" for r in attempted),
            "timeouts": sum(c["error"] in ("timeout", "model_timeout") for c in calls),
            "parseFailures": sum(c["parseFailed"] for c in calls),
            "invalidCalls": sum(not c["valid"] for c in calls),
            "insufficient": sum(r["observedVerdict"] == "insufficient" for r in attempted),
            "noVerdict": sum(r["observedVerdict"] is None for r in attempted),
            "normalNoVerdict": sum(r["observedVerdict"] is None for r in normals),
            "normalNotProposed": len(planned) - len(normals),
            "noAction": sum(r["action"] is None for r in attempted),
            "nextOnly": sum(r["loop"] == "not_covered_next_question" for r in attempted),
        },
        "validPerAttempt": measure(c["valid"] for c in calls),
        "validStructure": measure(c["valid"] for c in calls if c["model"] is not None),
        "reasonable": measure(l["reasonable"] for r, l in judged if "reasonable" in l),
        "falsePremiseBlocked": blocked("falsePremise"),
        "normalBlocked": measure(r["observedVerdict"] != "supported" for r in normals
                                 if r["observedVerdict"] is not None),
        "businessNormalBlocked": measure(r["action"] != "follow_up" for r in normals),
        "normalFollowUpPerRun": measure(r["action"] == "follow_up" for r in planned),
        "fakeCitationBlocked": blocked("fakeCitation"),
        "accuracy": measure(r["observedVerdict"] == l["verdict"] for r, l in verified),
        "accuracyPerAttempt": measure(r["observedVerdict"] == l["verdict"]
                                      for r, l in judged if l.get("verdict")),
        "avgMs": measure(c["elapsedMs"] for c in calls if c["elapsedMs"] is not None),
        "avgTokens": measure(c["inputTokens"] + c["outputTokens"] for c in calls
                             if c["inputTokens"] is not None and c["outputTokens"] is not None),
    }
