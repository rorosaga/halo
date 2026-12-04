"""Self-replay prompts: general requests the base model answers, so SFT keeps its tool calls and plain chat.

Seeded templates, no model calls. Kinds: tool (a request one declared tool fits), no_tool (tools declared, none fits),
format (an answer under a checkable constraint), math (a word problem), general (a short question or multiple
choice), math_tool (a word problem with an arithmetic tool declared; sample_base.py runs the calls), long_form (prose
of several hundred words, kept only where the base finishes it), mcp_tool (tools as an MCP client passes them:
mcp_servers.py). No tool name or domain of competition/eval/general/toolcall_check.py is used, so the check stays unseen.

  python competition/train/replay/build_prompts.py OUT.jsonl [--seed 0] [--tool 240] [--no_tool 60] [--format 150]
      [--math 75] [--general 75] [--math_tool 200] [--long_form 260] [--mcp_tool 150] [--mcp_error 30] [--mcp_retry 54] [--mcp_retry2 40]
"""

import argparse
import json
import random
import sys
from collections import Counter

import mcp_servers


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


def _n(description: str, kind: str = "integer") -> dict:
    return {"type": kind, "description": description}


def _b(description: str) -> dict:
    return {"type": "boolean", "description": description}


CITIES = ["Lisbon", "Osaka", "Nairobi", "Montreal", "Krakow", "Valparaiso", "Ghent", "Hobart", "Izmir", "Bergen"]
DATES = ["2027-01-14", "next Friday", "March 3rd", "tomorrow", "the 22nd of February", "this Saturday"]

# Each tool: its schema and the requests it answers, slots filled from the pools beside them.
TOOLS = [
    (
        _tool(
            "find_recipe",
            "Find recipes by main ingredient.",
            {
                "ingredient": _s("Main ingredient."),
                "max_minutes": _n("Longest total cooking time in minutes."),
                "diet": _s("Dietary need.", ["vegetarian", "vegan", "gluten-free", "none"]),
            },
            ["ingredient"],
        ),
        [
            "Anything quick I can cook with {food}? Under {m} minutes please.",
            "Find me a {diet} recipe that uses {food}.",
            "I have a lot of {food} left. What could I make with it?",
            "¿Me buscas una receta con {food} que tarde menos de {m} minutos?",
        ],
        {
            "food": ["leeks", "chickpeas", "salmon", "aubergine", "buckwheat", "tofu", "pumpkin"],
            "m": ["20", "30", "45"],
            "diet": ["vegan", "gluten-free", "vegetarian"],
        },
    ),
    (
        _tool(
            "search_library_catalog",
            "Search the public library's catalogue.",
            {
                "query": _s("Title, author or subject."),
                "format": _s("Item format.", ["book", "ebook", "audiobook"]),
                "available_only": _b("Only items not on loan."),
            },
            ["query"],
        ),
        [
            "Does the library have {book} as an {fmt}?",
            "Search the catalogue for books about {subject} that are available right now.",
            "Is there any copy of {book} I could borrow today?",
        ],
        {
            "book": ["'The Remains of the Day'", "'Pedro Paramo'", "'The Overstory'", "'Solaris'"],
            "fmt": ["ebook", "audiobook"],
            "subject": ["beekeeping", "Byzantine history", "sourdough baking", "orbital mechanics"],
        },
    ),
    (
        _tool(
            "track_parcel",
            "Status of a parcel from its tracking number.",
            {
                "tracking_number": _s("The tracking number."),
                "carrier": _s("Carrier.", ["dhl", "ups", "fedex", "post"]),
            },
            ["tracking_number"],
        ),
        [
            "Where is my parcel {code}?",
            "Can you check {carrier} tracking {code} for me?",
            "Wo ist mein Paket? Die Sendungsnummer ist {code}.",
        ],
        {
            "code": ["JD014600006281", "1Z999AA10123456784", "RR123456785GB", "7489 2211 0045"],
            "carrier": ["DHL", "UPS"],
        },
    ),
    (
        _tool(
            "get_match_result",
            "Latest result or score of a team's match.",
            {"team": _s("Team name."), "competition": _s("League or cup, if known.")},
            ["team"],
        ),
        [
            "How did {team} do last night?",
            "What was the score in the last {team} game?",
            "Did {team} win in the {comp}?",
        ],
        {"team": ["Celtic", "Boca Juniors", "the Melbourne Storm", "Benfica"], "comp": ["cup", "league"]},
    ),
    (
        _tool(
            "search_podcasts",
            "Search podcast episodes by topic.",
            {"topic": _s("Topic to search."), "max_results": _n("How many episodes to return.")},
            ["topic"],
        ),
        ["Find me {k} podcast episodes about {topic}.", "Any good podcasts on {topic}?"],
        {"k": ["3", "5"], "topic": ["urban planning", "the history of chess", "volcanoes", "personal finance"]},
    ),
    (
        _tool(
            "check_hotel_availability",
            "Free rooms in a city for given dates.",
            {
                "city": _s("City."),
                "check_in": _s("Check-in date."),
                "nights": _n("Number of nights."),
                "guests": _n("Number of guests."),
            },
            ["city", "check_in", "nights"],
        ),
        [
            "Are there hotel rooms in {city} from {date} for {n} nights?",
            "We're {g} people looking for a hotel in {city}, {n} nights from {date}.",
        ],
        {"city": CITIES, "date": DATES, "n": ["2", "3", "5"], "g": ["2", "4"]},
    ),
    (
        _tool("get_local_time", "Current local time in a city.", {"city": _s("City.")}, ["city"]),
        ["What time is it in {city} right now?", "Is it still morning in {city}?", "Quelle heure est-il à {city} ?"],
        {"city": CITIES},
    ),
    (
        _tool(
            "define_word",
            "Dictionary definition of a word.",
            {"word": _s("The word."), "language": _s("Language of the word.")},
            ["word"],
        ),
        ["What does '{word}' mean?", "Look up the definition of {word}.", "Define '{word}' for me."],
        {"word": ["petrichor", "sonder", "apophenia", "liminal", "saudade", "hygge"]},
    ),
    (
        _tool(
            "search_files",
            "Search the user's documents.",
            {
                "query": _s("Words to search for."),
                "folder": _s("Folder to search in."),
                "file_type": _s("File type.", ["pdf", "doc", "sheet", "any"]),
            },
            ["query"],
        ),
        ["Find the {doc} in my {folder} folder.", "Where did I save the {doc}? It was a PDF."],
        {
            "doc": ["lease agreement", "tax summary", "insurance claim", "conference poster"],
            "folder": ["Work", "Home"],
        },
    ),
    (
        _tool(
            "create_support_ticket",
            "Open a ticket with IT support.",
            {
                "subject": _s("Short subject."),
                "priority": _s("Priority.", ["low", "normal", "high"]),
                "description": _s("What is wrong."),
            },
            ["subject", "description"],
        ),
        ["Open an IT ticket: {issue}.", "Please log a {prio} priority ticket, {issue}."],
        {
            "issue": [
                "my laptop won't connect to the VPN",
                "the printer on floor 3 jams",
                "I can't open shared drives",
            ],
            "prio": ["high", "low"],
        },
    ),
    (
        _tool(
            "list_repo_issues",
            "List issues of a code repository.",
            {
                "repo": _s("owner/name of the repository."),
                "state": _s("Issue state.", ["open", "closed", "all"]),
                "label": _s("Only issues with this label."),
            },
            ["repo"],
        ),
        ["Show me the open issues in {repo}.", "Which issues labelled {label} are in {repo}?"],
        {"repo": ["acme/widgets", "lab/terrain-sim", "octo/notes-app"], "label": ["bug", "good first issue"]},
    ),
    (
        _tool(
            "find_parking",
            "Parking places near an address.",
            {"near": _s("Address or landmark."), "max_price_per_hour": _n("Highest hourly price.", "number")},
            ["near"],
        ),
        ["Where can I park near {place}?", "Find parking near {place} under {p} an hour."],
        {"place": ["the central station", "the cathedral", "the football stadium"], "p": ["2", "3.5"]},
    ),
    (
        _tool(
            "book_fitness_class",
            "Book a place in a gym class.",
            {"class_name": _s("Class name."), "date": _s("Date."), "time": _s("Start time, 24h.")},
            ["class_name", "date"],
        ),
        ["Book me into {cls} on {date} at {t}.", "Can you reserve a spot in the {cls} class {date}?"],
        {"cls": ["spin", "yoga", "pilates", "boxing"], "date": DATES, "t": ["07:00", "18:30"]},
    ),
    (
        _tool("get_plant_care", "Care guide for a house plant.", {"plant": _s("Plant name.")}, ["plant"]),
        ["How often should I water my {plant}?", "My {plant} has yellow leaves, what does it need?"],
        {"plant": ["monstera", "fiddle-leaf fig", "snake plant", "calathea"]},
    ),
    (
        _tool(
            "get_train_times",
            "Train departures between two stations.",
            {"origin": _s("From."), "destination": _s("To."), "date": _s("Travel date.")},
            ["origin", "destination"],
        ),
        ["When are the trains from {a} to {b} {date}?", "Next train from {a} to {b}?"],
        {"a": ["Ghent", "Bergen", "Krakow"], "b": ["Brussels", "Oslo", "Warsaw"], "date": DATES},
    ),
    (
        _tool(
            "get_news_headlines",
            "Top headlines on a topic.",
            {"topic": _s("Topic."), "country": _s("Two-letter country code.")},
            ["topic"],
        ),
        ["What are today's headlines about {topic}?", "Any news on {topic} in {country}?"],
        {"topic": ["renewable energy", "space launches", "public transport"], "country": ["Canada", "Kenya", "Chile"]},
    ),
    (
        _tool(
            "get_movie_showtimes",
            "Cinema showtimes for a film.",
            {"movie": _s("Film title."), "city": _s("City."), "date": _s("Date.")},
            ["movie", "city"],
        ),
        ["When is {movie} showing in {city} {date}?", "Is {movie} on anywhere in {city}?"],
        {"movie": ["'The Quiet Shore'", "'Paper Kites'", "'Northbound'"], "city": CITIES, "date": DATES},
    ),
    (
        _tool(
            "lookup_nutrition",
            "Nutrition facts for a food.",
            {"food": _s("Food."), "grams": _n("Portion in grams.")},
            ["food"],
        ),
        ["How much protein is in {g} g of {food}?", "Nutrition facts for {food}, please."],
        {"food": ["lentils", "greek yogurt", "almonds", "brown rice"], "g": ["100", "150", "250"]},
    ),
    (
        _tool(
            "calculate_loan_payment",
            "Monthly payment of a fixed-rate loan.",
            {
                "principal": _n("Amount borrowed.", "number"),
                "annual_rate": _n("Yearly interest rate in percent.", "number"),
                "years": _n("Term in years."),
            },
            ["principal", "annual_rate", "years"],
        ),
        ["What would the monthly payment be on {p} borrowed at {r}% over {y} years?"],
        {"p": ["250000", "18000", "95000"], "r": ["3.9", "5.25", "7"], "y": ["5", "20", "30"]},
    ),
    (
        _tool(
            "search_jobs",
            "Search job listings.",
            {"title": _s("Job title."), "location": _s("City or region."), "remote": _b("Remote roles only.")},
            ["title"],
        ),
        ["Find {job} jobs in {city}.", "Any remote {job} positions open?"],
        {"job": ["data analyst", "nurse", "electrician", "UX designer"], "city": CITIES},
    ),
    (
        _tool(
            "get_public_holidays",
            "Public holidays of a country in a year.",
            {"country": _s("Country."), "year": _n("Year.")},
            ["country"],
        ),
        ["What are the public holidays in {country} in {year}?", "Is there a bank holiday in {country} in May?"],
        {"country": ["Portugal", "Japan", "Mexico", "Norway"], "year": ["2027", "2028"]},
    ),
    (
        _tool("check_domain", "Whether a web domain is free to register.", {"domain": _s("Domain name.")}, ["domain"]),
        ["Is {d} still available?", "Can I register {d}?"],
        {"d": ["quietharbor.io", "bakeryonmain.com", "tinyorbit.dev"]},
    ),
    (
        _tool("get_bus_arrivals", "Next buses at a stop.", {"stop_id": _s("Stop code.")}, ["stop_id"]),
        ["When's the next bus at stop {s}?", "Buses due at {s}?"],
        {"s": ["4417", "B22", "STN-08"]},
    ),
    (
        _tool(
            "find_pharmacy",
            "Pharmacies near a place.",
            {"near": _s("Address or area."), "open_now": _b("Only pharmacies open now.")},
            ["near"],
        ),
        ["Is there a pharmacy open now near {place}?", "Nearest pharmacy to {place}?"],
        {"place": ["the old town", "Rua Augusta", "the university campus"]},
    ),
    (
        _tool(
            "log_workout",
            "Add a workout to the user's training log.",
            {"activity": _s("Activity."), "minutes": _n("Duration in minutes."), "date": _s("Date.")},
            ["activity", "minutes"],
        ),
        ["Log a {m}-minute {act} for today.", "Add {act}, {m} minutes, to my log."],
        {"act": ["run", "swim", "bike ride", "rowing session"], "m": ["25", "40", "60"]},
    ),
    (
        _tool(
            "get_encyclopedia_summary",
            "Short encyclopedia summary of a topic.",
            {"topic": _s("Topic."), "language": _s("Language code of the summary.")},
            ["topic"],
        ),
        ["Give me the encyclopedia summary of {topic}.", "Look up {topic} in the encyclopedia."],
        {"topic": ["the Hanseatic League", "tardigrades", "the Antikythera mechanism", "Ada Lovelace"]},
    ),
    (
        _tool(
            "get_sun_times",
            "Sunrise and sunset for a city and date.",
            {"city": _s("City."), "date": _s("Date.")},
            ["city"],
        ),
        ["When is sunset in {city} {date}?", "What time does the sun rise in {city} {date}?"],
        {"city": CITIES, "date": DATES},
    ),
    (
        _tool(
            "save_note",
            "Save a note to the user's notebook.",
            {"title": _s("Note title."), "body": _s("Note text."), "tags": {"type": "array", "items": _s("A tag.")}},
            ["title", "body"],
        ),
        ["Save a note called '{title}': {body}.", "Note this down under '{title}': {body}."],
        {
            "title": ["Garage", "Gift ideas", "Book club"],
            "body": ["the spare key is in the blue tin", "a fountain pen for Sam", "next pick is 'Solaris'"],
        },
    ),
]

# The arithmetic tool the math_tool episodes call; sample_base.py evaluates it.
CALCULATOR = _tool(
    "evaluate_expression",
    "Evaluate an arithmetic expression: numbers, + - * / // % **, parentheses, sqrt, round, abs, min, max.",
    {"expression": _s("The expression, e.g. '(48 * 4) * 8'.")},
    ["expression"],
)

NO_TOOL_REQUESTS = [
    "Thanks, that's all for now!",
    "Can you explain what a prime number is?",
    "Write a two-line poem about autumn.",
    "What's the difference between weather and climate?",
    "Hi! How are you today?",
    "Summarise the plot of Romeo and Juliet in one sentence.",
    "What is 17 times 23?",
    "Give me three tips for a job interview.",
    "Why is the sky blue?",
    "Tell me a short joke about cats.",
    "How do I say 'good morning' in Italian?",
    "What's a good name for a grey kitten?",
    "Merci beaucoup pour ton aide !",
    "Explain recursion to a ten-year-old.",
    "Rewrite this more politely: 'send me the file now'.",
]

FORMAT_TOPICS = [
    "how vaccines train the immune system",
    "why bread rises",
    "the causes of the French Revolution",
    "how a bicycle stays upright",
    "what a black hole is",
    "how to start a vegetable garden",
    "the water cycle",
    "why cats purr",
    "how credit scores work",
    "the rules of chess for a beginner",
    "how tides work",
    "the benefits of regular sleep",
    "how a compiler works",
    "the history of the printing press",
    "why leaves change colour in autumn",
    "how to prepare for a marathon",
    "what inflation is",
    "how bees make honey",
    "the main ideas of stoicism",
    "how solar panels make electricity",
]

FORMAT_CONSTRAINTS = [
    "Answer in exactly {n} bullet points.",
    "Use fewer than {w} words.",
    "Write it all in lowercase letters.",
    "Do not use any commas.",
    "End your answer with the exact sentence 'Hope this helps.'",
    "Give a title wrapped in double angle brackets, like <<title>>.",
    "Answer in {n} paragraphs separated by the markdown divider ***.",
    "Include the keywords '{k1}' and '{k2}'.",
    "Wrap your whole answer in double quotation marks.",
    "Answer in valid JSON with the keys 'summary' and 'details'.",
    "Write your answer in {lang}, no other language.",
    "Start your answer with the word '{start}'.",
    "Highlight at least {n} sections with markdown, like *highlighted section*.",
    "Write it in capital letters only.",
    "Finish with a postscript starting with P.S.",
]

FORMAT_PROMPTS = ["Explain {topic}.", "Write a short note on {topic}.", "Describe {topic} for a newcomer."]

MATH_TEMPLATES = [
    (
        "A baker makes {a} loaves a day and sells them at {p} each. How much does she earn in {d} days?",
        ("a", 20, 90),
        ("p", 2, 6),
        ("d", 3, 14),
    ),
    (
        "A train travels {a} km at {p} km/h, then {d} km at 60 km/h. How long does the trip take in total?",
        ("a", 60, 240),
        ("p", 80, 120),
        ("d", 30, 120),
    ),
    (
        "A shirt costs {a} and is discounted by {p}%. Then {d}% tax is added. What is the final price?",
        ("a", 20, 120),
        ("p", 10, 40),
        ("d", 5, 21),
    ),
    (
        "Tom has {a} marbles. He gives a third to his sister and then buys {p} more. "
        "He shares them equally among {d} friends. How many does each friend get?",
        ("a", 30, 90),
        ("p", 2, 20),
        ("d", 2, 6),
    ),
    (
        "A rectangular garden is {a} m long and {p} m wide. A path {d} m wide runs all around it outside. "
        "What is the area of the path?",
        ("a", 8, 30),
        ("p", 5, 20),
        ("d", 1, 3),
    ),
    (
        "A tank holds {a} litres. One pipe fills it in {p} hours and another empties it in {d} hours. "
        "If both are open, how long does it take to fill the empty tank?",
        ("a", 100, 900),
        ("p", 2, 6),
        ("d", 7, 15),
    ),
    (
        "In a class of {a} students, {p}% play football and {d} play no sport. "
        "Everyone else plays basketball. How many play basketball?",
        ("a", 20, 40),
        ("p", 20, 50),
        ("d", 1, 6),
    ),
    (
        "Ana saves {a} a week. Her bike costs {p}. She already has {d}. How many weeks until she can buy it?",
        ("a", 5, 25),
        ("p", 150, 600),
        ("d", 10, 100),
    ),
]

OPEN_QUESTIONS = [
    "What is photosynthesis?",
    "Who wrote 'One Hundred Years of Solitude'?",
    "What are the main differences between TCP and UDP?",
    "How many bones are in the adult human body?",
    "What does a central bank do?",
    "Why do we have leap years?",
    "What is the difference between a virus and a bacterium?",
    "How does a refrigerator keep food cold?",
    "What is the capital of Mongolia, and what is it known for?",
    "What is the Pythagorean theorem?",
    "Explain what an API is in two sentences.",
    "Why is the Dead Sea so salty?",
    "What are the three branches of government in many democracies?",
    "What is a haiku?",
    "How do noise-cancelling headphones work?",
    "What causes earthquakes?",
    "Qu'est-ce que la photosynthèse ?",
    "¿Por qué el cielo es azul?",
    "Was ist der Unterschied zwischen Wetter und Klima?",
    "What is the boiling point of water at the top of a high mountain, and why?",
    "Who painted 'The Starry Night'?",
    "What is compound interest?",
    "Name three renewable energy sources.",
    "What does DNA stand for and what does it do?",
    "How long does light from the Sun take to reach Earth?",
    "What is the difference between 'affect' and 'effect'?",
    "Write a haiku about the sea.",
    "Give me a short packing list for a weekend hike.",
    "Suggest a polite way to decline a meeting invitation.",
    "What is a balanced diet?",
    "How do I convert a recipe for 4 people to 6 people?",
    "Write a Python function that reverses a string.",
    "What is the median of 3, 9, 4, 7 and 12?",
    "Explain the offside rule in football briefly.",
    "What is machine learning, in one paragraph?",
    "List the planets of the solar system in order.",
    "What is the main cause of the seasons on Earth?",
    "How do you make a cup of green tea properly?",
    "What is a sonnet?",
    "Translate 'Where is the library?' into Spanish.",
]

MULTIPLE_CHOICE = [
    ("Which gas do plants absorb from the air?", ["Oxygen", "Carbon dioxide", "Nitrogen", "Helium"]),
    ("Which planet is known as the Red Planet?", ["Venus", "Jupiter", "Mars", "Mercury"]),
    ("What is the largest ocean on Earth?", ["Atlantic", "Indian", "Arctic", "Pacific"]),
    ("Who developed the theory of general relativity?", ["Newton", "Einstein", "Bohr", "Curie"]),
    ("What is 15% of 200?", ["15", "20", "30", "45"]),
    ("Which organ pumps blood through the body?", ["Liver", "Lungs", "Heart", "Kidney"]),
    ("In which year did the Berlin Wall fall?", ["1987", "1989", "1991", "1993"]),
    ("Which language has the most native speakers?", ["English", "Spanish", "Mandarin Chinese", "Hindi"]),
    ("What is the chemical symbol for gold?", ["Ag", "Au", "Gd", "Go"]),
    ("Which of these is a prime number?", ["21", "27", "29", "33"]),
    ("What is the freezing point of water in Fahrenheit?", ["0", "32", "100", "212"]),
    ("Which instrument has 88 keys?", ["Guitar", "Violin", "Piano", "Flute"]),
    ("What does a seismograph measure?", ["Wind", "Earthquakes", "Rainfall", "Temperature"]),
    ("Which country has the city of Marrakesh?", ["Egypt", "Tunisia", "Morocco", "Algeria"]),
    ("How many sides does a hexagon have?", ["5", "6", "7", "8"]),
    ("Which vitamin does sunlight help the body make?", ["Vitamin A", "Vitamin C", "Vitamin D", "Vitamin K"]),
    ("What is the square root of 144?", ["10", "11", "12", "14"]),
    ("Which metal is liquid at room temperature?", ["Mercury", "Lead", "Iron", "Zinc"]),
    ("Who wrote 'Pride and Prejudice'?", ["Charlotte Bronte", "Jane Austen", "Mary Shelley", "George Eliot"]),
    ("Which part of the cell holds most of its DNA?", ["Ribosome", "Nucleus", "Membrane", "Vacuole"]),
    ("What is the main language spoken in Brazil?", ["Spanish", "Portuguese", "French", "Italian"]),
    ("Which is the smallest unit of a computer's memory?", ["Byte", "Bit", "Kilobyte", "Word"]),
    ("Which of these animals is a mammal?", ["Shark", "Dolphin", "Octopus", "Salmon"]),
    ("Which force keeps the planets in orbit around the Sun?", ["Magnetism", "Friction", "Gravity", "Tension"]),
    ("What is the plural of 'cactus' in formal English?", ["Cactuses", "Cacti", "Cactae", "Cactus"]),
]


def _fill(template: str, pools: dict, rng: random.Random) -> str:
    return template.format(**{k: rng.choice(v) for k, v in pools.items() if "{" + k + "}" in template})


def _tool_rows(n: int, rng: random.Random) -> list[dict]:
    rows = []
    for i in range(n):
        schema, templates, pools = TOOLS[i % len(TOOLS)]
        others = rng.sample([t[0] for t in TOOLS if t[0] is not schema], rng.randint(0, 3))
        tools = [schema, *others]
        rng.shuffle(tools)
        rows.append({"kind": "tool", "user": _fill(rng.choice(templates), pools, rng), "tools": tools})
    return rows


def _no_tool_rows(n: int, rng: random.Random) -> list[dict]:
    return [
        {
            "kind": "no_tool",
            "user": NO_TOOL_REQUESTS[i % len(NO_TOOL_REQUESTS)],
            "tools": rng.sample([t[0] for t in TOOLS], rng.randint(1, 3)),
        }
        for i in range(n)
    ]


def _format_rows(n: int, rng: random.Random) -> list[dict]:
    pools = {
        "n": ["2", "3", "4"],
        "w": ["60", "100", "150"],
        "k1": ["balance", "history"],
        "k2": ["energy", "example"],
        "lang": ["French", "Spanish", "German"],
        "start": ["Interestingly", "Simply", "First"],
    }
    rows = []
    for i in range(n):
        topic = FORMAT_TOPICS[i % len(FORMAT_TOPICS)]
        constraints = rng.sample(FORMAT_CONSTRAINTS, 1 if i % 3 else 2)
        text = (
            rng.choice(FORMAT_PROMPTS).format(topic=topic) + " " + " ".join(_fill(c, pools, rng) for c in constraints)
        )
        rows.append({"kind": "format", "user": text, "tools": None})
    return rows


def _math_rows(n: int, rng: random.Random) -> list[dict]:
    rows = []
    for i in range(n):
        template, *slots = MATH_TEMPLATES[i % len(MATH_TEMPLATES)]
        values = {name: rng.randint(lo, hi) for name, lo, hi in slots}
        rows.append({"kind": "math", "user": template.format(**values), "tools": None})
    return rows


LONG_FORMS = [
    "Write an essay of about {w} words on {topic}.",
    "Write a blog post of roughly {w} words about {topic}, with a title and a closing paragraph.",
    "Write a short story of about {w} words set {setting}.",
    "Write a letter of about {w} words to {person} explaining {topic}.",
    "Write a detailed guide, about {w} words, to {task}.",
    "Write a speech of about {w} words for {occasion}.",
    "Compare {a} and {b} in about {w} words, ending with a recommendation.",
    "Écris un texte d'environ {w} mots sur {topic_fr}.",
    "Escribe un relato de unas {w} palabras ambientado {setting_es}.",
]
LONG_POOLS = {
    "w": ["300", "400", "500", "600"],
    "topic": [*FORMAT_TOPICS, "the value of public libraries", "learning a second language as an adult"],
    "setting": ["in a lighthouse during a storm", "on the last night market of the year", "aboard a night train"],
    "person": ["a new neighbour", "a younger sibling", "the town council"],
    "task": ["planning a two-week trip on a budget", "keeping a sourdough starter", "learning to touch-type"],
    "occasion": ["a friend's retirement party", "a school graduation", "the opening of a community garden"],
    "a": ["trains", "renting a home", "paper books"],
    "b": ["planes for trips under 800 km", "buying one", "e-readers"],
    "topic_fr": ["l'importance du sommeil", "les jardins partagés en ville", "l'histoire du vélo"],
    "setting_es": ["en un mercado de pescadores al amanecer", "en una biblioteca abandonada", "en un tren nocturno"],
}


def _long_form_rows(n: int, rng: random.Random) -> list[dict]:
    return [
        {"kind": "long_form", "user": _fill(LONG_FORMS[i % len(LONG_FORMS)], LONG_POOLS, rng), "tools": None}
        for i in range(n)
    ]


def _math_tool_rows(n: int, rng: random.Random) -> list[dict]:
    rows = []
    for row in _math_rows(n, rng):
        tools = [CALCULATOR, *rng.sample([t[0] for t in TOOLS], rng.randint(0, 2))]
        rng.shuffle(tools)
        rows.append({"kind": "math_tool", "user": row["user"], "tools": tools})
    return rows


def _general_rows(n: int, rng: random.Random) -> list[dict]:
    rows = []
    for i in range(n):
        if i % 2 and i // 2 < len(MULTIPLE_CHOICE):
            question, options = MULTIPLE_CHOICE[i // 2]
            choices = "\n".join(f"{'ABCD'[k]}. {o}" for k, o in enumerate(options))
            rows.append({"kind": "general", "user": f"{question}\n{choices}\nAnswer with the letter.", "tools": None})
        else:
            rows.append({"kind": "general", "user": OPEN_QUESTIONS[(i // 2) % len(OPEN_QUESTIONS)], "tools": None})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out")
    parser.add_argument("--seed", type=int, default=0)
    kinds = (
        ("tool", 240),
        ("no_tool", 60),
        ("format", 150),
        ("math", 75),
        ("general", 75),
        ("math_tool", 200),
        ("long_form", 260),
        ("mcp_tool", 150),
        ("mcp_error", 30),
        ("mcp_retry", 54),
        ("mcp_retry2", 40),
    )
    for kind, default in kinds:
        parser.add_argument(f"--{kind}", type=int, default=default)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    rows = (
        _tool_rows(args.tool, rng)
        + _no_tool_rows(args.no_tool, rng)
        + _format_rows(args.format, rng)
        + _math_rows(args.math, rng)
        + _general_rows(args.general, rng)
        + _math_tool_rows(args.math_tool, rng)
        + _long_form_rows(args.long_form, rng)
        + mcp_servers.build_rows(args.mcp_tool, rng)
        + mcp_servers.build_rows(args.mcp_error, rng, mcp_servers.FAILING_REQUESTS)
        + mcp_servers.build_retry_rows(args.mcp_retry, rng)
        + mcp_servers.build_retry_rows(args.mcp_retry2, rng, batch=2)
    )
    seen, kept = set(), []
    for row in rows:
        key = (row["user"], json.dumps(row["tools"], sort_keys=True))
        if key not in seen:
            seen.add(key)
            kept.append(row)
    with open(args.out, "w", encoding="utf-8") as out:
        for i, row in enumerate(kept):
            out.write(json.dumps({"id": f"replay-{i:04d}", **row}, ensure_ascii=False) + "\n")
    sys.stdout.write(
        f"{len(kept)} prompts ({len(rows) - len(kept)} duplicates dropped): {dict(Counter(r['kind'] for r in kept))}\n"
    )


if __name__ == "__main__":
    main()
