"""Invented MCP servers for the mcp_tool replay family: the tools as an MCP client passes them to the model (8 to 21
at once, from 2 to 4 servers, JSON Schema inputs with nested objects, arrays, enums and optional fields, long
descriptions), the requests asked of them, and the results they return in MCP's shape (a content list of text items,
isError on a failure), built by code from the call's arguments. Every server, tool and value here is made up."""

import json
import random


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


def _s(description: str, enum: list[str] | None = None) -> dict:
    return {"type": "string", "description": description, **({"enum": enum} if enum else {})}


def _i(description: str) -> dict:
    return {"type": "integer", "description": description}


def _arr(description: str, items: dict) -> dict:
    return {"type": "array", "description": description, "items": items}


def _obj(description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "object", "description": description, "properties": properties, "required": required}


PAGING = _obj(
    "Paging of the results. Omit for the first page.",
    {"limit": _i("Items per page, 1 to 50."), "cursor": _s("The next_cursor of the previous page.")},
    [],
)
DATE_RANGE = _obj(
    "Inclusive range of dates, ISO 8601 (YYYY-MM-DD).", {"from": _s("First day."), "to": _s("Last day.")}, ["from"]
)

# Server name -> its tools. Names follow three client conventions: server__tool, mcp__server__tool and server-tool (Mistral's
# tokenizer refuses a '.' in a tool name, so a client serving Ministral maps server.tool to one of these).
SERVERS = {
    "kb": [
        _tool(
            "kb__search_notes",
            "Full-text search over the user's knowledge base of notes. Returns note ids, titles and a short snippet "
            "for each hit, newest first. Use it before kb__read_note when you do not know a note's id.",
            {
                "query": _s("Words to search for."),
                "tags": _arr("Only notes carrying all of these tags.", _s("A tag, without '#'.")),
                "updated": DATE_RANGE,
                "page": PAGING,
            },
            ["query"],
        ),
        _tool(
            "kb__read_note",
            "Read one note in full by its id: title, body in markdown, tags and when it was last changed.",
            {"note_id": _s("The note id, e.g. 'n_4821'.")},
            ["note_id"],
        ),
        _tool(
            "kb__create_note",
            "Create a note. The body is markdown. Tags are created on first use. Returns the new note's id.",
            {
                "title": _s("Title of the note."),
                "body": _s("Body, markdown."),
                "tags": _arr("Tags to attach.", _s("A tag.")),
                "pinned": {"type": "boolean", "description": "Pin the note to the top of the list."},
            },
            ["title", "body"],
        ),
        _tool(
            "kb__append_to_note",
            "Append text to the end of an existing note, after a blank line. Does not change the title or tags.",
            {"note_id": _s("The note id."), "text": _s("Markdown to append.")},
            ["note_id", "text"],
        ),
        _tool(
            "kb__list_tags",
            "List every tag in the knowledge base with the number of notes carrying it.",
            {"page": PAGING},
            [],
        ),
    ],
    "tracker": [
        _tool(
            "tracker__list_projects",
            "List the projects the user can see in the task tracker, with their keys (e.g. 'WEB') and owners.",
            {"archived": {"type": "boolean", "description": "Include archived projects."}, "page": PAGING},
            [],
        ),
        _tool(
            "tracker__list_tasks",
            "List tasks of one project, filtered. Returns task keys (e.g. 'WEB-112'), titles, states and assignees.",
            {
                "project": _s("Project key."),
                "filter": _obj(
                    "Conditions a task must meet; all must hold.",
                    {
                        "state": _arr("States to include.", _s("A state.", ["todo", "in_progress", "review", "done"])),
                        "assignee": _s("User handle, or 'me'."),
                        "labels": _arr("Labels the task must carry.", _s("A label.")),
                        "due": DATE_RANGE,
                    },
                    [],
                ),
                "sort": _s("Sort order.", ["due", "priority", "updated"]),
                "page": PAGING,
            },
            ["project"],
        ),
        _tool(
            "tracker__get_task",
            "Read one task in full: description, comments, history, links and checklist.",
            {"task_key": _s("The task key, e.g. 'WEB-112'.")},
            ["task_key"],
        ),
        _tool(
            "tracker__create_task",
            "Create a task in a project. Priority defaults to 'normal'. The task starts in state 'todo'.",
            {
                "project": _s("Project key."),
                "title": _s("Short title."),
                "description": _s("Markdown description."),
                "priority": _s("Priority.", ["low", "normal", "high", "urgent"]),
                "assignee": _s("User handle."),
                "labels": _arr("Labels.", _s("A label.")),
                "due_date": _s("Due date, YYYY-MM-DD."),
                "checklist": _arr(
                    "Checklist items.",
                    _obj("One item.", {"text": _s("Item text."), "done": {"type": "boolean"}}, ["text"]),
                ),
            },
            ["project", "title"],
        ),
        _tool(
            "tracker__update_task",
            "Change fields of a task. Only the fields given change. Moving to 'done' needs every checklist item done.",
            {
                "task_key": _s("The task key."),
                "changes": _obj(
                    "Fields to change.",
                    {
                        "state": _s("New state.", ["todo", "in_progress", "review", "done"]),
                        "assignee": _s("New assignee handle."),
                        "priority": _s("New priority.", ["low", "normal", "high", "urgent"]),
                        "due_date": _s("New due date, YYYY-MM-DD, or empty to clear."),
                    },
                    [],
                ),
            },
            ["task_key", "changes"],
        ),
        _tool(
            "tracker__add_comment",
            "Add a comment to a task. Mention people with @handle; they are notified.",
            {"task_key": _s("The task key."), "body": _s("Comment, markdown.")},
            ["task_key", "body"],
        ),
    ],
    "drive": [
        _tool(
            "mcp__drive__list_folder",
            "List the files and subfolders of a folder in the user's drive. The root folder's path is '/'.",
            {"path": _s("Folder path, e.g. '/Reports/2027'."), "page": PAGING},
            ["path"],
        ),
        _tool(
            "mcp__drive__find_files",
            "Find files by name or content anywhere in the drive. Returns paths, sizes and modification dates.",
            {
                "query": _s("Words in the name or content."),
                "kind": _s("File kind.", ["document", "spreadsheet", "pdf", "image", "any"]),
                "modified": DATE_RANGE,
            },
            ["query"],
        ),
        _tool(
            "mcp__drive__read_file",
            "Read a text, document or spreadsheet file. Spreadsheets come back as CSV of the first sheet. Files over "
            "1 MB are cut; ask for a range of lines with 'lines' to read further.",
            {
                "path": _s("File path."),
                "lines": _obj(
                    "Line range to read.", {"start": _i("First line, from 1."), "end": _i("Last line.")}, []
                ),
            },
            ["path"],
        ),
        _tool(
            "mcp__drive__write_file",
            "Create or overwrite a text file. Fails if the path is a folder. Returns the file's new size.",
            {"path": _s("File path."), "content": _s("Text to write."), "overwrite": {"type": "boolean"}},
            ["path", "content"],
        ),
        _tool(
            "mcp__drive__share",
            "Share a file or folder with people. Each person gets one role. Sends an email unless notify is false.",
            {
                "path": _s("File or folder path."),
                "people": _arr(
                    "Who gets access.",
                    _obj(
                        "One person.",
                        {"email": _s("Email address."), "role": _s("Access.", ["viewer", "commenter", "editor"])},
                        ["email", "role"],
                    ),
                ),
                "notify": {"type": "boolean", "description": "Email the people. Default true."},
                "message": _s("Optional note in the email."),
            },
            ["path", "people"],
        ),
    ],
    "crm": [
        _tool(
            "crm-find_contacts",
            "Find contacts in the sales CRM by name, company or email. Returns contact ids and their companies.",
            {"query": _s("Name, company or email."), "page": PAGING},
            ["query"],
        ),
        _tool(
            "crm-get_contact",
            "Read one contact: role, company, emails, phone, owner and the last five interactions.",
            {"contact_id": _s("Contact id, e.g. 'c_2207'.")},
            ["contact_id"],
        ),
        _tool(
            "crm-log_interaction",
            "Record a call, meeting or email with a contact. The date defaults to today.",
            {
                "contact_id": _s("Contact id."),
                "kind": _s("What happened.", ["call", "meeting", "email"]),
                "summary": _s("What was said or agreed."),
                "date": _s("YYYY-MM-DD."),
                "follow_up": _obj(
                    "A follow-up to schedule.",
                    {"due_date": _s("YYYY-MM-DD."), "note": _s("What to do.")},
                    ["due_date"],
                ),
            },
            ["contact_id", "kind", "summary"],
        ),
        _tool(
            "crm-list_deals",
            "List open deals, optionally for one owner or stage, with amounts and expected close dates.",
            {
                "owner": _s("Owner handle, or 'me'."),
                "stage": _s("Stage.", ["lead", "qualified", "proposal", "negotiation", "won", "lost"]),
                "min_amount": {"type": "number", "description": "Smallest amount."},
                "page": PAGING,
            },
            [],
        ),
        _tool(
            "crm-update_deal",
            "Move a deal to another stage or change its amount or close date.",
            {
                "deal_id": _s("Deal id, e.g. 'd_318'."),
                "stage": _s("New stage.", ["lead", "qualified", "proposal", "negotiation", "won", "lost"]),
                "amount": {"type": "number", "description": "New amount."},
                "close_date": _s("New expected close date, YYYY-MM-DD."),
                "reason": _s("Why, required when the stage is 'lost'."),
            },
            ["deal_id"],
        ),
    ],
    "metrics": [
        _tool(
            "metrics-query",
            "Query a product metric over time. Returns one value per interval. Filters narrow the events counted.",
            {
                "metric": _s("Metric name.", ["signups", "active_users", "revenue", "churned_accounts", "page_views"]),
                "range": DATE_RANGE,
                "interval": _s("Bucket size.", ["day", "week", "month"]),
                "filters": _arr(
                    "Conditions on event fields.",
                    _obj(
                        "One condition.",
                        {
                            "field": _s("Event field, e.g. 'country' or 'plan'."),
                            "op": _s("Comparison.", ["eq", "neq", "in", "gt", "lt"]),
                            "value": _s("Value; for 'in', values separated by commas."),
                        },
                        ["field", "op", "value"],
                    ),
                ),
            },
            ["metric", "range"],
        ),
        _tool(
            "metrics-list_dashboards",
            "List saved dashboards with their ids and owners.",
            {"owner": _s("Owner handle, or 'me'.")},
            [],
        ),
        _tool(
            "metrics-get_dashboard",
            "Read a dashboard: its charts, each with its metric, filters and latest value.",
            {"dashboard_id": _s("Dashboard id.")},
            ["dashboard_id"],
        ),
    ],
}

# (servers it needs, request, kind): one tool among many, a two-step chain, no tool fits, or a clarifying question.
REQUESTS = [
    (["kb"], "Find my notes about the {topic} and tell me what I decided.", "chain"),
    (["kb"], "Search my notes tagged {tag} that changed since {date}.", "pick"),
    (["kb"], "Create a note titled '{title}' with a checklist: {items}. Tag it {tag} and pin it.", "pick"),
    (["kb"], "Add this to my note about the {topic}: '{line}'", "chain"),
    (["kb"], "Which tags do I use most in my notes?", "pick"),
    (["tracker"], "What's assigned to me in {project} that is due before {date}?", "pick"),
    (["tracker"], "Open the oldest task in review in {project} and tell me what is blocking it.", "chain"),
    (["tracker"], "Create a {priority} task in {project}: '{title}', assign it to {handle}, due {date}.", "pick"),
    (["tracker"], "Move {task} to done and leave a comment thanking {handle}.", "pick"),
    (["tracker"], "Which projects can I see?", "pick"),
    (["tracker"], "Mark the task as done.", "clarify"),
    (["drive"], "What's in my {folder} folder?", "pick"),
    (["drive"], "Find the {doc} spreadsheet and give me its first rows.", "chain"),
    (["drive"], "Share {path} with {email} as an editor, without sending an email.", "pick"),
    (["drive"], "Write a file {path} containing: {line}", "pick"),
    (["drive"], "Share the report with the team.", "clarify"),
    (["crm"], "Log a call with {person} from {company}: {line} Follow up on {date}.", "chain"),
    (["crm"], "Show my open deals in negotiation over {amount}.", "pick"),
    (["crm"], "Mark the {company} deal as lost because {reason}.", "chain"),
    (["crm"], "Who is our contact at {company}, and when did we last speak?", "chain"),
    (["metrics"], "How many signups did we get per week from {country} since {date}?", "pick"),
    (["metrics"], "What's on the {dashboard} dashboard right now?", "chain"),
    (["metrics"], "Compare revenue on the pro plan by month since {date}.", "pick"),
    ([], "Write me a two-line poem about {topic}.", "none"),
    ([], "What is the capital of {country}?", "none"),
    ([], "Thanks, that's everything for today!", "none"),
    ([], "Can you explain what a {concept} is in simple words?", "none"),
    ([], "Send it to them.", "clarify"),
]

# Requests whose call fails by construction (a missing file or note, sharing outside the organisation, an open
# checklist, a reversed date range), so the base answers an isError result; appended after REQUESTS' rows.
FAILING_REQUESTS = [
    (["drive"], "Read /Archive/2025/{doc}.xlsx and summarise it.", "error"),
    (["drive"], "Share {path} with dana@partner-firm.example as a viewer.", "error"),
    (["tracker"], "Move {failing_task} to done.", "error"),
    (["metrics"], "How many signups did we get between 2027-05-01 and 2027-04-01?", "error"),
    (["kb"], "Read note n_0000 and tell me what it says.", "error"),
    (["crm"], "Open contact c_0000 and tell me who it is.", "error"),
]

POOLS = {
    "topic": ["office move", "Q3 budget", "hiring plan", "vendor contract", "offsite agenda", "garden redesign"],
    "tag": ["work", "ideas", "travel", "reading", "home"],
    "date": ["2027-01-10", "2027-02-01", "2027-03-15", "2027-04-30"],
    "title": ["Launch prep", "Packing list", "Q2 review", "Onboarding steps"],
    "items": [
        "book the room, send invites, print badges",
        "passport, chargers, rain jacket",
        "draft, review, publish",
    ],
    "line": [
        "The supplier agreed to deliver on Tuesdays.",
        "Budget approved at the lower figure.",
        "Next review moves to the first Monday of the month.",
    ],
    "project": ["WEB", "OPS", "MOBILE", "DATA"],
    "priority": ["high", "urgent", "low"],
    "handle": ["@lena", "@tomas", "@yuki", "@arjun"],
    "task": ["WEB-112", "OPS-47", "DATA-9", "MOBILE-230"],
    "folder": ["Reports", "Invoices", "Design", "Contracts"],
    "doc": ["quarterly sales", "inventory", "headcount", "travel expenses"],
    "path": ["/Reports/2027/q1-summary.txt", "/Design/brand-notes.md", "/Contracts/notes.txt"],
    "email": ["lena@example.com", "ops-team@example.org", "yuki@example.net"],
    "person": ["Dana Whitfield", "Ravi Menon", "Ines Carvalho"],
    "company": ["Brightline Freight", "Orchard Labs", "Kestrel Foods"],
    "amount": ["10000", "25000", "50000"],
    "reason": ["they chose an in-house tool", "the budget was cut", "the timing slipped a year"],
    "country": ["Brazil", "Japan", "Kenya", "Canada"],
    "dashboard": ["Growth", "Support load", "Revenue"],
    "concept": ["database index", "time zone", "mortgage", "compiler"],
    "failing_task": ["OPS-48", "DATA-12", "WEB-404"],
}


def build_rows(n: int, rng: random.Random, requests: list = REQUESTS) -> list[dict]:
    """n mcp_tool prompts: each declares the tools of 2 to 4 servers (8 to 21 tools), the one its request needs among them."""
    rows = []
    names = list(SERVERS)
    for i in range(n):
        needs, template, _ = requests[i % len(requests)]
        others = [s for s in names if s not in needs]
        servers = needs + rng.sample(others, rng.randint(2, 4) - len(needs))
        rng.shuffle(servers)
        tools = [t for s in servers for t in SERVERS[s]]
        user = template.format(**{k: rng.choice(v) for k, v in POOLS.items() if "{" + k + "}" in template})
        rows.append({"kind": "mcp_tool", "user": user, "tools": tools})
    return rows


def _text(payload) -> dict:
    return {"type": "text", "text": payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)}


def _ids(prefix: str, rng: random.Random, k: int) -> list[str]:
    return [f"{prefix}{rng.randint(1000, 9999)}" for _ in range(k)]


def _result(name: str, args: dict, rng: random.Random):
    """The payload a tool returns, or an Exception-like string for isError."""
    base = name.split("__")[-1].split("-")[-1]
    if base in ("search_notes",):
        return {
            "notes": [
                {"id": i, "title": f"{args.get('query', 'Note').title()} ({k + 1})", "snippet": "…"}
                for k, i in enumerate(_ids("n_", rng, rng.randint(1, 3)))
            ],
            "next_cursor": None,
        }
    if base == "read_note" and args.get("note_id") == "n_0000":
        return "Error: no note with id n_0000"
    if base == "get_contact" and args.get("contact_id") == "c_0000":
        return "Error: no contact with id c_0000"
    if base == "update_task" and args.get("task_key") in POOLS["failing_task"]:
        return "Error: 2 checklist items are not done; finish them before moving the task to done"
    if base == "read_file" and str(args.get("path", "")).startswith("/Archive/"):
        return f"Error: no file at {args.get('path')}"
    if base == "share" and any("partner-firm" in str(p.get("email", "")) for p in args.get("people") or []):
        return "Error: sharing outside the organisation is disabled for this folder"
    if base == "query" and str((args.get("range") or {}).get("from", "")) > str(
        (args.get("range") or {}).get("to") or "9"
    ):
        return "Error: range.from is after range.to"
    if base == "read_note":
        return {
            "id": args.get("note_id"),
            "title": "Meeting notes",
            "tags": ["work"],
            "updated": "2027-02-03",
            "body": "## Decision\nWe go with the second option and revisit in March.\n\n## Open\n- confirm costs",
        }
    if base in ("create_note", "append_to_note", "add_comment", "log_interaction"):
        return {"ok": True, "id": _ids("x_", rng, 1)[0]}
    if base == "list_tags":
        return {"tags": [{"tag": t, "notes": rng.randint(1, 40)} for t in ("work", "ideas", "travel", "home")]}
    if base == "list_projects":
        return {"projects": [{"key": k, "owner": rng.choice(POOLS["handle"])} for k in POOLS["project"]]}
    if base == "list_tasks":
        project = args.get("project", "WEB")
        return {
            "tasks": [
                {
                    "key": f"{project}-{rng.randint(10, 300)}",
                    "title": t,
                    "state": rng.choice(["todo", "in_progress", "review"]),
                    "assignee": "me",
                    "due": rng.choice(POOLS["date"]),
                }
                for t in ("Fix login timeout", "Update pricing page", "Rotate API keys")[: rng.randint(1, 3)]
            ]
        }
    if base == "get_task":
        return {
            "key": args.get("task_key"),
            "title": "Update pricing page",
            "state": "review",
            "blocked_by": "waiting for legal to approve the new terms",
            "comments": 4,
        }
    if base in ("create_task", "update_task"):
        if rng.random() < 0.15:
            return "Error: assignee is not a member of this project"
        return {"ok": True, "key": args.get("task_key") or f"{args.get('project', 'WEB')}-{rng.randint(300, 400)}"}
    if base == "list_folder":
        return {
            "entries": [
                {"name": n, "type": "file", "size": rng.randint(2, 900) * 1024}
                for n in ("summary.txt", "plan.docx", "numbers.xlsx")[: rng.randint(1, 3)]
            ],
            "next_cursor": None,
        }
    if base == "find_files":
        return {
            "files": [
                {
                    "path": f"/Reports/{args.get('query', 'file').replace(' ', '-')}.xlsx",
                    "modified": "2027-02-11",
                    "size": 48211,
                }
            ]
        }
    if base == "read_file":
        if rng.random() < 0.1:
            return f"Error: no file at {args.get('path')}"
        return "region,units,revenue\nnorth,1204,38110\nsouth,988,30022\nwest,1530,47310"
    if base in ("write_file", "share"):
        if base == "share" and rng.random() < 0.15:
            return "Error: sharing outside the organisation is disabled for this folder"
        return {"ok": True, "path": args.get("path")}
    if base == "find_contacts":
        return {
            "contacts": [
                {"id": i, "name": args.get("query", "Contact"), "company": rng.choice(POOLS["company"])}
                for i in _ids("c_", rng, rng.randint(1, 2))
            ]
        }
    if base == "get_contact":
        return {
            "id": args.get("contact_id"),
            "role": "Head of Operations",
            "last_interaction": {"kind": "call", "date": "2027-01-22", "summary": "asked for a revised quote"},
        }
    if base == "list_deals":
        return {
            "deals": [
                {
                    "id": i,
                    "company": rng.choice(POOLS["company"]),
                    "stage": args.get("stage", "proposal"),
                    "amount": rng.randint(8, 90) * 1000,
                }
                for i in _ids("d_", rng, rng.randint(1, 3))
            ]
        }
    if base == "update_deal":
        if args.get("stage") == "lost" and not args.get("reason"):
            return "Error: a reason is required to mark a deal lost"
        return {"ok": True, "deal_id": args.get("deal_id")}
    if base == "query":
        return {
            "metric": args.get("metric"),
            "points": [
                {"start": d, "value": rng.randint(50, 900)} for d in ("2027-01-04", "2027-01-11", "2027-01-18")
            ],
        }
    if base == "list_dashboards":
        return {"dashboards": [{"id": f"db_{k}", "name": n} for k, n in enumerate(POOLS["dashboard"])]}
    if base == "get_dashboard":
        return {
            "id": args.get("dashboard_id"),
            "charts": [
                {"metric": "active_users", "latest": rng.randint(900, 4000)},
                {"metric": "signups", "latest": rng.randint(20, 200)},
            ],
        }
    return f"Error: unknown tool {name}"


def is_mcp_tool(name: str) -> bool:
    return any(t["function"]["name"] == name for tools in SERVERS.values() for t in tools)


def run_mcp_call(name: str, args: dict, rng: random.Random) -> str:
    """The call's result as an MCP client returns it: {"content": [text items], "isError": bool}, as JSON text."""
    payload = _result(name, args, rng)
    error = isinstance(payload, str) and payload.startswith("Error:")
    return json.dumps({"content": [_text(payload)], "isError": error}, ensure_ascii=False)
