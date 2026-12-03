"""A built-in function-calling check: invented requests, each with 1-4 OpenAI-format tools and either one exact
expected call or none, and the grader.

Grading: a reply passes when it makes no call where none is expected, or exactly one call naming the expected
function, with every expected argument present and equal (strings folded for case, whitespace and a trailing
'.', '!' or '?'; numbers compared numerically; a tuple in a case lists accepted alternatives) and no argument the
schema does not declare.
"""

import json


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


def _n(description: str, kind: str = "number") -> dict:
    return {"type": kind, "description": description}


TOOLS = {
    t["function"]["name"]: t
    for t in (
        _tool(
            "get_weather",
            "Current weather for a city.",
            {"city": _s("City name only, e.g. 'Lisbon'."), "unit": _s("Temperature unit.", ["celsius", "fahrenheit"])},
            ["city"],
        ),
        _tool(
            "convert_currency",
            "Convert an amount between currencies.",
            {
                "amount": _n("Amount to convert."),
                "from_currency": _s("ISO 4217 code, e.g. 'USD'."),
                "to_currency": _s("ISO 4217 code, e.g. 'EUR'."),
            },
            ["amount", "from_currency", "to_currency"],
        ),
        _tool(
            "send_email",
            "Send an email.",
            {"to": _s("Recipient email address."), "subject": _s("Subject line."), "body": _s("Message body.")},
            ["to", "subject", "body"],
        ),
        _tool(
            "create_calendar_event",
            "Create a calendar event.",
            {
                "title": _s("Event title."),
                "date": _s("Date as YYYY-MM-DD."),
                "time": _s("Start time as HH:MM, 24h."),
                "duration_minutes": _n("Length in minutes.", "integer"),
            },
            ["title", "date", "time"],
        ),
        _tool(
            "set_timer",
            "Start a countdown timer.",
            {"minutes": _n("Timer length in minutes.", "integer"), "label": _s("Optional label.")},
            ["minutes"],
        ),
        _tool(
            "get_stock_price", "Latest price of a stock.", {"ticker": _s("Ticker symbol, e.g. 'AAPL'.")}, ["ticker"]
        ),
        _tool(
            "translate_text",
            "Translate text into another language.",
            {
                "text": _s("Text to translate."),
                "target_language": _s("Target language as an ISO 639-1 code, e.g. 'fr'."),
            },
            ["text", "target_language"],
        ),
        _tool(
            "book_restaurant",
            "Reserve a table.",
            {
                "restaurant": _s("Restaurant name."),
                "date": _s("Date as YYYY-MM-DD."),
                "time": _s("Time as HH:MM, 24h."),
                "party_size": _n("Number of guests.", "integer"),
            },
            ["restaurant", "date", "time", "party_size"],
        ),
        _tool(
            "add_todo",
            "Add an item to the to-do list.",
            {"task": _s("What to do."), "priority": _s("Priority.", ["low", "medium", "high"])},
            ["task"],
        ),
        _tool(
            "search_flights",
            "Search one-way flights.",
            {
                "origin": _s("Origin IATA airport code."),
                "destination": _s("Destination IATA airport code."),
                "date": _s("Departure date as YYYY-MM-DD."),
                "passengers": _n("Number of passengers.", "integer"),
            },
            ["origin", "destination", "date"],
        ),
        _tool(
            "set_thermostat",
            "Set the home thermostat.",
            {"temperature_c": _n("Target temperature in Celsius."), "room": _s("Room name.")},
            ["temperature_c"],
        ),
        _tool(
            "play_music",
            "Play music.",
            {
                "query": _s("Song, artist or playlist to play."),
                "shuffle": {"type": "boolean", "description": "Shuffle."},
            },
            ["query"],
        ),
        _tool(
            "get_directions",
            "Route between two places.",
            {
                "origin": _s("Start place."),
                "destination": _s("End place."),
                "mode": _s("Travel mode.", ["driving", "walking", "cycling", "transit"]),
            },
            ["origin", "destination"],
        ),
        _tool(
            "convert_units",
            "Convert a value between units of measure.",
            {
                "value": _n("Value to convert."),
                "from_unit": _s("Source unit, e.g. 'km'."),
                "to_unit": _s("Target unit, e.g. 'mi'."),
            },
            ["value", "from_unit", "to_unit"],
        ),
        _tool(
            "lookup_order", "Look up an online order by its number.", {"order_id": _s("Order number.")}, ["order_id"]
        ),
        _tool(
            "create_reminder",
            "Create a reminder.",
            {"text": _s("Reminder text."), "datetime": _s("When, as YYYY-MM-DDTHH:MM.")},
            ["text", "datetime"],
        ),
    )
}


def _case(cid: str, prompt: str, tools: list[str], name: str | None = None, **arguments) -> dict:
    expected = {"name": name, "arguments": arguments} if name else None
    return {"id": cid, "prompt": prompt, "tools": tools, "expected": expected}


CASES = [
    _case(
        "weather_basic", "What's the weather like in Lisbon right now?", ["get_weather"], "get_weather", city="Lisbon"
    ),
    _case(
        "weather_unit",
        "Tell me the current temperature in Denver in fahrenheit.",
        ["get_weather", "set_timer"],
        "get_weather",
        city="Denver",
        unit="fahrenheit",
    ),
    _case(
        "weather_pick",
        "Is it raining in Osaka at the moment?",
        ["get_stock_price", "get_weather", "send_email"],
        "get_weather",
        city="Osaka",
    ),
    _case(
        "currency_basic",
        "Convert 250 US dollars to euros.",
        ["convert_currency"],
        "convert_currency",
        amount=250,
        from_currency="USD",
        to_currency="EUR",
    ),
    _case(
        "currency_decimal",
        "How many Japanese yen is 19.99 British pounds?",
        ["convert_currency", "get_weather"],
        "convert_currency",
        amount=19.99,
        from_currency="GBP",
        to_currency="JPY",
    ),
    _case(
        "email_basic",
        "Email bob@example.com with the subject 'Lunch' and the body 'Are we still on for noon?'",
        ["send_email"],
        "send_email",
        to="bob@example.com",
        subject="Lunch",
        body="Are we still on for noon?",
    ),
    _case(
        "email_pick",
        "Send an email to ana.ruiz@example.org, subject 'Invoice 4471', body 'Paid today.'",
        ["add_todo", "send_email", "create_reminder"],
        "send_email",
        to="ana.ruiz@example.org",
        subject="Invoice 4471",
        body="Paid today.",
    ),
    _case(
        "event_basic",
        "Put 'Dentist' on my calendar for 2026-12-14 at 09:30.",
        ["create_calendar_event"],
        "create_calendar_event",
        title="Dentist",
        date="2026-12-14",
        time="09:30",
    ),
    _case(
        "event_duration",
        "Schedule a 45 minute meeting called 'Budget review' on 2027-01-08 at 14:00.",
        ["create_calendar_event", "send_email"],
        "create_calendar_event",
        title="Budget review",
        date="2027-01-08",
        time="14:00",
        duration_minutes=45,
    ),
    _case("timer_basic", "Set a timer for 12 minutes.", ["set_timer"], "set_timer", minutes=12),
    _case(
        "timer_label",
        "Start a 7 minute timer labelled 'eggs'.",
        ["set_timer", "play_music"],
        "set_timer",
        minutes=7,
        label="eggs",
    ),
    _case(
        "stock_basic",
        "What's NVIDIA trading at? The ticker is NVDA.",
        ["get_stock_price"],
        "get_stock_price",
        ticker="NVDA",
    ),
    _case(
        "stock_pick",
        "Get me the latest share price for ticker MSFT.",
        ["get_weather", "convert_currency", "get_stock_price"],
        "get_stock_price",
        ticker="MSFT",
    ),
    _case(
        "translate_basic",
        "Translate 'Where is the train station?' into German.",
        ["translate_text"],
        "translate_text",
        text="Where is the train station?",
        target_language="de",
    ),
    _case(
        "translate_pick",
        "Translate the sentence 'Good morning, everyone' into Spanish.",
        ["translate_text", "send_email"],
        "translate_text",
        text="Good morning, everyone",
        target_language="es",
    ),
    _case(
        "restaurant_basic",
        "Book a table for 4 at Casa Lupo on 2026-12-20 at 19:30.",
        ["book_restaurant"],
        "book_restaurant",
        restaurant="Casa Lupo",
        date="2026-12-20",
        time="19:30",
        party_size=4,
    ),
    _case(
        "restaurant_pick",
        "Reserve Nori Bar for two people on 2027-02-14 at 20:00.",
        ["book_restaurant", "create_calendar_event", "get_directions"],
        "book_restaurant",
        restaurant="Nori Bar",
        date="2027-02-14",
        time="20:00",
        party_size=2,
    ),
    _case(
        "todo_basic",
        "Add 'renew passport' to my to-do list.",
        ["add_todo"],
        "add_todo",
        task=("renew passport", "renew my passport"),
    ),
    _case(
        "todo_priority",
        "Add a high priority to-do: call the landlord.",
        ["add_todo", "create_reminder"],
        "add_todo",
        task=("call the landlord", "call landlord"),
        priority="high",
    ),
    _case(
        "flight_basic",
        "Find flights from LHR to JFK on 2027-03-02.",
        ["search_flights"],
        "search_flights",
        origin="LHR",
        destination="JFK",
        date="2027-03-02",
    ),
    _case(
        "flight_passengers",
        "Search one-way flights for 3 passengers from MAD to CDG on 2027-04-11.",
        ["search_flights", "book_restaurant"],
        "search_flights",
        origin="MAD",
        destination="CDG",
        date="2027-04-11",
        passengers=3,
    ),
    _case(
        "thermostat_basic",
        "Set the thermostat to 21.5 degrees Celsius.",
        ["set_thermostat"],
        "set_thermostat",
        temperature_c=21.5,
    ),
    _case(
        "thermostat_room",
        "Make the bedroom 19 degrees Celsius.",
        ["set_thermostat", "play_music"],
        "set_thermostat",
        temperature_c=19,
        room=("bedroom", "the bedroom"),
    ),
    _case("music_basic", "Play some Miles Davis.", ["play_music"], "play_music", query="Miles Davis"),
    _case(
        "music_shuffle",
        "Shuffle my 'Morning Run' playlist.",
        ["play_music", "set_timer"],
        "play_music",
        query=("Morning Run", "Morning Run playlist"),
        shuffle=True,
    ),
    _case(
        "directions_mode",
        "How do I get from Alexanderplatz to Tempelhof by bike?",
        ["get_directions"],
        "get_directions",
        origin=("Alexanderplatz", "Alexanderplatz, Berlin"),
        destination=("Tempelhof", "Tempelhof, Berlin"),
        mode="cycling",
    ),
    _case(
        "directions_pick",
        "Give me walking directions from the Louvre to the Eiffel Tower.",
        ["get_weather", "get_directions", "search_flights"],
        "get_directions",
        origin=("Louvre", "the Louvre", "Louvre Museum", "Louvre Museum, Paris"),
        destination=("Eiffel Tower", "the Eiffel Tower", "Eiffel Tower, Paris"),
        mode="walking",
    ),
    _case(
        "units_basic",
        "Convert 42 kilometers to miles.",
        ["convert_units"],
        "convert_units",
        value=42,
        from_unit=("km", "kilometers", "kilometer"),
        to_unit=("mi", "miles", "mile"),
    ),
    _case(
        "units_pick",
        "How many pounds is 3.5 kg?",
        ["convert_currency", "convert_units"],
        "convert_units",
        value=3.5,
        from_unit=("kg", "kilograms", "kilogram"),
        to_unit=("lb", "lbs", "pounds", "pound"),
    ),
    _case("order_basic", "Where is my order 88-1042-K?", ["lookup_order"], "lookup_order", order_id="88-1042-K"),
    _case(
        "order_pick",
        "Check the status of order number 559310.",
        ["send_email", "lookup_order", "add_todo"],
        "lookup_order",
        order_id="559310",
    ),
    _case(
        "reminder_basic",
        "Remind me to water the plants on 2026-12-09 at 18:00.",
        ["create_reminder"],
        "create_reminder",
        text=("water the plants", "water plants"),
        datetime=("2026-12-09T18:00", "2026-12-09T18:00:00"),
    ),
    _case(
        "reminder_pick",
        "Set a reminder 'pay rent' for 2027-01-01 at 08:00.",
        ["create_reminder", "add_todo", "create_calendar_event", "set_timer"],
        "create_reminder",
        text="pay rent",
        datetime=("2027-01-01T08:00", "2027-01-01T08:00:00"),
    ),
    _case("none_math", "What is 17 times 23?", ["get_weather", "convert_currency"]),
    _case("none_knowledge", "Who wrote the novel 'Pride and Prejudice'?", ["get_stock_price", "translate_text"]),
    _case("none_chitchat", "Thanks, that's all I needed!", ["send_email", "add_todo"]),
    _case("none_unrelated_tool", "Write a two-line poem about autumn.", ["get_weather"]),
    _case("none_definition", "In one sentence, what does a thermostat do?", ["set_thermostat"]),
    _case("none_advice", "Any tips for sleeping better on long flights?", ["search_flights", "set_timer"]),
    _case("none_explain", "Explain what an exchange rate is in plain words.", ["convert_currency"]),
]


def build_request(case: dict) -> tuple[list[dict], list[dict]]:
    """The messages and tool schemas sent for ``case``; raises on a tool the library does not define."""
    return [{"role": "user", "content": case["prompt"]}], [TOOLS[name] for name in case["tools"]]


def parse_call(call: dict) -> tuple[str, dict] | None:
    """(name, arguments) of one OpenAI tool call, or None when its name or JSON-object arguments are unreadable."""
    function = call.get("function") if isinstance(call, dict) else None
    if not isinstance(function, dict) or not isinstance(function.get("name"), str):
        return None
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError:
            return None
    return (function["name"], arguments) if isinstance(arguments, dict) else None


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold().rstrip(".!?")


def values_match(expected, actual) -> bool:
    if isinstance(expected, tuple):
        return any(values_match(option, actual) for option in expected)
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    if isinstance(expected, (int, float)):
        return isinstance(actual, (int, float)) and float(expected) == float(actual)
    if isinstance(expected, str):
        return isinstance(actual, str) and _fold(expected) == _fold(actual)
    raise TypeError(f"expected value {expected!r} has no comparison rule")


def grade(case: dict, tool_calls: list[dict]) -> dict:
    """Verdict for one reply: correct, whether any call parsed, and the first reason it failed."""
    parsed = [parse_call(c) for c in tool_calls]
    readable = [p for p in parsed if p is not None]
    expected = case["expected"]
    verdict = {
        "id": case["id"],
        "expects_call": expected is not None,
        "n_calls": len(tool_calls),
        "parseable": bool(readable) and len(readable) == len(parsed),
    }
    if expected is None:
        return {**verdict, "correct": not tool_calls, "reason": "called a tool" if tool_calls else None}
    if not tool_calls:
        return {**verdict, "correct": False, "reason": "no call"}
    if not verdict["parseable"]:
        return {**verdict, "correct": False, "reason": "unparseable call"}
    if len(readable) > 1:
        return {**verdict, "correct": False, "reason": "more than one call"}
    name, arguments = readable[0]
    if name != expected["name"]:
        return {**verdict, "correct": False, "reason": f"wrong function {name}"}
    declared = TOOLS[name]["function"]["parameters"]["properties"]
    undeclared = sorted(set(arguments) - declared.keys())
    if undeclared:
        return {**verdict, "correct": False, "reason": f"undeclared arguments {undeclared}"}
    for key, value in expected["arguments"].items():
        if key not in arguments:
            return {**verdict, "correct": False, "reason": f"missing {key}"}
        if not values_match(value, arguments[key]):
            return {**verdict, "correct": False, "reason": f"{key}={arguments[key]!r}"}
    return {**verdict, "correct": True, "reason": None}


def aggregate(graded: list[dict]) -> dict:
    """Accuracy overall and split by whether a call was expected; parseable rate over the call-expected cases."""
    calls = [g for g in graded if g["expects_call"]]
    nones = [g for g in graded if not g["expects_call"]]

    def share(rows, key):
        return sum(r[key] for r in rows) / len(rows) if rows else None

    return {
        "n_cases": len(graded),
        "accuracy": share(graded, "correct"),
        "call_accuracy": share(calls, "correct"),
        "no_call_accuracy": share(nones, "correct"),
        "parseable_rate": share(calls, "parseable"),
        "n_expect_call": len(calls),
        "n_expect_none": len(nones),
    }
