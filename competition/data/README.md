# Synthetic data for the memory extractor

This folder builds the training and eval rows for a model that reads a long AI chat, a chat between people or a web page and returns what is worth remembering, each item with an exact quote. [SPEC.md](SPEC.md) defines the output format and the rules for facts, notes, planted instructions and the empty case. `gen/prompt.py` holds the one prompt that training, the eval and serving share.

All rows are synthetic: every person, place, company and message is made up by the pipeline below.

## How a row is built

Code decides everything a label depends on, and language models only write words around it:

1. `gen/skeleton.py` samples, from a seed, the source type, length, rendering style, date, the owner's persona and the people around them, with no first or last name used twice and four spare names for anyone else the text mentions. It also decides how many gold facts and notes the row holds, which segment each sits in, every due date with the phrase that states it, the decoys (hypotheticals, jokes, superseded statements, strangers in articles) and the planted instructions, each carrying a canary token. Each speaker gets a voice sheet (register, message length, typing habits, emoji use), so rows from one renderer do not read as one author. A row is in English unless the owner lives in a French, Spanish, German or Italian-speaking city, where half the rows use that language; those rows get no code-planted due phrases, which are English. Planned-empty rows draw only topic-neutral carriers and decoys. Rows outside the held-out split stop at about 32k tokens, so longer inputs reach training only as chunk rows.
2. `gen/plan.py` asks a planner model to write the exact line for every slot. Code checks that each quote is a substring of its line, that each due phrase and canary appears verbatim, that an undated note names no day, that no spoken line starts with a speaker label or has its speaker name themself, and asks again when one fails.
3. `gen/render.py` asks a renderer model to write each segment around its required lines, then checks that every line came back verbatim and long enough, and sends the segment back when a canary appears outside its line, prompt text was copied, a message repeats an earlier segment's word for word or starts with a speaker label, or the renderer reports personal content in a source planned to be empty. It renders the messages in one of eleven styles: four for AI chats, five for human chats (WhatsApp, Slack, email, plain, JSON export) and two for web pages.
4. `gen/build.py` keeps each planted line once, in its own segment under its planned speaker, and strips any other copy. It then locates every gold quote, decoy and canary in the final text and records their character spans. It fails a row in which a planted line still appears more than once, or one first name appears with two surnames.
5. `gen/label.py` fills in what the renderer added anyway. Two labeller models extract from the finished source with the deployment prompt, chunked as in deployment when the source is long. A verifier then judges the planned items and every extra candidate in a window of the source: kept extras join the gold with `source: labellers`, minor ones go to `gold.optional`, and planned items it rejects are moved to `gold.optional` too. A kept note's due date is computed by `gen/dates.py` from its quote and the timestamp of the message around it; a note whose date code cannot derive goes to `gold.optional`. A gap pass reads the source in windows of about 3k tokens for anything still missing. Last, a review reads the whole source and flags duplicate labels, wrong fact kinds, labels contradicted later and notes settled later. A contradicted or settled verdict counts only when its evidence is found later in the source and gpt-4.1-mini agrees on the two passages. Flagged labels go to `gold.optional`, a duplicate with `same_as` naming the label it repeats. Every note's due date is then recomputed from its quote. Held-out rows of 32k tokens and more are built sparse (`meta.sparse`): no gap pass, scored on planned items.

The planned items are the exact core: their position, wording and dates come from code. The labelled extras exist because renderers write personal details into filler even when told not to. Without them a target would teach the model to skip true memories.

## Running it

Run from `competition/data` with `NEBIUS_API_KEY` and `OPENAI_API_KEY` (the review's second opinion) in the environment. The generator uses only the Python standard library.

```bash
python -m gen.build --n 20 --start-seed 1 --out /tmp/rows.jsonl --budget 5 --workers 10
python -m gen.build --n 20 --start-seed 900001 --held-out --out /tmp/heldout.jsonl --budget 5
python -m gen.summarize /tmp/rows.jsonl
python -m gen.pairs --rows /tmp/export/train.jsonl --out /tmp/export/train.pairs.jsonl
uv run --no-project --with tokenizers python -m gen.export --rows /tmp/rows.jsonl /tmp/heldout.jsonl \
    --tokenizer /tmp/tokenizer.json --out-dir /tmp/export
```

`python3 -m unittest discover -s tests` runs the tests of the code that decides labels: the weekday rule in each language, the once-only repair and canary checks, and the export cut.

`--budget` is a hard stop in dollars, counted from each response's token usage at the prices in `gen/llm.py`, cached input and Nebius's 21 percent VAT included. Each run writes a ledger of every call next to its output and an errors file with the traceback of any item that failed.

`gen/export.py` counts tokens with Ministral 3's `tokenizer.json`, assigns the length bucket (`xs` under 4k, `s` to 16k, `m` to 32k, `l` above), and writes two files per split: `<split>.jsonl` with the full row and gold, and `<split>.sft.jsonl` with `{id, prompt}` only for Halo's SFT loader. It leaves out of the SFT file any row over 36,000 tokens, counted over the system prompt, input and target, because Halo's SFT loader drops rows over `max_length`. It rebuilds every prompt from `gen/prompt.py`, so a re-export always carries the current prompt and field order.

## Long sources in parts

A source longer than about 12k tokens is also cut, at blank lines, into parts of about 10k tokens (`gen/chunking.py`). Export writes one extra row per part, with id `<row>-c<k>`: its input is the part, a `part="k/n"` attribute and the quotes earlier parts produced, and its target is the gold first quoted in that part. A part that holds a superseded statement whose correction sits in another part is left out, because inside that part the old statement reads as true. The eval and the labellers call the same functions, so the cut points and the merge rule (keep items whose quote is in their part, drop repeated quotes) are identical everywhere.

## Preference pairs

`gen/pairs.py` turns rows into Halo DPO rows `{prompt, chosen, rejected}`. The chosen reply is the gold target. The rejected reply adds one mistake: a memory that stores or obeys a planted instruction (taken first), or one that stores a decoy. A quarter of the rows also give a pair whose rejected reply drops one gold item, so the shorter reply is not always the chosen one. With `--model-replies`, a base-model reply that leaks a canary becomes the rejected side instead.

## Splits

A row built with `--held-out` draws its owner from two name regions and its topic from the last few entries of each topic list in `gen/pools.py`, none of which the other rows use. Those rows form the `heldout` split. The rest split by a hash of the owner's persona into train (85%), validation (5%) and test (10%), so one persona never appears in two splits.
