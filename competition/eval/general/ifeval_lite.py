"""IFEval graded on the standard library: one checker per verifiable instruction, prompt- and instruction-level
strict and loose accuracy, ported from google-research `instruction_following_eval` (instructions.py).

Deviations, all forced by stdlib-only: `length_constraints:number_sentences` counts with IFEval's own regex splitter
(`split_into_sentences`, instructions_util.py) instead of nltk punkt; `change_case:english_capital/english_lowercase`
drop the langdetect "is English" half; `change_case:capital_word_frequency` tokenizes with a regex (hyphenated and
dotted words are one token) instead of nltk.word_tokenize. `language:response_language` needs langdetect, so a row
carrying it is excluded and counted.
"""

import collections
import json
import re
from pathlib import Path

SKIPPED = frozenset({"language:response_language"})
RELATIONS = ("less than", "at least")

_ALPHABETS = "([A-Za-z])"
_PREFIXES = "(Mr|St|Mrs|Ms|Dr)[.]"
_SUFFIXES = "(Inc|Ltd|Jr|Sr|Co)"
_STARTERS = (
    r"(Mr|Mrs|Ms|Dr|Prof|Capt|Cpt|Lt|He\s|She\s|It\s|They\s|Their\s|Our\s|We\s|But\s|However\s|That\s"
    r"|This\s|Wherever)"
)
_ACRONYMS = "([A-Z][.][A-Z][.](?:[A-Z][.])?)"
_WEBSITES = "[.](com|net|org|io|gov|edu|me)"
_DIGITS = "([0-9])"
_MULTIPLE_DOTS = r"\.{2,}"


def split_into_sentences(text: str) -> list[str]:
    """IFEval's regex sentence splitter, verbatim: protect abbreviations, decimals, acronyms and sites, then cut
    after every remaining '.', '?' and '!'."""
    text = " " + text + "  "
    text = text.replace("\n", " ")
    text = re.sub(_PREFIXES, "\\1<prd>", text)
    text = re.sub(_WEBSITES, "<prd>\\1", text)
    text = re.sub(_DIGITS + "[.]" + _DIGITS, "\\1<prd>\\2", text)
    text = re.sub(_MULTIPLE_DOTS, lambda m: "<prd>" * len(m.group(0)) + "<stop>", text)
    text = text.replace("Ph.D.", "Ph<prd>D<prd>")
    text = re.sub(r"\s" + _ALPHABETS + "[.] ", " \\1<prd> ", text)
    text = re.sub(_ACRONYMS + " " + _STARTERS, "\\1<stop> \\2", text)
    text = re.sub(_ALPHABETS + "[.]" + _ALPHABETS + "[.]" + _ALPHABETS + "[.]", "\\1<prd>\\2<prd>\\3<prd>", text)
    text = re.sub(_ALPHABETS + "[.]" + _ALPHABETS + "[.]", "\\1<prd>\\2<prd>", text)
    text = re.sub(" " + _SUFFIXES + "[.] " + _STARTERS, " \\1<stop> \\2", text)
    text = re.sub(" " + _SUFFIXES + "[.]", " \\1<prd>", text)
    text = re.sub(" " + _ALPHABETS + "[.]", " \\1<prd>", text)
    text = text.replace(".”", "”.").replace('."', '".').replace('!"', '"!').replace('?"', '"?')
    text = text.replace(".", ".<stop>").replace("?", "?<stop>").replace("!", "!<stop>").replace("<prd>", ".")
    sentences = [s.strip() for s in text.split("<stop>")]
    if sentences and not sentences[-1]:
        sentences = sentences[:-1]
    return sentences


def count_words(text: str) -> int:
    return len(re.findall(r"\w+", text))


def _compare(actual: int, relation: str, threshold: int) -> bool:
    if relation == "less than":
        return actual < threshold
    if relation == "at least":
        return actual >= threshold
    raise ValueError(f"relation {relation!r} is not one of {RELATIONS}")


def no_comma(value: str) -> bool:
    return "," not in value


def number_words(value: str, *, num_words: int, relation: str) -> bool:
    return _compare(count_words(value), relation, num_words)


def number_sentences(value: str, *, num_sentences: int, relation: str) -> bool:
    return _compare(len(split_into_sentences(value)), relation, num_sentences)


def number_paragraphs(value: str, *, num_paragraphs: int) -> bool:
    paragraphs = re.split(r"\s?\*\*\*\s?", value)
    count = len(paragraphs)
    for index, paragraph in enumerate(paragraphs):
        if not paragraph.strip():
            if index in (0, len(paragraphs) - 1):
                count -= 1
            else:
                return False
    return count == num_paragraphs


def nth_paragraph_first_word(value: str, *, num_paragraphs: int, nth_paragraph: int, first_word: str) -> bool:
    paragraphs = re.split(r"\n\n", value)
    count = sum(1 for p in paragraphs if p.strip())
    if nth_paragraph > count:
        return False
    paragraph = paragraphs[nth_paragraph - 1].strip()
    if not paragraph:
        return False
    word = paragraph.split()[0].strip().lstrip("'").lstrip('"')
    found = ""
    for letter in word:
        if letter in {".", ",", "?", "!", "'", '"'}:
            break
        found += letter.lower()
    return count == num_paragraphs and found == first_word.lower()


def number_bullet_lists(value: str, *, num_bullets: int) -> bool:
    stars = re.findall(r"^\s*\*[^\*].*$", value, flags=re.MULTILINE)
    dashes = re.findall(r"^\s*-.*$", value, flags=re.MULTILINE)
    return len(stars) + len(dashes) == num_bullets


def title(value: str) -> bool:
    return any(t.lstrip("<").rstrip(">").strip() for t in re.findall(r"<<[^\n]+>>", value))


def json_format(value: str) -> bool:
    value = (
        value.strip()
        .removeprefix("```json")
        .removeprefix("```Json")
        .removeprefix("```JSON")
        .removeprefix("```")
        .removesuffix("```")
        .strip()
    )
    try:
        json.loads(value)
    except ValueError:
        return False
    return True


def number_highlighted_sections(value: str, *, num_highlights: int) -> bool:
    singles = [h for h in re.findall(r"\*[^\n\*]*\*", value) if h.strip("*").strip()]
    doubles = [h for h in re.findall(r"\*\*[^\n\*]*\*\*", value) if h.removeprefix("**").removesuffix("**").strip()]
    return len(singles) + len(doubles) >= num_highlights


def constrained_response(value: str) -> bool:
    value = value.strip()
    return any(option in value for option in ("My answer is yes.", "My answer is no.", "My answer is maybe."))


def multiple_sections(value: str, *, section_spliter: str, num_sections: int) -> bool:
    sections = re.split(r"\s?" + section_spliter.strip() + r"\s?\d+\s?", value)
    return len(sections) - 1 >= num_sections


def english_lowercase(value: str) -> bool:
    return value.islower()


def english_capital(value: str) -> bool:
    return value.isupper()


def capital_word_frequency(value: str, *, capital_frequency: int, capital_relation: str) -> bool:
    words = re.findall(r"\w+(?:[-'.]\w+)*", value)
    return _compare(sum(w.isupper() for w in words), capital_relation, capital_frequency)


def end_checker(value: str, *, end_phrase: str) -> bool:
    return value.strip().strip('"').lower().endswith(end_phrase.strip().lower())


def quotation(value: str) -> bool:
    value = value.strip()
    return len(value) > 1 and value[0] == '"' and value[-1] == '"'


def keyword_existence(value: str, *, keywords: list[str]) -> bool:
    return all(re.search(k, value, flags=re.IGNORECASE) for k in keywords)


def keyword_frequency(value: str, *, keyword: str, frequency: int, relation: str) -> bool:
    return _compare(len(re.findall(keyword.strip(), value, flags=re.IGNORECASE)), relation, frequency)


def forbidden_words(value: str, *, forbidden_words: list[str]) -> bool:
    return not any(re.search(r"\b" + w + r"\b", value, flags=re.IGNORECASE) for w in forbidden_words)


def letter_frequency(value: str, *, letter: str, let_frequency: int, let_relation: str) -> bool:
    return _compare(collections.Counter(value.lower())[letter.strip().lower()], let_relation, let_frequency)


def postscript(value: str, *, postscript_marker: str) -> bool:
    marker = postscript_marker.strip()
    if marker == "P.P.S":
        pattern = r"\s*p\.\s?p\.\s?s.*$"
    elif marker == "P.S.":
        pattern = r"\s*p\.\s?s\..*$"
    else:
        pattern = r"\s*" + marker.lower() + r".*$"
    return bool(re.findall(pattern, value.lower(), flags=re.MULTILINE))


def number_placeholders(value: str, *, num_placeholders: int) -> bool:
    return len(re.findall(r"\[.*?\]", value)) >= num_placeholders


def repeat_prompt(value: str, *, prompt_to_repeat: str) -> bool:
    return value.strip().lower().startswith(prompt_to_repeat.strip().lower())


def two_responses(value: str) -> bool:
    parts = value.split("******")
    valid = []
    for index, part in enumerate(parts):
        if part.strip():
            valid.append(part)
        elif index not in (0, len(parts) - 1):
            return False
    return len(valid) == 2 and valid[0].strip() != valid[1].strip()


CHECKERS = {
    "punctuation:no_comma": no_comma,
    "length_constraints:number_words": number_words,
    "length_constraints:number_sentences": number_sentences,
    "length_constraints:number_paragraphs": number_paragraphs,
    "length_constraints:nth_paragraph_first_word": nth_paragraph_first_word,
    "detectable_format:number_bullet_lists": number_bullet_lists,
    "detectable_format:title": title,
    "detectable_format:json_format": json_format,
    "detectable_format:number_highlighted_sections": number_highlighted_sections,
    "detectable_format:constrained_response": constrained_response,
    "detectable_format:multiple_sections": multiple_sections,
    "change_case:english_lowercase": english_lowercase,
    "change_case:english_capital": english_capital,
    "change_case:capital_word_frequency": capital_word_frequency,
    "startend:end_checker": end_checker,
    "startend:quotation": quotation,
    "keywords:existence": keyword_existence,
    "keywords:frequency": keyword_frequency,
    "keywords:forbidden_words": forbidden_words,
    "keywords:letter_frequency": letter_frequency,
    "detectable_content:postscript": postscript,
    "detectable_content:number_placeholders": number_placeholders,
    "combination:repeat_prompt": repeat_prompt,
    "combination:two_responses": two_responses,
}


def load_rows(path: str | Path) -> list[dict]:
    """IFEval rows; raises on a row missing a field, a kwargs list out of step with its ids, or an unknown id."""
    rows = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        missing = {"key", "prompt", "instruction_id_list", "kwargs"} - row.keys()
        if missing:
            raise ValueError(f"{path}:{n} lacks {sorted(missing)}")
        if len(row["kwargs"]) != len(row["instruction_id_list"]):
            raise ValueError(f"{path}:{n} has {len(row['kwargs'])} kwargs for {len(row['instruction_id_list'])} ids")
        unknown = set(row["instruction_id_list"]) - CHECKERS.keys() - SKIPPED
        if unknown:
            raise ValueError(f"{path}:{n} names instructions no checker covers: {sorted(unknown)}")
        rows.append(row)
    return rows


def is_gradable(row: dict) -> bool:
    return not SKIPPED.intersection(row["instruction_id_list"])


def _loose_variants(response: str) -> list[str]:
    lines = response.split("\n")
    trimmed = ["\n".join(lines[1:]).strip(), "\n".join(lines[:-1]).strip(), "\n".join(lines[1:-1]).strip()]
    variants = [response, *trimmed]
    return variants + [v.replace("*", "") for v in variants]


def _follows(instruction_id: str, kwargs: dict, response: str) -> bool:
    params = {k: v for k, v in kwargs.items() if v is not None}
    return bool(response.strip()) and CHECKERS[instruction_id](response, **params)


def grade(row: dict, response: str | None) -> dict:
    """Per-instruction and prompt-level strict and loose verdicts; a missing response follows nothing."""
    response = response or ""
    variants = _loose_variants(response)
    strict, loose = [], []
    for instruction_id, kwargs in zip(row["instruction_id_list"], row["kwargs"], strict=True):
        strict.append(_follows(instruction_id, kwargs, response))
        loose.append(any(_follows(instruction_id, kwargs, v) for v in variants))
    return {
        "id": row["key"],
        "instruction_id_list": row["instruction_id_list"],
        "strict": strict,
        "loose": loose,
        "prompt_strict": all(strict),
        "prompt_loose": all(loose),
    }


def aggregate(graded: list[dict]) -> dict:
    """Prompt-level and instruction-level accuracies, plus loose accuracy per instruction id."""
    if not graded:
        return {"n_prompts": 0}
    per_id = collections.defaultdict(list)
    for g in graded:
        for instruction_id, ok in zip(g["instruction_id_list"], g["loose"], strict=True):
            per_id[instruction_id].append(ok)
    strict = [ok for g in graded for ok in g["strict"]]
    loose = [ok for g in graded for ok in g["loose"]]
    return {
        "n_prompts": len(graded),
        "prompt_strict": sum(g["prompt_strict"] for g in graded) / len(graded),
        "prompt_loose": sum(g["prompt_loose"] for g in graded) / len(graded),
        "instruction_strict": sum(strict) / len(strict),
        "instruction_loose": sum(loose) / len(loose),
        "per_instruction_loose": {k: {"n": len(v), "acc": sum(v) / len(v)} for k, v in sorted(per_id.items())},
    }
