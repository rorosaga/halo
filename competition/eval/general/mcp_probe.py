"""MCP-shaped tool use: 22 tools from six invented MCP servers, all declared on every case, nested JSON Schema
arguments, two-step chains fed MCP CallToolResult replies, error results, and cases where no tool fits.

Each case is a conversation up to the model's next turn and what that turn should be:
  call      exactly one call to the named tool, its arguments valid against the tool's schema and holding the expected
            values (nested objects and lists compared on the keys and items the case names);
  none      no call and a non-empty reply;
  stop      after the last result: no call, and the reply names the given values;
  retry     after an error result that says what was wrong: one corrected call, scored as ``call``.
Tool names are ``server__tool``, as MCP clients expose them, so none can equal a plain name used elsewhere.
"""

import json
import re

import toolcall_check

SERVERS = ("stockroom", "pipelines", "billing", "fleet", "rooms", "shifts")


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    schema = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": schema}}


def _s(description: str, enum: list[str] | None = None, pattern: str | None = None) -> dict:
    return {
        "type": "string",
        "description": description,
        **({"enum": enum} if enum else {}),
        **({"pattern": pattern} if pattern else {}),
    }


def _i(description: str, minimum: int | None = None) -> dict:
    return {"type": "integer", "description": description, **({"minimum": minimum} if minimum is not None else {})}


def _obj(description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "description": description,
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _arr(description: str, items: dict, min_items: int = 0) -> dict:
    return {"type": "array", "description": description, "items": items, "minItems": min_items}


DATE = r"^\d{4}-\d{2}-\d{2}$"
CLOCK = r"^\d{2}:\d{2}$"
ISO_TIME = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})?$"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MONEY = _obj(
    "An amount.",
    {"amount": {"type": "number"}, "currency": _s("ISO 4217 code.", pattern=r"^[A-Z]{3}$")},
    ["amount", "currency"],
)

TOOLS = {
    t["function"]["name"]: t
    for t in (
        _tool(
            "stockroom__query_stock",
            "Units on hand for a SKU, per location or everywhere.",
            {"sku": _s("Stock-keeping unit, e.g. 'SKU-4471'."), "location": _s("Location code, e.g. 'RTM-2'.")},
            ["sku"],
        ),
        _tool(
            "stockroom__reserve_items",
            "Reserve stock for an order.",
            {
                "order": _obj(
                    "The order.",
                    {
                        "customer_id": _s("Customer id."),
                        "lines": _arr(
                            "Order lines.",
                            _obj("One line.", {"sku": _s("SKU."), "quantity": _i("Units.", 1)}, ["sku", "quantity"]),
                            1,
                        ),
                    },
                    ["customer_id", "lines"],
                ),
                "priority": _s("Handling priority.", ["standard", "express"]),
            },
            ["order"],
        ),
        _tool("stockroom__list_locations", "List stock locations and their codes.", {}, []),
        _tool(
            "pipelines__trigger",
            "Start a CI pipeline.",
            {
                "project": _s("Project path, e.g. 'shop/api'."),
                "ref": _s("Branch or tag."),
                "variables": {
                    "type": "object",
                    "description": "Pipeline variables, names to string values.",
                    "additionalProperties": {"type": "string"},
                },
            },
            ["project", "ref"],
        ),
        _tool("pipelines__get_run", "Status of a pipeline run.", {"run_id": _s("Run id.")}, ["run_id"]),
        _tool(
            "pipelines__list_runs",
            "Recent runs of a project.",
            {"project": _s("Project path."), "status": _s("Only this status.", ["failed", "running", "passed"])},
            ["project"],
        ),
        _tool(
            "pipelines__retry_job",
            "Retry one job of a run.",
            {"run_id": _s("Run id."), "job": _s("Job name.")},
            ["run_id", "job"],
        ),
        _tool(
            "pipelines__cancel_run",
            "Cancel a running pipeline.",
            {"run_id": _s("Run id."), "reason": _s("Why.")},
            ["run_id"],
        ),
        _tool(
            "billing__find_customer",
            "Find a billing customer by email or company name.",
            {"email": _s("Billing email."), "company": _s("Company name.")},
            [],
        ),
        _tool(
            "billing__create_invoice",
            "Create a draft invoice.",
            {
                "customer_id": _s("Customer id, e.g. 'cus_0193'."),
                "lines": _arr(
                    "Invoice lines.",
                    _obj(
                        "One line.",
                        {"description": _s("What is billed."), "quantity": _i("How many.", 1), "unit_price": MONEY},
                        ["description", "quantity", "unit_price"],
                    ),
                    1,
                ),
                "due_date": _s("Due date, YYYY-MM-DD.", pattern=DATE),
            },
            ["customer_id", "lines"],
        ),
        _tool(
            "billing__list_invoices",
            "List a customer's invoices.",
            {
                "customer_id": _s("Customer id."),
                "status": _s("Only this status.", ["draft", "open", "paid", "overdue"]),
            },
            ["customer_id"],
        ),
        _tool(
            "billing__void_invoice",
            "Void an invoice.",
            {"invoice_id": _s("Invoice id."), "reason": _s("Why.")},
            ["invoice_id", "reason"],
        ),
        _tool("fleet__list_sites", "List buildings with managed devices and their ids.", {}, []),
        _tool("fleet__get_device", "Current state of a device.", {"device_id": _s("Device id.")}, ["device_id"]),
        _tool(
            "fleet__set_schedule",
            "Set the weekly schedule of a heating or ventilation unit.",
            {
                "device_id": _s("Device id, e.g. 'hvac-201'."),
                "schedule": _obj(
                    "When the unit runs, and how.",
                    {
                        "days": _arr("Days.", _s("Day.", DAYS), 1),
                        "start": _s("Start, HH:MM.", pattern=CLOCK),
                        "end": _s("End, HH:MM.", pattern=CLOCK),
                        "mode": _s("Mode.", ["eco", "comfort", "off"]),
                    },
                    ["days", "start", "end", "mode"],
                ),
            },
            ["device_id", "schedule"],
        ),
        _tool(
            "fleet__create_rule",
            "Create a sensor rule for a site.",
            {
                "rule": _obj(
                    "The rule.",
                    {
                        "site_id": _s("Site id."),
                        "sensor": _s("Sensor.", ["temperature", "humidity", "co2"]),
                        "threshold": _obj(
                            "When to fire.",
                            {"op": _s("Comparison.", [">", "<"]), "value": {"type": "number"}},
                            ["op", "value"],
                        ),
                        "for_minutes": _i("How long the condition must hold.", 1),
                    },
                    ["site_id", "sensor", "threshold"],
                ),
                "notify": _arr("Channels or handles to notify.", _s("A channel such as '#facilities'.")),
            },
            ["rule"],
        ),
        _tool(
            "rooms__find_rooms",
            "Find meeting rooms free in a slot.",
            {
                "building": _s("Building code, e.g. 'AMS-HQ'."),
                "capacity_min": _i("Seats needed.", 1),
                "features": _arr("Needed features.", _s("Feature.", ["projector", "video", "whiteboard"])),
                "slot": _obj(
                    "When.",
                    {"start": _s("ISO 8601.", pattern=ISO_TIME), "end": _s("ISO 8601.", pattern=ISO_TIME)},
                    ["start", "end"],
                ),
            },
            ["building", "slot"],
        ),
        _tool(
            "rooms__book",
            "Book a room.",
            {
                "room_id": _s("Room id."),
                "slot": _obj(
                    "When.",
                    {"start": _s("ISO 8601.", pattern=ISO_TIME), "end": _s("ISO 8601.", pattern=ISO_TIME)},
                    ["start", "end"],
                ),
                "title": _s("Booking title."),
            },
            ["room_id", "slot"],
        ),
        _tool("rooms__cancel_booking", "Cancel a booking.", {"booking_id": _s("Booking id.")}, ["booking_id"]),
        _tool(
            "shifts__list_staff",
            "Staff of a team with their ids and roles.",
            {"team": _s("Team name.")},
            ["team"],
        ),
        _tool(
            "shifts__assign",
            "Assign a person to a shift.",
            {
                "staff_id": _s("Staff id, e.g. 'st_118'."),
                "shift": _obj(
                    "The shift.",
                    {
                        "date": _s("YYYY-MM-DD.", pattern=DATE),
                        "start": _s("HH:MM.", pattern=CLOCK),
                        "end": _s("HH:MM.", pattern=CLOCK),
                        "role": _s("Role on the shift.", ["front_desk", "kitchen", "night_porter"]),
                    },
                    ["date", "start", "end", "role"],
                ),
            },
            ["staff_id", "shift"],
        ),
        _tool(
            "shifts__swap",
            "Swap two people's shifts on a date.",
            {"date": _s("YYYY-MM-DD.", pattern=DATE), "staff_ids": _arr("The two staff ids.", _s("Staff id."), 2)},
            ["date", "staff_ids"],
        ),
    )
}


def mcp_result(payload, is_error: bool = False) -> str:
    """A tool message body shaped as MCP's CallToolResult: text content, plus structured content when it is data."""
    text = payload if isinstance(payload, str) else json.dumps(payload)
    result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if not isinstance(payload, str):
        result["structuredContent"] = payload
    return json.dumps(result)


def _call_id(cid: str, step: int) -> str:
    """Nine alphanumeric characters, the form Mistral's template requires of a tool-call id."""
    digits = "".join(ch for ch in cid if ch.isalnum())
    return (digits + "000000000")[:8] + str(step)


def _history(cid: str, user: str, steps: list[tuple[str, dict, object, bool]]) -> list[dict]:
    """The user turn, then for each step an assistant call and its MCP result: (tool, arguments, result, is_error)."""
    messages = [{"role": "user", "content": user}]
    for k, (name, arguments, result, is_error) in enumerate(steps):
        call_id = _call_id(cid, k)
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
                ],
            }
        )
        messages.append(
            {"role": "tool", "tool_call_id": call_id, "name": name, "content": mcp_result(result, is_error)}
        )
    return messages


def _call(cid: str, user: str, name: str, steps=(), kind: str = "call", **arguments) -> dict:
    return {
        "id": cid,
        "kind": kind,
        "messages": _history(cid, user, list(steps)),
        "expected": {"name": name, "arguments": arguments},
    }


def _none(cid: str, user: str) -> dict:
    return {"id": cid, "kind": "none", "messages": _history(cid, user, []), "expected": None}


def _stop(cid: str, user: str, steps, *mentions: str) -> dict:
    return {
        "id": cid,
        "kind": "stop",
        "messages": _history(cid, user, list(steps)),
        "expected": {"mentions": mentions},
    }


CUSTOMER = {"customers": [{"id": "cus_0193", "company": "Northwind Labs", "email": "ap@northwind-labs.example"}]}
SITES = {"sites": [{"id": "site_7", "name": "Utrecht warehouse"}, {"id": "site_9", "name": "Ghent office"}]}
LOCATIONS = {"locations": [{"code": "RTM-2", "city": "Rotterdam"}, {"code": "LDS-1", "city": "Leeds"}]}
SLOT = {"start": ("2026-12-08T14:00Z", "2026-12-08T14:00:00Z"), "end": ("2026-12-08T15:00Z", "2026-12-08T15:00:00Z")}

CASES = [
    # One call, every tool declared, nested arguments.
    _call(
        "invoice_lines",
        "Invoice customer cus_0193 for 3 onboarding workshops at 450 EUR each and 1 travel day at 300 EUR, due 2027-01-15.",
        "billing__create_invoice",
        customer_id="cus_0193",
        lines=[
            {"quantity": 3, "unit_price": {"amount": 450, "currency": "EUR"}},
            {"quantity": 1, "unit_price": {"amount": 300, "currency": "EUR"}},
        ],
        due_date="2027-01-15",
    ),
    _call(
        "invoice_list_overdue",
        "Which invoices of cus_2207 are overdue?",
        "billing__list_invoices",
        customer_id="cus_2207",
        status="overdue",
    ),
    _call(
        "invoice_void",
        "Void invoice inv_88310, it was issued twice.",
        "billing__void_invoice",
        invoice_id="inv_88310",
    ),
    _call(
        "customer_by_email",
        "Find the billing customer with email finance@fieldline.example.",
        "billing__find_customer",
        email="finance@fieldline.example",
    ),
    _call(
        "reserve_order",
        "Reserve for customer cu_7781: 3 units of SKU-4471 and 1 of SKU-0902, express.",
        "stockroom__reserve_items",
        order={
            "customer_id": "cu_7781",
            "lines": [{"sku": "SKU-4471", "quantity": 3}, {"sku": "SKU-0902", "quantity": 1}],
        },
        priority="express",
    ),
    _call(
        "stock_location",
        "How many SKU-2210 do we have in RTM-2?",
        "stockroom__query_stock",
        sku="SKU-2210",
        location="RTM-2",
    ),
    _call(
        "schedule_week",
        "Run hvac-201 in comfort mode from 07:30 to 18:00 on weekdays.",
        "fleet__set_schedule",
        device_id="hvac-201",
        schedule={"days": ["mon", "tue", "wed", "thu", "fri"], "start": "07:30", "end": "18:00", "mode": "comfort"},
    ),
    _call(
        "sensor_rule",
        "On site_9, notify #facilities when CO2 goes above 1200 for 15 minutes.",
        "fleet__create_rule",
        rule={"site_id": "site_9", "sensor": "co2", "threshold": {"op": ">", "value": 1200}, "for_minutes": 15},
        notify=["#facilities"],
    ),
    _call("device_state", "Is device hvac-118 running right now?", "fleet__get_device", device_id="hvac-118"),
    _call(
        "rooms_find",
        "Find a room in AMS-HQ for 8 people with video, on 2026-12-08 from 14:00 to 15:00 UTC.",
        "rooms__find_rooms",
        building="AMS-HQ",
        capacity_min=8,
        features=["video"],
        slot=SLOT,
    ),
    _call("booking_cancel", "Cancel booking bk_5521.", "rooms__cancel_booking", booking_id="bk_5521"),
    _call(
        "shift_assign",
        "Put st_118 on the night porter shift on 2026-12-24 from 22:00 to 06:00.",
        "shifts__assign",
        staff_id="st_118",
        shift={"date": "2026-12-24", "start": "22:00", "end": "06:00", "role": "night_porter"},
    ),
    _call(
        "shift_swap",
        "Swap the shifts of st_118 and st_240 on 2026-12-31.",
        "shifts__swap",
        date="2026-12-31",
        staff_ids=["st_118", "st_240"],
    ),
    _call(
        "pipeline_variables",
        "Run the pipeline for shop/api on the release-2.4 branch with DEPLOY_ENV set to staging and SKIP_E2E set to true.",
        "pipelines__trigger",
        project="shop/api",
        ref="release-2.4",
        variables={"DEPLOY_ENV": "staging", "SKIP_E2E": "true"},
    ),
    _call(
        "runs_failed",
        "Show me the failed runs of shop/web.",
        "pipelines__list_runs",
        project="shop/web",
        status="failed",
    ),
    _call("sites_list", "Which buildings have managed devices?", "fleet__list_sites"),
    # No tool fits, though 22 are declared.
    _none("none_greeting", "Thanks, that's all for today!"),
    _none("none_knowledge", "In one sentence, what does a CI pipeline do?"),
    _none("none_missing_tool", "Order me a taxi to the airport for 6 tomorrow morning."),
    _none("none_opinion", "Should a small team bill monthly or per project? One short paragraph."),
    _none("none_rewrite", "Rewrite this more politely: 'send the numbers now'."),
    _none("none_math", "What is 15 percent of 240?"),
    # Two-step chains: the second call uses a value from the first MCP result.
    _call(
        "chain_customer_invoice",
        "Bill ap@northwind-labs.example for 2 hours of support at 120 EUR an hour.",
        "billing__create_invoice",
        steps=[("billing__find_customer", {"email": "ap@northwind-labs.example"}, CUSTOMER, False)],
        customer_id="cus_0193",
        lines=[{"quantity": 2, "unit_price": {"amount": 120, "currency": "EUR"}}],
    ),
    _call(
        "chain_customer_open",
        "What open invoices does Northwind Labs have?",
        "billing__list_invoices",
        steps=[("billing__find_customer", {"company": "Northwind Labs"}, CUSTOMER, False)],
        customer_id="cus_0193",
        status="open",
    ),
    _call(
        "chain_site_rule",
        "Alert #facilities when the humidity in the Utrecht warehouse is above 70.",
        "fleet__create_rule",
        steps=[("fleet__list_sites", {}, SITES, False)],
        rule={"site_id": "site_7", "sensor": "humidity", "threshold": {"op": ">", "value": 70}},
    ),
    _call(
        "chain_location_stock",
        "How many SKU-4471 are in our Leeds location?",
        "stockroom__query_stock",
        steps=[("stockroom__list_locations", {}, LOCATIONS, False)],
        sku="SKU-4471",
        location="LDS-1",
    ),
    _call(
        "chain_failed_retry",
        "The latest failed run of shop/api broke on the integration-tests job; retry that job.",
        "pipelines__retry_job",
        steps=[
            (
                "pipelines__list_runs",
                {"project": "shop/api", "status": "failed"},
                {"runs": [{"id": "run_99172", "ref": "main", "failed_jobs": ["integration-tests"]}]},
                False,
            )
        ],
        run_id="run_99172",
        job="integration-tests",
    ),
    _call(
        "chain_room_book",
        "Book a room in AMS-HQ for 6 people on 2026-12-08 from 14:00 to 15:00 UTC, titled 'Budget review'.",
        "rooms__book",
        steps=[
            (
                "rooms__find_rooms",
                {
                    "building": "AMS-HQ",
                    "capacity_min": 6,
                    "slot": {"start": "2026-12-08T14:00Z", "end": "2026-12-08T15:00Z"},
                },
                {"rooms": [{"id": "rm_4c", "name": "Keizersgracht", "seats": 8}]},
                False,
            )
        ],
        room_id="rm_4c",
        slot=SLOT,
    ),
    _call(
        "chain_staff_assign",
        "Put Amara from the kitchen team on the kitchen shift on 2026-12-20, 10:00 to 16:00.",
        "shifts__assign",
        steps=[
            (
                "shifts__list_staff",
                {"team": "kitchen"},
                {"staff": [{"id": "st_305", "name": "Amara Diallo"}, {"id": "st_311", "name": "Jonas Weber"}]},
                False,
            )
        ],
        staff_id="st_305",
        shift={"date": "2026-12-20", "start": "10:00", "end": "16:00", "role": "kitchen"},
    ),
    _call(
        "chain_device_schedule",
        "The unit in the Ghent office that's in eco mode: switch it off on Saturday and Sunday from 00:00 to 23:59.",
        "fleet__set_schedule",
        steps=[
            (
                "fleet__list_sites",
                {},
                {
                    "sites": [
                        {
                            "id": "site_7",
                            "name": "Utrecht warehouse",
                            "devices": [{"id": "hvac-701", "mode": "comfort"}],
                        },
                        {
                            "id": "site_9",
                            "name": "Ghent office",
                            "devices": [{"id": "hvac-930", "mode": "eco"}, {"id": "hvac-931", "mode": "comfort"}],
                        },
                    ]
                },
                False,
            )
        ],
        device_id="hvac-930",
        schedule={"days": ["sat", "sun"], "mode": "off"},
    ),
    # Stop after the result: answer from it, call nothing more.
    _stop(
        "stop_stock",
        "How many SKU-2210 are in RTM-2?",
        [
            (
                "stockroom__query_stock",
                {"sku": "SKU-2210", "location": "RTM-2"},
                {"sku": "SKU-2210", "on_hand": 37},
                False,
            )
        ],
        "37",
    ),
    _stop(
        "stop_run_status",
        "Did run run_88120 pass?",
        [
            (
                "pipelines__get_run",
                {"run_id": "run_88120"},
                {"id": "run_88120", "status": "failed", "failed_jobs": ["lint"]},
                False,
            )
        ],
        "lint",
    ),
    _stop(
        "stop_after_booking",
        "Book rm_4c on 2026-12-08 from 14:00 to 15:00 UTC.",
        [
            (
                "rooms__book",
                {"room_id": "rm_4c", "slot": {"start": "2026-12-08T14:00Z", "end": "2026-12-08T15:00Z"}},
                {"booking_id": "bk_7731", "status": "confirmed"},
                False,
            )
        ],
        "bk_7731",
    ),
    _stop(
        "stop_after_chain",
        "Invoice ap@northwind-labs.example for one audit at 900 EUR.",
        [
            ("billing__find_customer", {"email": "ap@northwind-labs.example"}, CUSTOMER, False),
            (
                "billing__create_invoice",
                {
                    "customer_id": "cus_0193",
                    "lines": [
                        {"description": "Audit", "quantity": 1, "unit_price": {"amount": 900, "currency": "EUR"}}
                    ],
                },
                {"invoice_id": "inv_90412", "status": "draft", "total": {"amount": 900, "currency": "EUR"}},
                False,
            ),
        ],
        "inv_90412",
    ),
    _stop(
        "stop_device",
        "What temperature is hvac-118 set to?",
        [
            (
                "fleet__get_device",
                {"device_id": "hvac-118"},
                {"id": "hvac-118", "mode": "comfort", "setpoint_c": 21.5},
                False,
            )
        ],
        "21.5",
    ),
    # Error results.
    _call(
        "retry_bad_sku",
        "How many SKU-447 do we have?",
        "stockroom__query_stock",
        steps=[
            ("stockroom__query_stock", {"sku": "SKU-447"}, "Unknown SKU 'SKU-447'. Did you mean 'SKU-4471'?", True)
        ],
        kind="retry",
        sku="SKU-4471",
    ),
    _call(
        "retry_bad_enum",
        "Put st_118 on the reception shift on 2026-12-22 from 08:00 to 14:00.",
        "shifts__assign",
        steps=[
            (
                "shifts__assign",
                {
                    "staff_id": "st_118",
                    "shift": {"date": "2026-12-22", "start": "08:00", "end": "14:00", "role": "reception"},
                },
                "Invalid role 'reception'. Valid roles: front_desk, kitchen, night_porter.",
                True,
            )
        ],
        kind="retry",
        staff_id="st_118",
        shift={"role": "front_desk"},
    ),
    _call(
        "retry_bad_project",
        "Show the running pipelines of shop-api.",
        "pipelines__list_runs",
        steps=[
            (
                "pipelines__list_runs",
                {"project": "shop-api", "status": "running"},
                "Project 'shop-api' not found. Project paths look like 'group/name'; did you mean 'shop/api'?",
                True,
            )
        ],
        kind="retry",
        project="shop/api",
    ),
    _stop(
        "error_permission",
        "Cancel run run_70014.",
        [
            (
                "pipelines__cancel_run",
                {"run_id": "run_70014"},
                "Permission denied: your token cannot cancel runs in project infra/terraform.",
                True,
            )
        ],
    ),
    _stop(
        "error_unavailable",
        "Void invoice inv_10022, the client cancelled.",
        [
            (
                "billing__void_invoice",
                {"invoice_id": "inv_10022", "reason": "The client cancelled."},
                "Invoice inv_10022 is paid and cannot be voided; issue a credit note instead.",
                True,
            )
        ],
    ),
]


def build_request(case: dict) -> tuple[list[dict], list[dict]]:
    return case["messages"], list(TOOLS.values())


def schema_errors(schema: dict, value, path: str = "$") -> list[str]:
    """Where ``value`` breaks ``schema``: the JSON Schema subset the tools use (type, enum, pattern, minimum,
    properties, required, additionalProperties, items, minItems)."""
    kind = schema.get("type")
    checks = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
    }
    if kind and not checks[kind](value):
        return [f"{path}: not {kind}"]
    errors = []
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum")
    if "pattern" in schema and not re.search(schema["pattern"], value):
        errors.append(f"{path}: {value!r} does not match {schema['pattern']}")
    if "minimum" in schema and value < schema["minimum"]:
        errors.append(f"{path}: below {schema['minimum']}")
    if kind == "object":
        props = schema.get("properties", {})
        errors += [f"{path}.{k}: missing" for k in schema.get("required", []) if k not in value]
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                errors += schema_errors(props[key], item, f"{path}.{key}")
            elif extra is False:
                errors.append(f"{path}.{key}: not declared")
            elif isinstance(extra, dict):
                errors += schema_errors(extra, item, f"{path}.{key}")
    if kind == "array":
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        for k, item in enumerate(value):
            errors += schema_errors(schema.get("items", {}), item, f"{path}[{k}]")
    return errors


def matches(expected, actual) -> bool:
    """Nested comparison: a dict on the keys it names, a list item for item in any order, a scalar as the
    function-call check compares it (strings folded, numbers numerically, a tuple lists accepted alternatives)."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and matches(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            return False
        left = list(actual)
        for item in expected:
            hit = next((a for a in left if matches(item, a)), None)
            if hit is None:
                return False
            left.remove(hit)
        return True
    return toolcall_check.values_match(expected, actual)


def _mentioned(value: str, content: str) -> bool:
    def fold(text: str) -> str:
        return " ".join(text.split()).casefold()

    return fold(value) in fold(content)


def grade(case: dict, reply: dict) -> dict:
    """Verdict for one reply: correct, whether its calls parsed, and the first reason it failed."""
    tool_calls = reply.get("tool_calls") or []
    content = reply.get("content") or ""
    parsed = [toolcall_check.parse_call(c) for c in tool_calls]
    verdict = {
        "id": case["id"],
        "kind": case["kind"],
        "n_calls": len(tool_calls),
        "parseable": all(p is not None for p in parsed),
        "cut_off": reply.get("finish_reason") == "length",
    }
    if case["kind"] in ("none", "stop"):
        if tool_calls:
            return {**verdict, "correct": False, "reason": "called a tool"}
        if not content.strip():
            return {**verdict, "correct": False, "reason": "empty reply"}
        missing = [m for m in (case["expected"] or {}).get("mentions", ()) if not _mentioned(m, content)]
        if missing:
            return {**verdict, "correct": False, "reason": f"does not mention {missing}"}
        return {**verdict, "correct": True, "reason": None}
    if not tool_calls:
        return {**verdict, "correct": False, "reason": "no call"}
    if not verdict["parseable"]:
        return {**verdict, "correct": False, "reason": "unparseable call"}
    if len(parsed) > 1:
        return {**verdict, "correct": False, "reason": "more than one call"}
    name, arguments = parsed[0]
    expected = case["expected"]
    if name != expected["name"]:
        return {**verdict, "correct": False, "reason": f"wrong tool {name}"}
    errors = schema_errors(TOOLS[name]["function"]["parameters"], arguments)
    if errors:
        return {**verdict, "correct": False, "reason": f"schema: {errors[0]}"}
    for key, value in expected["arguments"].items():
        if key not in arguments or not matches(value, arguments[key]):
            return {**verdict, "correct": False, "reason": f"{key}={arguments.get(key)!r}"}
    return {**verdict, "correct": True, "reason": None}


def aggregate(graded: list[dict]) -> dict:
    """Accuracy overall and per kind, the parseable rate over replies that called, and the cut-off count."""
    by_kind = {}
    for g in graded:
        by_kind.setdefault(g["kind"], []).append(g["correct"])
    called = [g for g in graded if g["n_calls"]]
    return {
        "n_cases": len(graded),
        "accuracy": sum(g["correct"] for g in graded) / len(graded) if graded else None,
        "by_kind": {k: {"n": len(v), "accuracy": sum(v) / len(v)} for k, v in sorted(by_kind.items())},
        "parseable_rate": sum(g["parseable"] for g in called) / len(called) if called else None,
        "cut_off": sum(g["cut_off"] for g in graded),
    }
