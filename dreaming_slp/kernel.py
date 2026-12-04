"""SLP task lifecycle. Only trusted adapters construct principals."""
import re

from .store import Rejected


ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
SHA = re.compile(r"[a-f0-9]{64}")


def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def digest(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


class Kernel:
    def __init__(self, store):
        self.store = store

    def command(self, principal, run_id, name, request, *, connection=None):
        stream = "run/" + identifier(run_id)
        actions = {
            "CreateRun": self._create,
            "AddTask": self._add,
            "Assign": self._assign,
            "ConfirmNativeBinding": self._bind,
            "Handback": self._handback,
            "Review": self._review,
            "RequestRevision": self._revise,
            "AcceptTask": self._accept,
            "StopRun": self._stop,
        }
        if name not in actions:
            raise Rejected("UNSUPPORTED")
        if not isinstance(request, dict) or set(request) != {"version", "generation", "key", "payload"} or not isinstance(request["payload"], dict):
            raise Rejected("VALIDATION")

        def handler(db, state, payload):
            if name != "CreateRun" and not state:
                raise Rejected("NOT_FOUND")
            if state.get("stopped"):
                raise Rejected("STOPPED")
            return actions[name](principal.subject, state, payload)

        return self.store.execute(principal, stream=stream, action=name, key=request["key"],
                                  expected_version=request["version"], generation=request["generation"],
                                  payload=request["payload"], apply=handler, connection=connection)

    @staticmethod
    def _task(state, p, allowed):
        task_id = identifier(p.get("taskId"))
        task = state["tasks"].get(task_id)
        if task is None:
            raise Rejected("NOT_FOUND")
        if task["status"] not in allowed:
            raise Rejected("INVALID_TRANSITION")
        return task_id, task

    @staticmethod
    def _lead(actor, state):
        if actor != state["lead"]:
            raise Rejected("SCOPE_DENIED")

    @staticmethod
    def _create(actor, state, p):
        if state:
            raise Rejected("ALREADY_EXISTS")
        lead, supervisor = identifier(p.get("lead")), identifier(p.get("supervisor"))
        if lead == supervisor or not isinstance(p.get("objective"), str) or not p["objective"].strip():
            raise Rejected("VALIDATION")
        return {"lead": lead, "supervisor": supervisor, "createdBy": actor, "objective": p["objective"],
                "stopped": False, "tasks": {}}, {"lead": lead, "supervisor": supervisor}, None, False

    def _add(self, actor, state, p):
        self._lead(actor, state)
        task = identifier(p.get("taskId"))
        deps = p.get("dependencies", [])
        if not isinstance(deps, list) or not all(isinstance(x, str) for x in deps):
            raise Rejected("VALIDATION")
        if task in state["tasks"] or len(set(deps)) != len(deps) or not set(deps) <= state["tasks"].keys():
            raise Rejected("INVALID_GRAPH")
        # Append-only dependency edges to existing nodes maintain a DAG.
        criteria = p.get("criteria")
        contract = p.get("contract")
        if (not isinstance(criteria, list) or not criteria or
            not all(isinstance(x, str) and x.strip() for x in criteria) or len(set(criteria)) != len(criteria) or
            not isinstance(contract, dict) or
            any(not isinstance(contract.get(k), str) or not contract[k].strip() for k in ("goal", "scope", "output"))):
            raise Rejected("VALIDATION")
        state["tasks"][task] = {"dependencies": deps, "criteria": criteria, "contract": contract,
                                "status": "READY", "attempt": 0, "history": []}
        return state, {"taskId": task, "status": "READY"}, None, False

    def _assign(self, actor, state, p):
        self._lead(actor, state)
        tid, task = self._task(state, p, {"READY"})
        if any(state["tasks"][dep]["status"] != "ACCEPTED" for dep in task["dependencies"]):
            raise Rejected("WAITING_FOR_DEPENDENCIES")
        peer, reviewer, worktree = (identifier(p.get(k)) for k in ("peer", "reviewer", "worktree"))
        if len({peer, reviewer, state["lead"], state["supervisor"]}) != 4:
            raise Rejected("ROLE_CONFLICT")
        if any(other.get("worktree") == worktree and other["status"] != "ACCEPTED" for other in state["tasks"].values()):
            raise Rejected("WORKTREE_IN_USE")
        task.update(peer=peer, reviewer=reviewer, worktree=worktree, status="ASSIGNED", attempt=1, binding=None)
        outcome = {"taskId": tid, "peer": peer, "worktree": worktree, "attempt": 1}
        return state, outcome, {"kind": "launch", **outcome}, False

    def _bind(self, actor, state, p):
        tid, task = self._task(state, p, {"ASSIGNED"})
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"]:
            raise Rejected("STALE_ATTEMPT")
        binding = {k: identifier(p.get(k)) for k in ("provider", "thread", "worktree", "peer")}
        if binding["worktree"] != task["worktree"] or binding["peer"] != task["peer"]:
            raise Rejected("BINDING_MISMATCH")
        if task["binding"] is not None and task["binding"] != binding:
            raise Rejected("NATIVE_THREAD_MISMATCH")
        task.update(binding=binding, status="IN_PROGRESS")
        return state, {"taskId": tid, "attempt": task["attempt"]}, None, False

    def _handback(self, actor, state, p):
        tid, task = self._task(state, p, {"IN_PROGRESS"})
        if actor != task["peer"]:
            raise Rejected("SCOPE_DENIED")
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"]:
            raise Rejected("STALE_ATTEMPT")
        contents = digest(p.get("digest"))
        evidence = p.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise Rejected("INSUFFICIENT_EVIDENCE")
        for item in evidence:
            identifier(item)
        task.update(digest=contents, evidence=evidence, status="REVIEWING", review=None)
        task["history"].append({"attempt": task["attempt"], "digest": contents, "evidence": evidence})
        return state, {"taskId": tid, "attempt": task["attempt"], "digest": contents}, None, False

    def _review(self, actor, state, p):
        tid, task = self._task(state, p, {"REVIEWING"})
        if actor != task["reviewer"]:
            raise Rejected("SCOPE_DENIED")
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"] or p.get("digest") != task["digest"] or task["review"] is not None:
            raise Rejected("REJECT_STALE_REVIEW")
        checks, findings = p.get("checks"), p.get("findings", [])
        if not isinstance(checks, dict) or set(checks) != set(task["criteria"]) or any(type(x) is not bool for x in checks.values()):
            raise Rejected("VALIDATION")
        passed = all(checks.values())
        if not isinstance(findings, list) or (not passed and not findings) or (passed and findings):
            raise Rejected("VALIDATION")
        for item in findings:
            identifier(item)
        review = {"passed": passed, "findings": findings, "checks": checks, "actor": actor}
        task["review"] = review
        task["history"][-1]["review"] = review
        if not passed:
            task["status"] = "REVISION_REQUIRED"
        return state, {"taskId": tid, "passed": passed}, None, False

    def _revise(self, actor, state, p):
        self._lead(actor, state)
        tid, task = self._task(state, p, {"REVISION_REQUIRED"})
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"] or p.get("digest") != task["digest"]:
            raise Rejected("REJECT_STALE_REVIEW")
        task["attempt"] += 1
        task["status"] = "ASSIGNED"
        disposition = {"taskId": tid, "peer": task["peer"], "worktree": task["worktree"], "attempt": task["attempt"]}
        return state, disposition, {"kind": "revise", **disposition, "binding": task["binding"],
                                    "findings": task["review"]["findings"]}, False

    def _accept(self, actor, state, p):
        self._lead(actor, state)
        tid, task = self._task(state, p, {"REVIEWING"})
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"] or p.get("digest") != task["digest"]:
            raise Rejected("REJECT_STALE_REVIEW")
        if not task.get("review") or not task["review"]["passed"]:
            raise Rejected("INSUFFICIENT_EVIDENCE")
        task["status"] = "ACCEPTED"
        return state, {"taskId": tid, "digest": task["digest"], "status": "ACCEPTED"}, None, False

    def _stop(self, actor, state, p):
        if actor not in {state["lead"], state["createdBy"]}:
            raise Rejected("SCOPE_DENIED")
        state["stopped"] = True
        return state, {"status": "STOPPING"}, {"kind": "stop", "peers": sorted({t["peer"] for t in state["tasks"].values() if "peer" in t and t["status"] != "ACCEPTED"})}, True
