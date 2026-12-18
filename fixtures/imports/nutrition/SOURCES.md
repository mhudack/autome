# Where the nutrition fixture formats come from (HUD-64)

Every input under this directory is synthetic: `scripts/gen_nutrition_fixtures.py`
writes it from a seed, and no value in it comes from anyone's export. What
the `real_*` cases copy from the sources below is layout only: header text
and column order, line endings, BOM, quoting, number, date and time
formats, and quirks such as notes with newlines inside them.

Nothing here is vendored. None of the parser repositories below that carry
test fixtures licenses them for reuse except
`ekelly95/cronometer-personal-mcp` (MIT), and its fixtures are synthetic
too, so reproducing the layout costs nothing and copying files adds nothing.

Public exports that individuals committed to their own repositories were
read for structure only (header, encoding, line endings, quoting, the shape
of a value) on Oct 11, 2026. They are not linked here, and no value from
them was kept. They are counted below as "public exports".

Every case still says `"verified_against_real_export": false`. That flag
means checked against a real export locally, the job of HUD-74, and it
stays false until that happens.

## MyFitnessPal

`Nutrition-Summary-<from>-to-<to>.csv`, one row per meal per day, inside
`File-Export-<from>-to-<to>.zip` next to `Exercise-Summary-…csv` and
`Measurement-Summary-…csv`.

- Six public exports, spanning 2016 to 2026, have this header byte for byte:
  `Date,Meal,Calories,Fat (g),Saturated Fat,Polyunsaturated Fat,Monounsaturated Fat,Trans Fat,Cholesterol,Sodium (mg),Potassium,Carbohydrates (g),Fiber,Sugar,Protein (g),Vitamin A,Vitamin C,Calcium,Iron,Note`
  (one 2018 file lacks `Trans Fat`).
- ISO dates. Numbers always carry one decimal (`518.0`, `0.0`).
- CRLF and no BOM in the 2024–2026 files. One 2019 file has a BOM and LF,
  which looks like it was re-saved.
- Meal labels include custom ones: `2nd Breakfast`, `Afternoon Snack`,
  `Evening Snack`, `Post-Workout`, `Snack (1)`, `Snack (2)`.
- `Note` holds the day's food note, repeated on every meal row of that day.
  In a 2026 export a multi-line note is quoted, with LF inside a CRLF file.
  In a 2019 export it is **not quoted**, so each line of the note becomes a
  record of its own, and some of those notes run well past 1 KB.
  `real_mfp_unquoted_note_2019_refused_pending_decision` pins today's
  behavior (the file is refused under the 1% rule) until that is decided.
- Quick Add meals: calories plus one macro, with every other column `0.0`.
- `Exercise-Summary`: `Date,Exercise,Type,Exercise Calories,Exercise Minutes,Sets,Reps Per Set,Kilograms,Steps,Note`.
  Exercise names that contain commas are exported in tripled quotes
  (`"""Walking, 3.5 mph"""`).
- `Measurement-Summary`: `Date,Weight`, CRLF.
- No public evidence found for a per-entry `food_diary.csv`. The
  `mfp_food_diary` cases still rest on the lead's note of Oct 10, 2026.

## Cronometer

- `ekelly95/cronometer-personal-mcp`, `DATA_MODEL.md` and `test/fixtures/README.md`
  (MIT; https://github.com/ekelly95/cronometer-personal-mcp). The layout was
  verified against one real Gold export on Aug 16–17, 2026, imperial units,
  US locale:
  - `servings.csv` is `Day, Time, Group, Food Name, Amount, Category` and
    has **no nutrient columns**. `Time` is `8:30 AM`. `Amount` fuses
    quantity and unit (`1.00 container - each 5.3 oz`). Rows are not in
    time order, and `Group` is a label, not a time (9:39 PM under Breakfast).
  - `dailysummary.csv` is `Date, Group, <61 nutrients>, Completed`, with
    a `Total` row per day. A group row leaves a nutrient blank when it has
    no value for it, and the `Total` row sums that blank as 0. `Completed`
    is `true`/`false` in lowercase.
  - The live `/export` endpoint drops `Group` (63 columns, one row per day).
  - UTF-8, no BOM, LF, and µ written as U+00B5.
- Public `dailysummary.csv` exports (2024–2026) have the same 63-column
  order. A day with nothing logged has every nutrient blank and
  `Completed` set to `false`.
- Public `servings.csv` exports from 2023 and 2024 that still carry
  nutrients: 2023 is `Day,Time,Group,Food Name,Amount,Energy (kcal),Alcohol (g),Caffeine (mg),Water (g),…,Category`
  (57 columns, 12-hour times, text columns always quoted). 2024 has no
  `Time` column and adds `Added Sugars (g)`.
- Parsers that agree on the 2023 layout: `TraceApps/nutritrace`,
  `milldr/crono`, `PreritO/pycronometer`, `jrmycanady/gocronometer`.

## MacroFactor

There is no official sample. The help center (https://help.macrofactorapp.com/en/articles/68-export-your-data,
/356-export-your-data-workouts) describes Quick Export as one spreadsheet,
and Granular Export as a spreadsheet of whichever datasets are ticked. It
lists no columns. Workout and program files are `.xlsx` only (article 287).

Header lists, consistent across these parsers:

- Granular Food Log: `Date, Time, Food Name, Serving Size, Serving Qty, Serving Weight (g), Calories (kcal), Fat (g), Carbs (g), Protein (g)`,
  then micronutrients A to Z (`Alcohol (g)`, `B12, Cobalamin (mcg)`,
  `B1, Thiamine (mg)`, …, `Sugars (g)`, `Sugars Added (g)`, …, `Water (g)`,
  `Zinc (mg)`). `shockerqt/balance` (`apps/mobile/src/services/import/macro-factor.ts`
  and its test, which shows `Time` as `7:00`/`16:18`, a `Quick Add` row,
  and row-total nutrients with `Serving Weight (g)` per unit),
  `averagejoematt/life-platform`, `ZachOfNoTrades/GRIMOIRE`,
  `lenghuang/nycm-2026`, `tostu/mampf`.
- Quick Export: `Date, Expenditure, Trend Weight (kg|lb), Weight (kg|lb), Calories (kcal), Protein (g), Fat (g), Carbs (g), Target Calories (kcal), Target Protein (g), Target Fat (g), Target Carbs (g), Steps`,
  then the same micronutrients when nutrition is included.
  `herbievine/tessera-api` (`src/import/macrofactor.ts`) and
  `lenghuang/nycm-2026` (`(lb)` headers).
- Granular export sheet names: `Calories & Macros`, `Micronutrients`,
  `Scale Weight` (`Weight (lbs)`, `Fat Percent`), `Food Log Notes`,
  `Nutrition Program Settings`, `Weight Goals`, `Custom Foods`, `Recipes`,
  `User Profile` (GRIMOIRE). Sidebandstudio/Exerly-Fitness `docs/MACROFACTOR.md`
  lists about twenty more. With everything ticked, the workbook has more
  than 8 sheets.

None of these repositories carries a license, so nothing was copied from
them beyond the header names, which are MacroFactor's own.
