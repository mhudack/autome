# <img src="docs/brand-kit/assets/svg/autome-app-icon-pine.svg" width="38" alt=""> Autome

**A self-hosted health record for people who want to run a JOIN on their own data.**

Your ring knows how you slept. Your lifting log knows you pulled a heavy deadlift at 9 p.m. Your journal knows you were on a red-eye the night before. Which of those nights should count when you ask whether late workouts hurt your sleep?

Autome puts your workouts, wearables, food, blood tests, genome and journal in one PostgreSQL database on your machine. Explore them in a browser, ask an AI assistant over MCP, or inspect the SQL yourself. The next time you change assistants, your history stays put.

**One Docker container · One persistent volume · MIT licensed · No model key required to get started**

[What goes in](#what-goes-in) · [Questions to ask](#questions-to-ask) · [Setup for coding agents](#setup-for-coding-agents)

![Workout overview showing 90-day strength changes, weekly cardio minutes and training targets for four lifts](docs/screenshots/workouts.png)

## Did I get stronger, or just heavier?

The workout card above shows all four lifts going up. Deadlift is up 10%. But that line includes sumo, conventional, deficit and trap bar pulls. Did your conventional deadlift improve, or did you switch to a variation that lets you move more weight?

Autome [estimates one-rep max](backend/services/fitness_brief.py) from sets of 1–15 reps using the Brzycki formula and keeps track of which variation produced each day's best estimate. You can pull the individual sets, restrict the comparison to one lift and divide by your trend weight on each training day.

<details>
<summary><strong>Run the comparison</strong> · Best estimated deadlift by month and variation</summary>

This is a read-only query for Autome's MCP `query_sql` tool. It groups by the exercise name in your log, so you can also spot when you renamed a lift. Months use UTC.

```sql
SELECT date_trunc('month', w.start_time AT TIME ZONE 'UTC')::date AS month,
       s.exercise_name,
       count(DISTINCT w.id) AS sessions,
       round(max(s.weight_kg * 36.0 / (37 - s.reps))::numeric, 1) AS best_e1rm_kg
FROM manual_workouts AS w
JOIN manual_sets AS s ON s.workout_id = w.id AND s.user_id = w.user_id
WHERE w.status = 'completed'
  AND s.exercise_name ILIKE '%deadlift%'
  AND s.weight_kg > 0 AND s.reps BETWEEN 1 AND 15
GROUP BY 1, 2
ORDER BY 1 DESC, 2
```

</details>

Then look at where the work went. Select a muscle to see the exercises, dates and tonnage behind its color. The [muscle map](backend/services/muscle_heatmap.py) gives a primary mover one set and a secondary mover half a set. Cycling shows up separately, so you can see what your legs did on the bike without counting it as squats.

![Front and back muscle map with the glutes selected and a breakdown of direct sets, secondary work and cycling over 14 days](docs/screenshots/muscle-map.png)

## How far off is my ring?

Look at the two calorie estimates below. For the same seven days of eating, the gap is **831 kcal a day**. One line uses Oura's estimated burn. The other works backwards from logged meals and the trend on the scale.

![Weight, body fat and photo estimates aligned with calorie balance and protein intake. The two balance estimates are −104 and −935 kcal per day.](docs/screenshots/body-trends.png)

Autome's [maintenance calculation](frontend/src/lib/bodyDrivers.ts) looks back eight weeks. It takes mean logged intake and subtracts the daily change in trend weight multiplied by 7,700 kcal/kg. It needs at least 14 logged days and trend measurements on logged days at least 28 days apart. A missing food log doesn't count as a day of fasting.

That still leaves a good question. Are the missing days mostly Saturdays? Ask your assistant to rerun the comparison on fully logged weeks and show how much the answer moves.

<details>
<summary><strong>See where the scale thinks the weight went</strong> · Segmental body composition</summary>

With a compatible Withings Body Scan, compare the scale's estimates of muscle, fat and fat-free mass across your torso and each limb. Rotate the model, select a region and see the lifts that trained it. Switch between a single scan and 7- or 14-day averages to see whether a left/right difference persists.

![Rotatable body model with torso selected, seven-day muscle estimates by limb, left-right differences and recent lifting volume](docs/screenshots/segmental-composition.png)

</details>

## What did my DNA test actually measure?

A search for an rsID comes up empty. On a genotyping array, the chip may never have tested that site. In a variants-only VCF, the same empty result could mean you match the reference genome or that there weren't enough reads to tell.

Autome [keeps those cases separate](backend/services/site_calls.py). It can use per-site read depth or gVCF reference blocks to resolve gaps. You can inspect a call by rsID or genomic coordinate, check the evidence behind it and see where the answer is still unknown.

Bring in blood tests and you can compare a genetic prediction with measurements over time. For example, start with an LDL polygenic score, follow LDL-C and ApoB across lab reports, then check whether the lab or units changed. The medication view also surfaces pharmacogenomic findings you can discuss with a clinician.

![Genetic findings beside measured LDL-C, ApoB, iron and liver markers, with a separate section for medication genetics](docs/screenshots/genetics-and-labs.png)

## What goes in

Start with the export you already have. A Strong CSV is enough to explore your training history. You can add the genome later.

| Source | What you can explore |
| --- | --- |
| Oura, Withings, Peloton, Apple Health | Sleep, HRV, activity, rides, blood pressure, weight and body composition |
| Strong CSV and workouts logged in Autome | Exercises, sets, reps, loads, planned sessions and cardio |
| Food logs, progress photos and supplements | Calories, protein, changes in body composition and when you started or stopped a supplement |
| Lab PDFs, CSVs and imaging reports | Biomarker histories with [normalized units](backend/services/lab_units.py), reference ranges and source documents |
| Whole-genome VCFs, `.genome` bundles, 23andMe, AncestryDNA, MyHeritage and FamilyTreeDNA | Variant calls, annotations, ancestry, polygenic scores and pharmacogenomics |
| Journal, linked wiki, habits and mood questionnaires | The context behind a change in the numbers, from a new commute to a week of night shifts |

Device sync needs provider configuration. Apple Health uses the [iOS companion](docs/development.md#ios-companion-app-capacitor). Some genomic analyses need [external reference data](docs/development.md#external-genomic-reference-data-downloaders). Features such as AI-assisted PDF extraction and food estimation need additional services.

## Questions to ask

Autome exposes [Model Context Protocol tools](backend/mcp_tools/tools/) over Streamable HTTP. A connected assistant can call `get_workouts` for the actual sets, `compare_biometrics` for two date ranges or `lookup_variants` for a specific site. For questions that cut across those tools, [`query_sql`](backend/mcp_tools/tools/meta.py) can list available tables, describe columns and join keys, and run a read-only `SELECT` scoped to the caller.

> **Late training.** Compare overnight HRV after evening lifting sessions with days when I only lifted in the morning. Match by weekday and sleep duration. Show the dates you included, then check my journal for travel on those dates.

> **Creatine.** Find the first date I logged creatine. Plot weight, squat strength and serum creatinine for the eight weeks on either side. Count the observations in each window and mark any changes in lab units.

> **Find the change first.** Find the largest sustained shift in my resting heart rate over two years. Pick the date before reading my journal. Then look for changes in routine within two weeks of that date. Give me the SQL so I can rerun it.

The assistant can also log a meal, correct a set or update a wiki page. **A connected model provider can receive whatever its tools return**, including genetic calls and journal entries. Review write permissions and [what leaves the host](SECURITY.md) before connecting a client. Device sync also communicates with external services.

These comparisons can suggest what to investigate. They can't establish causation or diagnose a condition. Confirm important findings with a qualified clinician before making medical or medication decisions.

## Setup for coding agents

**Agent task:** deploy a private, single-user Autome instance on the owner's Docker host. Verify both the API and the signed-in web app. Connect an assistant only if requested. Keep tokens, cookies, raw logs and personal records out of chat and source control.

### 1. Check the host

Use the existing checkout or clone `https://github.com/mhudack/autome.git` and work from its root. Verify Git, a local Docker daemon, Bash, curl and OpenSSL. Check the Docker context, port 8000, container names `autome` and `autome-init`, volume `autome_data` and the config path below. The commands assume a **fresh install**. Preserve existing installs and credentials. If only the port is taken, change `port` below.

The [image](Dockerfile) includes React, FastAPI, MCP, PostgreSQL and an import worker. Leave `DATABASE_URL` unset for embedded PostgreSQL. [The entrypoint](scripts/start.sh) generates the database password and JWT secret in `/data/.autome-secrets`. Supply the login token privately so it doesn't print one to the container log.

### 2. Build and initialize

Run this Bash block with tracing disabled. Start the API alone for the first migration so the import worker doesn't race it. Then start the full service on the initialized volume.

```bash
set +x
set -euo pipefail
umask 077
port=8000
url="http://localhost:$port"
config="${XDG_CONFIG_HOME:-$HOME/.config}/autome"
mkdir -p "$config"
envfile="$config/login.env"
image="autome:$(git rev-parse --short HEAD)"

docker build -t "$image" .
token=$(openssl rand -hex 32)
(set -C; printf 'FULLDNA_ADMIN_TOKEN=%s\n' "$token" > "$envfile")
unset token
docker volume create autome_data
opts=(--env-file "$envfile" -e FULLDNA_SINGLE_USER=true
      -e FRONTEND_URL="$url" -e CORS_ORIGINS="$url"
      -p "127.0.0.1:$port:8000" -v autome_data:/data)

wait_for_autome() {
  for attempt in {1..120}; do
    if curl -fs --max-time 3 "$url/health" | grep -Eq '"status" *: *"healthy"'; then
      return 0
    fi
    sleep 3
  done
  return 1
}

docker run -d --rm --name autome-init "${opts[@]}" -e AUTOME_IMPORT_WORKER=0 "$image"
wait_for_autome
docker stop -t 60 autome-init
docker run -d --name autome --restart unless-stopped "${opts[@]}" "$image"
wait_for_autome
```

On failure, inspect container status and redacted diagnostics locally. Preserve the volume. A missing optional assistant in `/health` is expected on a new install. The embedded PostgreSQL app role is a superuser, so `database.rls` can report `bypassed`. Keep this configuration single-user and loopback-only.

### 3. Verify sign-in and hand off

Use the owner's local browser context when available. The [local login endpoint](backend/routers/auth.py) sets an HTTP-only session cookie. The Google sign-in route is disabled in this mode. With Playwright, use the browser context's own request client so the page inherits the cookie. Here `context` is a Playwright BrowserContext and `url` and `envfile` match the deployment above.

```python
from pathlib import Path

token = Path(envfile).read_text().strip().split("=", 1)[1]
login = context.request.post(f"{url}/api/auth/local/login", data={"token": token})
assert login.ok
assert context.request.get(f"{url}/api/auth/me").ok
page = context.new_page()
page.goto(url)
page.get_by_text("Dashboard", exact=True).first.wait_for()
```

If the owner's browser is unavailable, verify the same POST and GET with a private cookie jar and report browser sign-in as pending. An API test session only signs in that client. Report the URL, image revision, volume, credential file path and checks passed. Leave imports and external integrations off until requested.

### 4. Connect MCP if requested

With the authenticated web session, send `POST /api/auth/mcp/token?client_name=autome-local`. Store the returned `access_token` in the client's secret store and record `expires_in`. Use that bearer token for Streamable HTTP at `http://localhost:8000/api/mcp`, adjusting the port to match the deployment. Keep the owner login token separate.

For a stdio client, set `AUTOME_URL` to the base URL and `AUTOME_TOKEN` to the MCP token in its private environment. Launch `uv run --script` with the absolute path to [mcp_server/remote_server.py](mcp_server/remote_server.py). Verify `tools/list` includes `get_workouts` and `query_sql` without fetching health records. Test `query_sql` with `SELECT 1`. If it times out during first-run initialization, allow background work to finish and retry. A cloud client can't reach this loopback address. Keep the instance private unless the owner explicitly requests remote access.

### Storage and upgrades

Before an upgrade, stop the container cleanly and back up the entire `autome_data` volume, including PostgreSQL, uploads and hidden secrets. Protect the login file too. Check PostgreSQL major-version compatibility and test restoration in isolation before migrating. For an explicitly requested separate database, [Compose](docker-compose.yml) uses both `autome_pgdata` and `autome_data`. Generate fresh secrets in a private [environment file](.env.example) and bind the app port to loopback in the Compose configuration before starting it.

## Source and licensing

[Development and tests](docs/development.md) · [Analysis pipeline](pipeline/) · [Security and privacy](SECURITY.md) · [Design system](THEME.md)

Autome is [MIT licensed](LICENSE). Copyright © 2026 Mike Hudack. Third-party datasets and test inputs have [separate terms](DATA_LICENSES.md), summarized in [NOTICE](NOTICE).
