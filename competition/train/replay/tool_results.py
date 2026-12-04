"""What a replay episode's tool calls return: evaluate_expression computed, an MCP server's tool in MCP's shape
(mcp_servers.py), every other invented tool a synthetic result built from its arguments, seeded by the call so a rerun returns the same. All of it is made up for training
rows; none of it is presented as real data."""

import ast
import json
import math
import operator
import random

from mcp_servers import is_mcp_tool, run_mcp_call

_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_FUNCTIONS = {"sqrt": math.sqrt, "round": round, "abs": abs, "min": min, "max": max}


def _evaluate(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _evaluate(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        value = _evaluate(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _evaluate(node.left), _evaluate(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 64:
            raise ValueError("exponent too large")
        return _BINARY[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS:
        return _FUNCTIONS[node.func.id](*(_evaluate(a) for a in node.args))
    raise ValueError(f"unsupported expression element {type(node).__name__}")


def evaluate_expression(expression: str) -> dict:
    try:
        value = _evaluate(ast.parse(str(expression).replace("^", "**"), mode="eval"))
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError, OverflowError) as error:
        return {"error": str(error) or type(error).__name__}
    return {"result": round(value, 6) if isinstance(value, float) else value}


def _synthetic(name: str, args: dict, rng: random.Random) -> dict:
    hour = f"{rng.randint(6, 21):02d}:{rng.choice(['00', '15', '30', '45'])}"
    city = args.get("city") or args.get("near") or args.get("origin") or "the city"
    results = {
        "find_recipe": lambda: {
            "recipes": [
                {"title": f"{args.get('ingredient', 'Seasonal')} gratin", "minutes": 35},
                {"title": f"Quick {args.get('ingredient', 'vegetable')} stir-fry", "minutes": rng.randint(15, 25)},
            ]
        },
        "search_library_catalog": lambda: {
            "items": [
                {
                    "title": args.get("query"),
                    "format": args.get("format", "book"),
                    "available": rng.random() < 0.6,
                    "copies": rng.randint(1, 4),
                }
            ]
        },
        "track_parcel": lambda: {
            "status": rng.choice(["in transit", "out for delivery", "held at depot"]),
            "last_scan": f"{city} sorting centre",
            "expected": "in 2 days",
        },
        "get_match_result": lambda: {
            "team": args.get("team"),
            "score": f"{rng.randint(0, 4)}-{rng.randint(0, 4)}",
            "opponent": "the visiting side",
            "played": "yesterday",
        },
        "search_podcasts": lambda: {
            "episodes": [
                {"title": f"{args.get('topic', 'Ideas')}, part {k}", "minutes": rng.randint(20, 70)}
                for k in range(1, 4)
            ]
        },
        "check_hotel_availability": lambda: {
            "hotels": [
                {"name": "Harbour View", "rooms_free": rng.randint(0, 5), "price_per_night": rng.randint(70, 220)}
            ]
        },
        "get_local_time": lambda: {"city": city, "local_time": hour, "utc_offset": f"+{rng.randint(0, 10)}"},
        "define_word": lambda: {"word": args.get("word"), "definition": "a noun; see the usage notes for its sense"},
        "search_files": lambda: {
            "files": [
                {
                    "name": f"{args.get('query', 'document')}.pdf",
                    "folder": args.get("folder", "Home"),
                    "modified": "last week",
                }
            ]
        },
        "create_support_ticket": lambda: {"ticket_id": f"IT-{rng.randint(1000, 9999)}", "status": "open"},
        "list_repo_issues": lambda: {
            "issues": [
                {"number": rng.randint(10, 400), "title": "Crash on startup", "state": args.get("state", "open")}
            ]
        },
        "find_parking": lambda: {
            "spots": [
                {
                    "name": "Central garage",
                    "price_per_hour": round(rng.uniform(1, 4), 2),
                    "walk_minutes": rng.randint(2, 9),
                }
            ]
        },
        "book_fitness_class": lambda: {
            "booked": rng.random() < 0.8,
            "class": args.get("class_name"),
            "time": args.get("time", hour),
        },
        "get_plant_care": lambda: {
            "plant": args.get("plant"),
            "water": "when the top 3 cm of soil is dry",
            "light": "bright, indirect",
        },
        "get_train_times": lambda: {
            "departures": [hour, f"{rng.randint(6, 21):02d}:10"],
            "duration_minutes": rng.randint(40, 240),
        },
        "get_news_headlines": lambda: {
            "headlines": [f"New plans announced on {args.get('topic', 'the topic')}", "Officials respond to questions"]
        },
        "get_movie_showtimes": lambda: {"cinema": "Odeon Central", "times": [hour, "20:45"]},
        "lookup_nutrition": lambda: {
            "food": args.get("food"),
            "grams": args.get("grams", 100),
            "protein_g": round(rng.uniform(2, 25), 1),
            "kcal": rng.randint(60, 600),
        },
        "calculate_loan_payment": lambda: _loan(args),
        "search_jobs": lambda: {
            "jobs": [
                {"title": args.get("title"), "employer": "Northwind Ltd", "location": args.get("location", "remote")}
            ]
        },
        "get_public_holidays": lambda: {
            "holidays": [{"date": "01-01", "name": "New Year's Day"}, {"date": "05-01", "name": "Labour Day"}]
        },
        "check_domain": lambda: {"domain": args.get("domain"), "available": rng.random() < 0.5},
        "get_bus_arrivals": lambda: {
            "stop": args.get("stop_id"),
            "arrivals_in_minutes": sorted(rng.sample(range(1, 30), 3)),
        },
        "find_pharmacy": lambda: {
            "pharmacies": [{"name": "Farmacia Central", "open_now": True, "distance_m": rng.randint(100, 900)}]
        },
        "log_workout": lambda: {"logged": True, "entry_id": rng.randint(100, 999)},
        "get_encyclopedia_summary": lambda: {"topic": args.get("topic"), "summary": "(summary text of the article)"},
        "get_sun_times": lambda: {
            "city": city,
            "sunrise": f"0{rng.randint(5, 8)}:{rng.randint(10, 59)}",
            "sunset": f"{rng.randint(16, 21)}:{rng.randint(10, 59)}",
        },
        "save_note": lambda: {"saved": True, "note_id": rng.randint(100, 999)},
    }
    return results[name]() if name in results else {"status": "ok"}


def _loan(args: dict) -> dict:
    principal, rate, years = float(args["principal"]), float(args["annual_rate"]) / 1200, int(args["years"]) * 12
    payment = principal * rate / (1 - (1 + rate) ** -years) if rate else principal / years
    return {"monthly_payment": round(payment, 2)}


def run_call(name: str, arguments: str, seed: str) -> str:
    """The JSON text a call returns."""
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return json.dumps({"error": "arguments are not valid JSON"})
    if name == "evaluate_expression":
        return json.dumps(evaluate_expression(args.get("expression", "")))
    if is_mcp_tool(name):
        return run_mcp_call(name, args, random.Random(f"{seed}:{name}:{arguments}"))
    try:
        return json.dumps(_synthetic(name, args, random.Random(f"{seed}:{name}:{arguments}")), ensure_ascii=False)
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as error:
        return json.dumps({"error": f"bad arguments: {error}"})
