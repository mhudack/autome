# Developing Autome

## Local Development

**Prerequisites:** Python 3.12+, Node 20+, PostgreSQL 16+.

```bash
# 1. Python environment
python3 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements-hashed.txt
.venv/bin/pip install -r requirements.txt -c constraints.txt

# 2. Frontend dependencies
cd frontend && npm ci && cd ..

# 3. Configure environment
cp .env.example .env
# Edit .env with your DATABASE_URL, JWT_SECRET_KEY, and auth settings

# 4. Start the backend
.venv/bin/uvicorn backend.main:app --reload --port 8000

# In a second terminal, from the repository root
cd frontend && npm run dev
```

## External Genomic Reference Data (Downloaders)

To keep the repository clean, lightweight, and free of third-party scoring weights or non-commercial datasets, external reference databases are fetched/built locally on demand — never committed to git. See **[DATA_LICENSES.md](../DATA_LICENSES.md)** and **[NOTICE](../NOTICE)** for full licensing details.

```bash
# Build ancestry-calibrated PRS reference distributions & APOE-excluded artifacts
./scripts/download-reference-data.sh

# Inspect the available annotation commands
.venv/bin/python -m pipeline.cli --help
```

> **Note for hosted/commercial operators:** Optional downloaders exist for non-commercial or research-only sources (SNPedia, AlphaMissense, AlphaGenome). Do not enable them on a shared or commercial deployment without permission from the upstream rights holders; stick to ClinVar, ClinGen, gnomAD, CPIC, and open PGS Catalog scores.

## iOS Companion App (Capacitor)

The iOS app lives under `frontend/ios/` (with Apple Health sync, barcode scanning, and a home-screen FoodWidget).

1. Update the bundle identifier (`com.example.autome`) and App Group (`group.com.example.autome`) in `frontend/capacitor.config.ts`, `frontend/ios/App/App.xcodeproj/project.pbxproj`, and the entitlements files.
2. Set `AutomeAPIOrigin` and `AutomeAPIHost` in `frontend/ios/App/App/Info.plist` (and `VITE_API_ORIGIN` when building the web bundle).
3. Build and open in Xcode:
   ```bash
   cd frontend && VITE_API_ORIGIN=https://your-autome-host.example npm run build && npx cap sync ios && npx cap open ios
   ```

## Running Tests

```bash
# Run all unit tests + TypeScript typecheck + React Hooks ESLint
./scripts/test.sh

# Run data-license & zero-restricted-data checks
.venv/bin/python scripts/test_data_licenses.py

# Run PostgreSQL + Row-Level Security integration suite (requires Docker)
./scripts/pg-suite.sh
```

See also the [design system](../THEME.md) and [brand assets](brand-kit/).
