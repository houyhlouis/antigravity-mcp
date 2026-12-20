"""Local delivery failures. A structured response from the broker takes precedence."""
from .errors import BridgeError


class NoReply(BridgeError):
    """A request with no usable reply, distinct from an error reported by the broker."""

    def __init__(self, method, args, *, name=None, attempted: bool):
        answer = method in ("human_client", "human_terminal") or name == "agy_respond"
        pending = answer or method == "review_form" or name == "agy_review_request"
        # MCP already normalized these aliases. Direct CLI calls go to the broker unchanged.
        alias = "pending_request_id" if pending else "operation_id"
        key = args.get("request_id", args.get(alias))
        ids = {k: args[k] for k in ("task_id", "project_id", "plan_id", "session_id") if isinstance(args.get(k), str)}
        if isinstance(key, str) and key:
            ids[alias] = key

        uncertain = False
        steps = ["Re-read agy_requests to check whether this request is still pending."] if pending else []
        if not attempted:
            message = "The request could not be sent to the local broker"
        elif answer:
            message = "The broker may have received the answer"
            uncertain = True
            steps = ["Re-read agy_requests for this pending_request_id, paging if needed. "
                     "Check agy_events for its resolution before answering again."]
        elif method == "tool" and "operation_id" in ids:
            message = "The broker may have processed the operation"
            uncertain = True
            if "task_id" in ids:
                steps = ["Inspect the task with agy_get and agy_events."]
            elif name == "agy_worktrees":
                steps = ["Check agy_projects and inspect the checkout with agy_worktrees."]
            else:
                steps = ["Locate the task with agy_list and inspect it with agy_get."]
            steps.append("If repeating this call, use only the original operation_id (request_id) and identical arguments. "
                         "Never use a new key for the same operation.")
        elif name == "agy_projects" and args.get("action") in ("create", "select"):
            message = "The broker may have registered the project"
            uncertain = True
            steps = ["Check agy_projects with action=list for this folder."]
        elif name == "agy_worktrees" and args.get("action") in ("plan", "handoff"):
            message = f"The broker may have saved the worktree {args['action']}"
            uncertain = True
            steps = ["Check the repository and agy_projects before continuing with the worktree."]
        elif method == "stop":
            message = "The broker may be shutting down"
            uncertain = True
            steps = ["Check broker status with doctor."]
        else:
            message = "Could not read the local broker's reply"
            if name == "agy_events":
                steps = ["Read agy_events again with the same cursor and filters."]
            elif method == "tool" and not pending:
                steps = ["Check the broker connection before reading again."]
        super().__init__("transport_unavailable", message, uncertain=uncertain, ids=ids, next_steps=steps)
