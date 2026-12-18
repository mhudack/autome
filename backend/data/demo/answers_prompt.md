# How the demo's pre-run AI answers were written (HUD-30, D-05)

- **Model:** `claude-opus-5-5` (Claude Opus 5.5)
- **Date:** Oct 11, 2026
- **Input:** the six generated fixtures in this directory (`persona.json`,
  `daily.json`, `workouts.json`, `labs.json`, `pgx.json`, `journal.json`), as
  produced by `scripts/gen_demo_fixtures.py` at seed 30, and nothing else.
- **Output:** `answers.json`, written by hand from that input.

## Conditions

The answers were written by the HUD-30 build agent, acting as the "offline
Claude with fixture JSON only" that the security checklist asks for:

- No Autome MCP tool was called, and no real user's data, memory, wiki,
  `/data`, `~/.claude` or any genome or VCF file was read. Every figure was
  computed with a short Python snippet over the fixture JSON above.
- Not generated through the operator session, a person's tenant or
  `/api/chat`. Nothing on the demo path can reach Claude at run time either:
  the answers are static text.
- The session that wrote them did have other tools loaded (that is how the
  build agent runs). The guarantee that matters does not rest on that: the
  suite (`backend/routers/test_demo_fixtures.py`) recomputes every number in
  every answer from the fixtures, checks every gene, diplotype and phenotype
  named against `pgx.json`, and checks the text for names outside the demo
  persona.

## The prompt

> You are writing the pre-run answers for a public demo of Autome, a
> personal health database. The person is made up: Robin Sample, 41, female.
> Her data is the JSON below and nothing else. Do not use tools. Do not draw on
> anything you know about any real person.
>
> Write a short answer to each question, as the app's AI would answer the
> person whose data this is ("you"):
>
> 1. How has my HRV changed since I cut back on alcohol?
> 2. Do any of my genes change how I respond to statins?
> 3. What was I writing about when my sleep got worse?
> 4. What should I bring up at my doctor's visit?
> 5. Did my iron come back, and did it show in my running?
>
> Rules:
>
> - Every number must come from the JSON: either a value in it, or a count,
>   mean or per-week rate over a stated window of days. For each number, record
>   how it was derived (`facts`), so a test can recompute it.
> - Write dates as `{{day:N}}`, the day offset in the JSON (0 is today). The
>   server fills in the date.
> - Facts, not advice. No diagnosis. Say plainly when two changes happened at
>   once and the data can't separate them. A medication decision is for a
>   prescriber.
> - Pharmacogenomic results: gene, diplotype and phenotype exactly as the JSON
>   has them; guidance only as the JSON's CPIC lines give it, and framed as
>   guidance to prescribers. Lab values stated plainly, without saying whether
>   they are reassuring.
> - US English. Markdown lists, no tables. Short.
>
> `persona.json`, `daily.json`, `workouts.json`, `labs.json`, `pgx.json`,
> `journal.json`: (the files' contents, inline)

## Reviews owed

- `geneticist`: the statin answer's PGx wording, and `pgx.json`.
- `longevity-physician`: the lab answers and `labs.json`.

## Revisions

- Oct 11, 2026: revised after the geneticist, physician, PM and privacy
  reviews (statin guidance per CPIC 2022 with combined genotypes, the HRV
  comparison kept inside the months before the change, the lipid comparison
  replaced by the doctor's-visit question). Same conditions as above.
