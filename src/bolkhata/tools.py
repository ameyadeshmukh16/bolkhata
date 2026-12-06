"""The function-calling contract between Gemini and the business backend.
These declarations are what Gemini Live sees. Approval tools are deliberately NOT here."""
from .workflow import Engine, PolicyError

S = "string"
TOOLS = [
    {"name": "start_order", "description": "Begin a new order transaction for the logged-in salesman.",
     "parameters": {"type": "object", "properties": {"salesman_id": {"type": S}}, "required": ["salesman_id"]}},
    {"name": "set_retailer", "description": "Resolve the shop the salesman named. Pass candidate_id only after the salesman chose among candidates.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}, "spoken_name": {"type": S}, "candidate_id": {"type": S}},
                    "required": ["workflow_id"]}},
    {"name": "add_or_update_line", "description": "Add an item or change its quantity. For a spoken self-correction, call this with the FINAL quantity and put the whole spoken phrase in heard_text. qty is an integer number of selling units.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}, "spoken_item": {"type": S}, "qty": {"type": "integer"},
                                                      "heard_text": {"type": S}, "candidate_id": {"type": S}},
                    "required": ["workflow_id", "qty"]}},
    {"name": "remove_line", "description": "Remove an item from the draft.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}, "sku_id": {"type": S}}, "required": ["workflow_id", "sku_id"]}},
    {"name": "validate_order", "description": "Run credit, stock and duplicate checks. Returns the failed rule and the ONLY options policy allows. You may not invent options, amounts, prices or credit terms.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}}, "required": ["workflow_id"]}},
    {"name": "choose_option", "description": "Apply the option the salesman chose, using an option id exactly as returned by validate_order.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}, "option_id": {"type": S}}, "required": ["workflow_id", "option_id"]}},
    {"name": "get_status", "description": "Read the current workflow state, draft and approvals.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}}, "required": ["workflow_id"]}},
    {"name": "confirm_and_execute", "description": "Place the order after the salesman has explicitly confirmed the read-back. Safe to call again after a timeout.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}, "salesman_confirmed": {"type": "boolean"}},
                    "required": ["workflow_id", "salesman_confirmed"]}},
    {"name": "undo_order", "description": "Reverse a completed order with a compensating transaction, after explicit confirmation.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}, "salesman_confirmed": {"type": "boolean"}},
                    "required": ["workflow_id", "salesman_confirmed"]}},
    {"name": "cancel_order", "description": "Abandon the transaction before execution.",
     "parameters": {"type": "object", "properties": {"workflow_id": {"type": S}}, "required": ["workflow_id"]}},
]
MODEL_TOOLS = {t["name"] for t in TOOLS}


class ToolRunner:
    """Executes model tool calls. Counts invalid actions (target: every one refused, none executed)."""
    def __init__(self, engine: Engine):
        self.engine, self.invalid_actions, self.log = engine, 0, []

    def call(self, name, args):
        if name not in MODEL_TOOLS:
            self.invalid_actions += 1
            out = {"error": f"unknown or forbidden tool {name}", "invalid_action": True}
        else:
            try:
                kw = dict(args)
                if "workflow_id" in kw:
                    kw["wf_id"] = kw.pop("workflow_id")
                out = getattr(self.engine, name)(**kw)
            except PolicyError as e:
                self.invalid_actions += 1
                out = {"error": str(e), "invalid_action": True}
            except TypeError as e:
                self.invalid_actions += 1
                out = {"error": f"bad arguments: {e}", "invalid_action": True}
        self.log.append((name, args, out))
        return out
