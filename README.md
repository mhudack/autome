# Autome

**A self-hosted health record you can query with an AI assistant.**

Autome brings your genome, blood tests, wearable data, workouts, nutrition and journal into one PostgreSQL database. You can explore it in a web app or connect an AI assistant through the Model Context Protocol (MCP).

Say your resting heart rate dropped in March. Your ring can tell you when. Your training log can tell you whether you were running more. Your journal might tell you that you stopped commuting by bike and started sleeping an extra hour. With Autome you can put those records on the same timeline and see which explanations fit.

## Questions to try

These are prompts for a connected assistant. The analysis depends on the records you've imported, the tools you've enabled and the model you use.

### Genomics and biomarkers

- Which genes associated with familial hypercholesterolemia does my genotyping array cover? Show me which sites it tested, which it missed and which had no call.
- Plot my ApoB and LDL cholesterol over time. Where do they agree or diverge? Flag any changes in lab or units.
- Which of my pharmacogenomic results have CPIC guidelines? Link the relevant guidelines and flag any calls limited by incomplete coverage.

### Quantified self

- How does my overnight HRV change in the 48 hours after a heavy training day? Account for sleep duration and day of week.
- Estimate my total daily energy expenditure from eight weeks of logged intake and trend weight. How does it compare with Oura's estimate? Show how missing food logs affect the answer.
- How has my estimated one-rep max changed relative to lean body mass over the past year? Plot both series so I can see what's driving the ratio.

### Personal experiments

- Compare my weight, strength and serum creatinine before and after I started taking creatine. How many measurements do we have on each side?
- Look for sustained shifts in my resting heart rate over the last two years. Pick the dates first, then check my journal for changes in routine around those dates.

## What you can bring in

| Data | Sources and features |
| --- | --- |
| DNA | Whole-genome VCFs and raw data from 23andMe, AncestryDNA, MyHeritage and FamilyTreeDNA. Variant annotations, pharmacogenomics, ancestry and polygenic scores. |
| Labs and imaging | PDF and CSV lab imports, biomarker histories with normalized units, and imaging reports. |
| Wearables | Oura, Withings, Peloton and Apple Health via the iOS companion app. Sleep, activity, heart rate, rides and body composition. |
| Training and nutrition | Strength and cardio sessions, planned workouts, food logs, barcode scanning and supplement history. |
| Daily notes | A journal and linked wiki, habits and mood questionnaires. |

You can start with one data source. Some genomic analyses require [additional reference data](docs/development.md#external-genomic-reference-data-downloaders). A site missing from an array is unknown. Autome keeps that distinction when reporting coverage.

## Run it locally

### Option 1: Single container (embedded PostgreSQL)

Everything — the web app, API, MCP server, and PostgreSQL — runs in one container backed by a single `/data` volume. Secrets are generated automatically into `/data/.autome-secrets` on first boot (check container logs for your generated `FULLDNA_ADMIN_TOKEN`, or pass your own via `-e FULLDNA_ADMIN_TOKEN=...`).

```sh
git clone https://github.com/mhudack/autome.git
cd autome
docker build -t autome .
docker run -d --name autome \
  -p 127.0.0.1:8000:8000 \
  -v autome_data:/data \
  autome
docker logs autome
```

Open [localhost:8000](http://localhost:8000) and sign in with `FULLDNA_ADMIN_TOKEN`.

### Option 2: Docker Compose (separate PostgreSQL container)

You'll need Git, Docker with Compose, and OpenSSL. The example configuration enables single-user mode with a local login.

```sh
git clone https://github.com/mhudack/autome.git
cd autome
cp .env.example .env
openssl rand -hex 32
openssl rand -hex 32
```

In `.env`, replace `JWT_SECRET_KEY` with the first output and `FULLDNA_ADMIN_TOKEN` with the second. Keep both private. Leave `FULLDNA_SINGLE_USER=true`.

**For access only from this machine**, change the app's port mapping in [docker-compose.yml](docker-compose.yml) to `"127.0.0.1:8000:8000"` before starting. The default mapping publishes the port on all host interfaces.

```sh
docker compose up --build
```

Open [localhost:8000](http://localhost:8000) and sign in with your `FULLDNA_ADMIN_TOKEN`. Compose stores PostgreSQL and uploaded files in separate volumes. Back up both before upgrading.

## Connect an AI assistant

Autome exposes MCP tools over Streamable HTTP at `/api/mcp`. The web app and MCP server share the same records, so you can switch clients without rebuilding your history.

For a client running on the same machine, use `http://localhost:8000/api/mcp` if it supports authenticated HTTP. For a client that expects stdio, run the [proxy](mcp_server/remote_server.py) with [uv](https://docs.astral.sh/uv/). Set `AUTOME_URL` to `http://localhost:8000` and supply a personal API token from Settings as `AUTOME_TOKEN` in the client's environment.

```sh
uv run --script mcp_server/remote_server.py
```

A cloud-hosted client needs a reachable HTTPS endpoint. Review [authentication and deployment security](SECURITY.md) before exposing an instance.

## Privacy and limitations

Self-hosting gives you control over storage. A connected AI provider can receive the records returned by tools, including genetic results and journal entries. Some tools can also write to your record. Review client permissions and the provider's data policies before connecting. Device sync and optional model integrations also communicate with external services.

Autome uses FastAPI, React and PostgreSQL. You can inspect the [analysis pipeline](pipeline/) and [MCP tool definitions](backend/mcp_tools/) to see what the software computes and what it passes to a model.

Treat exploratory analyses as leads. Missing measurements, changes in devices and overlapping interventions can all affect a result. Verify important findings with a qualified clinician before making medical decisions.

## Development and licensing

See the [development guide](docs/development.md) for local builds, tests, genomic reference data and the iOS companion app.

Autome is [MIT licensed](LICENSE). Copyright © 2026 Mike Hudack. Third-party datasets and test inputs have [separate terms](DATA_LICENSES.md), summarized in [NOTICE](NOTICE).
