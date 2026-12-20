# <img src="docs/brand-kit/assets/svg/autome-app-icon-pine.svg" width="38" alt=""> Autome

Autome is a [hosted](https://automehealth.com/) or self-hosted self-knowledge platform that combines biometrics, DNA, food and workout logging, smart scale data, lab tests, supplements data, mood tracking and diary into one platform. 

It's personal software, developed mostly with Claude Opus 5.5 and Gemini Neon. It integrates Oura, Apple Health, Strong, DNA and more into a _single database_ that's accessible with a friendly UI and via MCP.

With Autome you can ask questions like "Has my deadlift improved since I increased my protein intake?" or "Is my cholesterol better or worse than predicted by my genome alone?" or "Do I sleep better or worse if I work out in the evening?" 

Autome has improved my life -- I'm leaner, stronger, happier and more aware of how my body and mind work -- and I hope it can do the same for you. I hope you enjoy it.

## Integrate your body and mind with your agents

Combine:

* Wearable data
* Workouts
* Food logging
* Weigh-ins and body composition
* Your full genome
* Lab tests
* Supplement stack
* Mood data
* Your diary, if you keep one

All in one place, with a beautiful and informative interface and full bi-directional MCP server. 

## Why do this?

So you can answer questions like:

* Is my cholesterol high because of lifestyle or genetics, and how can I manage it most effectively?
* Do I sleep better or worse after lifting in the evening?
* Is my deadlift progressing? How can I progress it faster?
* What time should _I_ stop caffeine?
* How has my mood been impacted by the addition of more Zone 2 cardio since last month?
* Has adding more Omega-3s to my supplement stack helped with inflammation?

Autome drives true self knowledge.

## Open source and self-hosted

This distribution of Autome is entirely open source and self-hosted. If you would prefer a hosted version (running the same codebase) you can sign up at [automehealth.com](https://automehealth.com).

An agent of your choice should be able to quickly and easily install this open source version on a container of your choice.

## Currently supported integrations

* Wearables
    * Oura
    * Other wearables via Apple HealthKit
* Smart Scales
    * Withings
    * Apple HealthKit
* Blood Pressure Devices
    * Withings
    * Apple HealthKit
* DNA Sequencing
    * genome.computer `.genome` bundles
    * AncestryDNA
    * MyHeritage
    * FamilyTreeDNA
    * Whole-genome VCFs
    * 23AndMe
    * Nebula Genomics
* Lab Tests
    * Most lab vendors
* Workout Tracking
    * Strong
* Food Logging
    * MyFitnessPal
    * Apple HealthKit
* Mobile Operating Systems
    * iOS (via TestFlight and your own Apple developer account)

It's really easy to add additional integrations. Just ask your agent to do it. Please ask your agent to submit them as a PR back to this repo so others can benefit too.

## Some fun screenshots

![Today overview showing sleep, readiness, activity, weight, body fat, biological age, and daily food log with calorie and macro progress](docs/screenshots/today-overview.png)

![Daily food log showing calorie intake against goal and total burn, macro progress bars, and logged meals](docs/screenshots/food-log.png)

![Workout overview showing 90-day strength changes, weekly cardio minutes and training targets for four lifts](docs/screenshots/workouts.png)

![Front and back muscle map with the glutes selected and a breakdown of direct sets, secondary work and cycling over 14 days](docs/screenshots/muscle-map.png)

![Weight, body fat and photo estimates aligned with calorie balance and protein intake. The two balance estimates are −104 and −935 kcal per day.](docs/screenshots/body-trends.png)

![Rotatable body model with torso selected, seven-day muscle estimates by limb, left-right differences and recent lifting volume](docs/screenshots/segmental-composition.png)

![LDL cholesterol detail view with historical trend chart, interpretation, DNA context including polygenic risk score and SLCO1B1 genotype, and actionable recommendations](docs/screenshots/biomarker-detail.png)

![Genetic findings beside measured LDL-C, ApoB, iron and liver markers, with a separate section for medication genetics](docs/screenshots/genetics-and-labs.png)

![Polygenic health and trait scores showing percentiles, variant counts, and related PGS Catalog models](docs/screenshots/polygenic-scores.png)

![Pharmacogenomics view showing medications processed differently by genotype with actionable CPIC/FDA dosing guidance](docs/screenshots/pharmacogenomics.png)

## More on genomics

You can upload a variety of genome files and get full annotation, ancestry data, polygenic scores and pharmacogenomics. If you also upload lab tests you get comparison and understanding of _both_ your labs and your genome in one place. This is surprisingly useful!

## Agent integration

Autome exposes [Model Context Protocol tools](backend/mcp_tools/tools/) over Streamable HTTP. A connected assistant can call `get_workouts` for the actual sets, `compare_biometrics` for two date ranges or `lookup_variants` for a specific site. For questions that cut across those tools, [`query_sql`](backend/mcp_tools/tools/meta.py) can list available tables, describe columns and join keys, and run a read-only `SELECT` scoped to the caller.

![Assistant connected to Autome answering how exercise after 5 pm impacts sleep by cross-referencing a year of Oura workouts with 339 nights of sleep](docs/screenshots/agent-sleep-analysis.png)

> **Late training.** Compare overnight HRV after evening lifting sessions with days when I only lifted in the morning. Match by weekday and sleep duration. Show the dates you included, then check my journal for travel on those dates.

> **Creatine.** Find the first date I logged creatine. Plot weight, squat strength and serum creatinine for the eight weeks on either side. Count the observations in each window and mark any changes in lab units.

> **Find the change first.** Find the largest sustained shift in my resting heart rate over two years. Pick the date before reading my journal. Then look for changes in routine within two weeks of that date. Give me the SQL so I can rerun it.

The assistant can also log a meal, correct a set or update a wiki page. **A connected model provider can receive whatever its tools return**, including genetic calls and journal entries. Review write permissions and [what leaves the host](SECURITY.md) before connecting a client. Device sync also communicates with external services.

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
