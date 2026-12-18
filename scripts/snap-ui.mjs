#!/usr/bin/env node
/**
 * Capture mobile (390x844 iPhone 15) and desktop (1280x800) screenshots plus
 * basic layout diagnostics (horizontal overflow, small touch targets on mobile)
 * for any built `frontend/dist` or running URL.
 *
 * Usage:
 *   node scripts/snap-ui.mjs --out /tmp/snaps
 *   node scripts/snap-ui.mjs --routes /,/supplements,/workouts,/food --out /tmp/snaps --dark
 *   node scripts/snap-ui.mjs --url http://127.0.0.1:5173 --routes / --out /tmp/snaps
 */

import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const REPO = path.resolve(__dirname, '..')
const require = createRequire(import.meta.url)

function loadPlaywright() {
  const candidates = [
    process.env.PLAYWRIGHT_PATH,
    path.join(os.homedir(), '.local/share/mise/installs/playwright/latest/node_modules/playwright'),
    'playwright',
  ].filter(Boolean)
  for (const c of candidates) {
    try {
      return require(c)
    } catch {
      // try next
    }
  }
  throw new Error('Playwright not found. Set PLAYWRIGHT_PATH or install playwright.')
}

function parseArgs(argv) {
  const args = {
    out: '/tmp/autome-snaps',
    dist: path.join(REPO, 'frontend', 'dist'),
    url: null,
    routes: ['/', '/supplements', '/supplements/1', '/workouts', '/food'],
    dark: false,
    modalDemo: false,
  }
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i]
    if (a === '--out' && argv[i + 1]) args.out = argv[++i]
    else if (a === '--dist' && argv[i + 1]) args.dist = argv[++i]
    else if (a === '--url' && argv[i + 1]) args.url = argv[++i]
    else if (a === '--routes' && argv[i + 1]) args.routes = argv[++i].split(',').map((s) => s.trim()).filter(Boolean)
    else if (a === '--dark') args.dark = true
    else if (a === '--modal-demo') args.modalDemo = true
  }
  return args
}

function startStaticServer(distDir) {
  const root = path.resolve(distDir)
  const mime = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'application/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.webp': 'image/webp',
    '.json': 'application/json',
    '.woff2': 'font/woff2',
    '.woff': 'font/woff',
  }
  const server = http.createServer((req, res) => {
    const cleanUrl = (req.url || '/').split('?')[0]
    let decoded = ''
    try {
      decoded = decodeURIComponent(cleanUrl).replace(/^\/+/, '')
    } catch {
      decoded = ''
    }
    let filePath = path.resolve(root, decoded || 'index.html')
    if (!filePath.startsWith(root + path.sep) && filePath !== root) {
      filePath = path.join(root, 'index.html')
    }
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      filePath = path.join(root, 'index.html')
    }
    const ext = path.extname(filePath)
    res.writeHead(200, { 'Content-Type': mime[ext] || 'application/octet-stream' })
    fs.createReadStream(filePath).pipe(res)
  })
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port }))
  })
}

function buildMockFixtures() {
  // Strictly synthetic demo data — never real user records.
  const now = new Date()
  now.setUTCHours(12, 0, 0, 0)
  const today = now.toISOString().slice(0, 10)
  const dates30 = Array.from({ length: 30 }, (_, i) => {
    const d = new Date(now)
    d.setUTCDate(d.getUTCDate() - (29 - i))
    return d.toISOString().slice(0, 10)
  })
  const vo2Dates = [150, 115, 80, 45, 5].map((daysAgo) => {
    const d = new Date(now)
    d.setUTCDate(d.getUTCDate() - daysAgo)
    return d.toISOString().slice(0, 10)
  })

  const supplements = [
    {
      id: 1,
      name: 'Vitamin D3',
      kind: 'supplement',
      brand: 'Demo Labs',
      morning_dose: '2000 IU',
      evening_dose: null,
      category: 'Vitamins',
      info_url: 'https://example.com/vitamin-d3',
      image_url: null,
      notes: 'Synthetic demo note: taken with breakfast for daily baseline.',
      active_ingredients: [{ name: 'Cholecalciferol', amount: 2000, unit: 'IU' }],
      target_biomarkers: ['Vitamin D'],
      start_date: '2026-06-01',
      end_date: null,
      end_reason: null,
      position: 0,
      created_at: '2026-01-10T00:00:00',
      archived_at: null,
      current_period_id: 101,
      period_count: 2,
      form: 'softgel',
      frequency: 'daily',
    },
    {
      id: 2,
      name: 'Magnesium Glycinate',
      kind: 'supplement',
      brand: 'Example Botanicals',
      morning_dose: null,
      evening_dose: '200 mg',
      category: 'Minerals',
      info_url: null,
      image_url: null,
      notes: 'Synthetic demo note: evening dose before bed.',
      active_ingredients: [{ name: 'Magnesium', amount: 200, unit: 'mg' }],
      target_biomarkers: [],
      start_date: '2026-04-01',
      end_date: null,
      end_reason: null,
      position: 1,
      created_at: '2026-04-01T00:00:00',
      archived_at: null,
      current_period_id: 102,
      period_count: 1,
      form: 'capsule',
      frequency: 'daily',
    },
    {
      id: 3,
      name: 'Atorvastatin',
      kind: 'prescription',
      brand: 'Generic',
      morning_dose: null,
      evening_dose: '10 mg',
      category: 'Cardiovascular',
      info_url: null,
      image_url: null,
      notes: 'Synthetic demo prescription entry for UI verification.',
      active_ingredients: [{ name: 'Atorvastatin', amount: 10, unit: 'mg' }],
      target_biomarkers: ['LDL Cholesterol'],
      start_date: '2026-02-01',
      end_date: null,
      end_reason: null,
      position: 2,
      created_at: '2026-02-01T00:00:00',
      archived_at: null,
      current_period_id: 103,
      period_count: 1,
      form: 'tablet',
      frequency: 'daily',
    },
    {
      id: 4,
      name: 'Omega-3 EPA/DHA',
      kind: 'supplement',
      brand: 'Demo Labs',
      morning_dose: '1000 mg',
      evening_dose: null,
      category: 'Lipids',
      info_url: null,
      image_url: null,
      notes: 'Synthetic demo note: taken with morning meal.',
      active_ingredients: [{ name: 'Omega-3 Fatty Acids', amount: 1000, unit: 'mg' }],
      target_biomarkers: [],
      start_date: '2026-03-01',
      end_date: null,
      end_reason: null,
      position: 3,
      created_at: '2026-03-01T00:00:00',
      archived_at: null,
      current_period_id: 104,
      period_count: 1,
      form: 'softgel',
      frequency: 'daily',
    },
  ]

  return {
    today,
    dates30,
    vo2Dates,
    supplements,
    dnaContext: {
      dna_matches: {
        '1': [
          {
            kind: 'variant',
            gene: 'VDR',
            label: 'Note · Vitamin D Receptor',
            severity: 'info',
            detail: 'Synthetic demo genetic note explaining collapsible info-badge layout on mobile.',
            link: '/dna?q=VDR',
          },
        ],
        '3': [
          {
            kind: 'cpic',
            gene: 'SLCO1B1',
            label: 'Caution · SLCO1B1 Decreased Function',
            severity: 'warn',
            detail: 'Synthetic demo CPIC warning explaining expanded caution-card layout on mobile.',
            link: '/dna?q=SLCO1B1',
          },
        ],
      },
      intake_tips: {
        '1': 'take with a meal containing dietary fat for absorption',
        '3': 'can be taken any time of day with or without food',
      },
      overlaps: [
        {
          ingredient: 'Magnesium',
          total_text: '250 mg',
          items: [
            { id: 1, name: 'Vitamin D3', dose: '50 mg' },
            { id: 2, name: 'Magnesium Glycinate', dose: '200 mg' },
          ],
        },
      ],
      blood_draw_dates: ['2026-02-15', '2026-05-15'],
    },
  }
}

async function attachMockRoutes(page, fx) {
  await page.route('**/api/**', async (route) => {
    const url = route.request().url()
    const ok = (body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

    if (url.includes('/api/auth/me') || url.includes('/api/auth/status')) {
      return ok({ authenticated: true, user: { email: 'demo@autome.test', name: 'Demo User', picture: '' } })
    }
    if (url.includes('/api/imports')) {
      const started = new Date(Date.now() - 4 * 60 * 1000).toISOString()
      const ready = new Date(Date.now() - 2 * 60 * 1000).toISOString()
      const doneAt = new Date(Date.now() - 12 * 60 * 1000).toISOString()
      return ok({
        active_count: 1,
        imports: [
          {
            id: 'imp-demo-genome-1',
            source: 'import_jobs',
            domain: 'genome',
            job_type: 'genome_bundle',
            filename: 'demo-wgs-30x.tar.gz',
            secondary_filename: null,
            status: 'running',
            status_line: 'Computing PRS, AlphaGenome & WGS scores…',
            error_code: null,
            current_stage: 'scoring',
            progress_current: 640,
            progress_total: 1080,
            stages: [
              { key: 'upload', label: 'Upload', status: 'completed', detail: null, current: null, total: null, started_at: started, completed_at: started },
              { key: 'unpack', label: 'Unpack & verify', status: 'completed', detail: 'Bundle verified', current: null, total: null, started_at: started, completed_at: started },
              { key: 'callability', label: 'Build callability index', status: 'completed', detail: '1,240,000 callable blocks', current: null, total: null, started_at: started, completed_at: started },
              { key: 'load_variants', label: 'Load variants', status: 'completed', detail: '4,820,000 variants loaded', current: 4820000, total: 4820000, started_at: started, completed_at: ready },
              { key: 'qc', label: 'Genome QC', status: 'completed', detail: 'QC complete', current: null, total: null, started_at: ready, completed_at: ready },
              { key: 'annotations', label: 'Annotate variants', status: 'completed', detail: 'ClinVar & PharmGKB matched', current: null, total: null, started_at: ready, completed_at: ready },
              { key: 'scoring', label: 'Risk, PGx & AI scores', status: 'running', detail: 'AlphaGenome AVI 640 / 1,080', current: 640, total: 1080, started_at: ready, completed_at: null },
              { key: 'synthesis', label: 'DNA insights & brief', status: 'pending', detail: null, current: null, total: null, started_at: null, completed_at: null },
            ],
            result_summary: null,
            data_ready_at: ready,
            created_at: started,
            started_at: started,
            completed_at: null,
            updated_at: new Date().toISOString(),
            heartbeat_at: new Date().toISOString(),
            can_retry: false,
            can_cancel: true,
            cancel_requested: false,
          },
          {
            id: 'imp-demo-lab-2',
            source: 'import_jobs',
            domain: 'lab',
            job_type: 'lab_pdf',
            filename: 'Quest-Lipid-Panel-2026-06.pdf',
            secondary_filename: null,
            status: 'completed',
            status_line: 'Imported 34 biomarkers',
            error_code: null,
            current_stage: null,
            progress_current: 34,
            progress_total: 34,
            stages: [
              { key: 'upload', label: 'Upload', status: 'completed', detail: null, current: null, total: null, started_at: doneAt, completed_at: doneAt },
              { key: 'extract', label: 'Extract PDF text', status: 'completed', detail: null, current: null, total: null, started_at: doneAt, completed_at: doneAt },
              { key: 'parse', label: 'Parse biomarkers', status: 'completed', detail: '34 biomarkers', current: null, total: null, started_at: doneAt, completed_at: doneAt },
              { key: 'save', label: 'Save results', status: 'completed', detail: '34 saved', current: null, total: null, started_at: doneAt, completed_at: doneAt },
            ],
            result_summary: { biomarkers_saved: 34 },
            data_ready_at: doneAt,
            created_at: doneAt,
            started_at: doneAt,
            completed_at: doneAt,
            updated_at: doneAt,
            heartbeat_at: doneAt,
            can_retry: false,
            can_cancel: false,
            cancel_requested: false,
          },
        ],
      })
    }
    if (url.includes('/api/upload/status')) {
      return ok({
        has_genome: true,
        genome_variants: 4820000,
        last_genome_import: '2026-06-15',
        has_array: false,
        array_snps: 0,
        lab_reports: 4,
        lab_biomarkers: 142,
        imaging_studies: 1,
        food_days: 90,
        workout_count: 84,
      })
    }
    if (url.includes('/api/upload/jobs')) return ok([])
    if (url.includes('/api/upload/history')) return ok({ genome: [], labs: [], imaging: [], food: [], workouts: [] })
    if (url.includes('/api/genome/brief')) {
      return ok({
        status: 'ready',
        error: null,
        stale: false,
        apoe_included: false,
        agy_available: true,
        can_generate: true,
        brief: {
          id: 1,
          apoe_included: false,
          engine: 'agy',
          model: 'agy-genomics',
          title: 'Your Genome & Labs Brief',
          summary_md:
            '### The Bottom Line\n' +
            'Most of your core blood work looks steady — your fasting glucose, liver enzymes, and iron stores are all comfortably in range. The main number to watch is LDL cholesterol, which measured 148 mg/dL on Jun 10, 2026 (well above the <100 mg/dL reference target and up from 126 mg/dL in February), adding modest long-term cardiovascular risk worth addressing early.\n\n' +
            'Two other small flags look much calmer in context: total bilirubin was 1.8 mg/dL (above the 0.2–1.2 mg/dL range) because of a benign inherited gene pattern, and kidney filtration (eGFR) shifted slightly from 92 to 84 mL/min/1.73m² — still solidly normal and worth a routine check on your next draw rather than urgent concern.\n\n' +
            '### What Stands Out\n' +
            '- **[DNA explains your high bilirubin](#insight:ugt1a1-bilirubin):** Your total bilirubin sat at 1.8 mg/dL on Jun 10, 2026 (reference 0.2–1.2 mg/dL), while your liver enzymes stayed completely normal — matching an inherited UGT1A1 pattern that clears bilirubin more slowly without harming the liver.\n' +
            '- **Your cholesterol needs a closer look:** LDL cholesterol rose to 148 mg/dL (target <100 mg/dL) and ApoB (cholesterol-carrying particles) reached 112 mg/dL (reference 40–90 mg/dL), aligning with a higher-than-average genetic tendency for heart disease.\n' +
            '- **Kidney filtration dipped slightly but stays normal:** Your eGFR moved from 92 to 84 mL/min/1.73m² (normal ≥60), a small shift that commonly reflects hydration or recent training and simply merits watching over time.\n' +
            '- **Early-stage AI research note:** An AI research model flagged a predicted gene-regulation effect near [BRCA1](https://deepmind.google.com/science/alphagenome/atlas?q=chr17:43094464:G%3EA&m=variant) (early-stage research only, not a medical finding or diagnosis).\n\n' +
            '### Medications to Flag\n' +
            '**[Your DNA flags statins and reflux drugs](#insight:pgx-statins-reflux).** Your liver clears certain statins — especially simvastatin and standard-dose atorvastatin — more slowly than usual. That can raise the chance of muscle aches if a doctor starts at a typical dose.\n\n' +
            'Your genetics also affect how quickly you break down common acid-reflux medicines (proton pump inhibitors like omeprazole). Mention both to your doctor or pharmacist before starting a new prescription so they can choose the best drug and dose.\n\n' +
            '### Your Action Plan\n' +
            '1. **Set a cholesterol plan with your doctor:** Review your LDL (148 mg/dL) and ApoB (112 mg/dL) and agree on lifestyle targets or medication options, plus a 3-to-6-month retest.\n' +
            '2. **Share your medication profile early:** Flag your statin and reflux-drug genetics before filling any new cholesterol or acid-reflux prescription.\n' +
            '3. **Note your benign bilirubin pattern:** Mention UGT1A1 at routine checkups so elevated bilirubin with normal liver enzymes is not mistaken for liver injury, and recheck eGFR hydrated on your next panel.',
          highlights: [
            {
              category: 'Labs & Genes',
              headline: 'DNA explains your high bilirubin',
              detail: 'Total bilirubin is 1.8 mg/dL with normal liver enzymes, matching a benign UGT1A1 pattern.',
            },
            {
              category: 'Medications',
              headline: 'Your DNA flags statins and reflux drugs',
              detail: 'Slower clearance for select statins and altered processing for common acid-reflux medicines.',
            },
          ],
          explanations: [
            {
              id: 'ugt1a1-bilirubin',
              category: 'Labs & Genes',
              title: 'DNA explains your high bilirubin',
              summary: 'Your total bilirubin sits above the standard lab range (1.8 mg/dL vs 0.2–1.2 mg/dL) because of a benign, inherited UGT1A1 gene pattern rather than liver damage.',
              metrics: [
                {
                  label: 'Latest total bilirubin',
                  value: '1.8 mg/dL (Jun 10, 2026)',
                  note: 'Reference range 0.2–1.2 mg/dL · up modestly from 1.5 mg/dL in Feb 2026',
                },
                {
                  label: 'Liver enzymes (ALT / AST)',
                  value: 'ALT 22 U/L · AST 24 U/L',
                  note: 'Both comfortably inside normal reference limits',
                },
                {
                  label: 'Genetic factor',
                  value: 'Two copies of a UGT1A1 variant',
                  note: 'Common benign Gilbert-type bilirubin clearance pattern',
                },
              ],
              paragraphs: [
                'Bilirubin is a normal yellow breakdown product made when your body recycles old red blood cells. The UGT1A1 enzyme in your liver tags bilirubin so it can be cleared smoothly.',
                'When you carry two copies of a reduced-activity UGT1A1 variant, your liver clears bilirubin a bit more slowly — especially during fasting, hard exercise, illness, or poor sleep. That pushes total bilirubin above the standard cutoff even though your liver itself is completely healthy.',
                'Because your core liver injury markers (ALT and AST) are normal, an isolated bilirubin bump in this range typically reflects this benign inherited trait rather than liver disease.',
              ],
              what_to_do: 'Let new doctors know about your UGT1A1 pattern so mildly high bilirubin does not trigger unnecessary liver workups. Still check in with a clinician if bilirubin climbs sharply, liver enzymes rise, or you ever notice yellowing of your eyes or skin.',
              link: { label: 'View bilirubin labs', url: '/blood?biomarker=bilirubin' },
            },
            {
              id: 'pgx-statins-reflux',
              category: 'Medications',
              title: 'Your DNA flags statins and reflux drugs',
              summary: 'Two well-established medication genes affect how your body clears select statins and common acid-reflux drugs.',
              metrics: [
                {
                  label: 'Statin transport (SLCO1B1)',
                  value: 'Decreased liver uptake',
                  note: 'Higher blood levels and muscle-ache risk with simvastatin and higher-dose atorvastatin',
                },
                {
                  label: 'Reflux drug breakdown (CYP2C19)',
                  value: 'Altered metabolism',
                  note: 'Affects proton pump inhibitors such as omeprazole and pantoprazole',
                },
              ],
              paragraphs: [
                'Your liver pulls certain statins out of the bloodstream more slowly than average. If you and your doctor ever decide to use a statin for cholesterol, starting at a lower dose or choosing a less affected option (such as rosuvastatin or pravastatin) helps keep muscle side effects low.',
                'Separately, your CYP2C19 enzyme changes how long common acid-reflux drugs stay active in your body, so a pharmacist or physician may adjust the dose or pick an alternative if you need one.',
              ],
              what_to_do: 'Share your Autome Medications tab with your doctor or pharmacist before starting any new cholesterol or acid-reflux medicine — never stop or change an existing prescription on your own.',
              link: { label: 'Open Medications tab', url: '/dna?tab=medications' },
            },
          ],
          citations: [
            { label: 'DNA Brief', url: '/dna?tab=insights', kind: 'lab' },
            { label: 'Medications', url: '/dna?tab=medications', kind: 'pgx' },
            {
              label: 'AlphaGenome Atlas · BRCA1 (research)',
              url: 'https://deepmind.google.com/science/alphagenome/atlas?q=chr17:43094464:G%3EA&m=variant',
              kind: 'alphagenome',
            },
          ],
          status: 'ready',
          error: null,
          generated_at: '2026-06-15T10:00:00Z',
          has_research_avi: true,
        },
      })
    }
    if (url.includes('/api/genome/source')) {
      return ok({
        has_genome: true,
        sources: [
          {
            id: 1,
            kind: 'wgs',
            provider: 'dante',
            label: 'Whole genome',
            is_primary: true,
            variant_count: 4820000,
            imported_at: '2026-06-15T10:00:00Z',
            superseded_at: null,
          },
        ],
      })
    }
    if (url.includes('/api/dna/insights')) {
      return ok({
        status: 'ready',
        progress: 100,
        progress_message: null,
        started_at: null,
        cancel_requested: false,
        generated_at: '2026-06-15T10:00:00Z',
        domains: [],
        reconciliations: [],
        gwas_tail: { associations: 0, traits: 0 },
      })
    }
    if (url.includes('/api/actions')) {
      return ok({ open: [], snoozed: [], done: [] })
    }
    if (url.includes('/api/genome/apoe')) {
      return ok({ status: 'hidden', diplotype: null, summary: null })
    }
    if (url.includes('/api/genome/qc')) {
      return ok({ has_qc: false })
    }
    if (url.includes('/api/dna/genes-vs-reality')) return ok({ items: [] })
    if (url.includes('/api/blood-tests/summary')) {
      return ok({ total_reports: 4, total_biomarkers: 142, last_test: '2026-06-10', flagged_count: 1 })
    }
    if (url.includes('/api/blood-tests/calm-brief') || url.includes('/api/blood-tests/latest')) {
      return ok({ reports: [], biomarkers: [], categories: [], flagged: [], in_range: [], contextual: [], next_draw: [] })
    }
    if (url.includes('/api/imaging/summary')) return ok({ total_studies: 1 })
    if (url.includes('/api/imaging/studies')) return ok({ studies: [] })
    if (url.includes('/api/food/imports')) return ok({ imports: [] })
    if (url.includes('/api/food/favorites') || url.includes('/api/food/recent') || url.includes('/api/food/entries')) return ok([])
    if (url.includes('/api/workouts/summary')) return ok({ strong_workouts: 84, total_workouts: 112 })
    if (url.includes('/api/features')) return ok({ habits: true, mike_only: false, glp1: false, gratitude: false })
    if (url.includes('/api/preferences/dashboard-layout')) {
      return ok({
        order: ['daily', 'workouts', 'biometrics', 'food_body', 'food', 'habits'],
        hidden: [],
      })
    }
    if (url.includes('/api/preferences')) return ok({ units: { body_weight: 'lb', lifting: 'lb', energy: 'kcal' } })
    if (url.includes('/api/location/today')) return ok({ date: fx.today, tz: 'Europe/London', local_time: '08:15', utc_date: fx.today })
    if (url.includes('/api/oura/auth/status')) return ok({ connected: true })
    if (url.includes('/api/withings/auth/status')) return ok({ connected: true })
    if (url.includes('/api/insights/correlations') || url.includes('/api/correlations')) {
      return ok({ findings: [], summary: { total: 0, new_count: 0, by_category: {} } })
    }
    // HUD-548: the Daily Brief tab (synthetic narrative + Fitness Brief).
    if (/\/api\/insights\/life(\?|$)/.test(url)) {
      return ok({
        narrative: {
          content:
            'A new lipid panel landed on June 12th, and it is the first since March. [ApoB](/blood?biomarker=ApoB) fell from 96 to 84 mg/dL over those three months, the same stretch in which average daily fiber rose from 24 g to 36 g over the last 60 days.\n\nThe two moved together, which fits what fiber does to cholesterol reabsorption in the gut. A repeat panel in about six months would show whether 84 mg/dL is the new baseline or a good week.',
          generated_at: '2026-06-15T04:00:00Z',
        },
        domains: [],
        total: 0,
        dismissed_count: 0,
        generated_at: '2026-06-15T04:00:00Z',
        run: { status: 'complete', progress: 100, message: null, error_code: null, started_at: null },
      })
    }
    if (url.includes('/api/workouts/insights-brief')) {
      const coverage = {
        workouts_90d: 38, strength_sessions_90d: 24, muscles_worked_14d: 11, body_comp_points_90d: 60,
        dexa_scans: 1, nutrition_days_30d: 27, cardio_weeks_12w: 12, recovery_days_14d: 14, has_any_data: true,
      }
      return ok({
        status: 'ready', error: null, stale: false, agy_available: true, can_generate: true, coverage,
        brief: {
          engine: 'anthropic', title: 'Strength holding while cardio climbs',
          summary_md: 'Synthetic demo brief. Your composite strength index held within 2% over 90 days while weekly Zone 2 minutes rose from 110 to 150.',
          highlights: [], explanations: [], citations: [], coverage, status: 'ready',
          generated_at: '2026-06-14T09:00:00Z',
        },
      })
    }
    if (url.includes('/api/insights/life/summary')) {
      return ok({ count: 3, generated_at: '2026-06-15T06:00:00Z', headline: 'VO2 max reached 47.0 while strength held steady across 4 compound lifts.' })
    }
    if (url.includes('/api/health/phenoage')) {
      return ok({ available: true, phenoage: 37.8, chronological_age: 42.0, delta: -4.2, as_of_date: '2026-05-15' })
    }
    if (url.includes('/api/oura/zone2')) {
      return ok({
        zone2: { min_bpm: 126, max_bpm: 144 },
        weekly_goal_minutes: 150,
        daily: fx.dates30.map((date, i) => ({ date, minutes: i % 2 === 0 ? 32 : 0 })),
        weekly: Array.from({ length: 8 }, (_, i) => ({
          week_start: `2026-04-${String(20 + i).padStart(2, '0')}`,
          minutes: 120 + (i % 4) * 20,
          goal: 150,
          pct: Math.round(((120 + (i % 4) * 20) / 150) * 100),
        })),
        this_week: { minutes: 135, goal: 150, pct: 90 },
      })
    }
    if (url.includes('/api/oura/cardiovascular-age')) {
      return ok({
        data: fx.dates30.slice(-14).map((day, i) => ({ day, value: 39 - (i % 2) * 0.5 })),
        latest: { day: fx.today, value: 38.5 },
        chronological_age: 42.0,
      })
    }
    if (url.includes('/api/oura/spo2')) {
      const series = fx.dates30.map((day, i) => ({
        day,
        spo2_average: Number((97.4 - (i % 5 === 0 ? 1.1 : (i % 3) * 0.3)).toFixed(1)),
        breathing_disturbance_index: i === 12 ? 6 : i === 21 ? 5 : (i % 4),
      }))
      const spo2Vals = series.map((p) => p.spo2_average)
      const bdiVals = series.map((p) => p.breathing_disturbance_index)
      return ok({
        data: series,
        total: series.length,
        latest: series[series.length - 1],
        avg_spo2: Number((spo2Vals.reduce((a, b) => a + b, 0) / spo2Vals.length).toFixed(1)),
        min_spo2: Math.min(...spo2Vals),
        avg_bdi: Number((bdiVals.reduce((a, b) => a + b, 0) / bdiVals.length).toFixed(1)),
        max_bdi: Math.max(...bdiVals),
      })
    }
    if (url.includes('/api/oura/sleep') || url.includes('/api/oura/activity') || url.includes('/api/oura/readiness') || url.includes('/api/oura/stress') || url.includes('/api/oura/heart-rate')) {
      return ok({ data: [], total: 0 })
    }
    if (url.includes('/api/oura/daily/')) {
      return ok({ day: fx.today, sleep: null, activity: null, readiness: null, sleep_sessions: [], heart_rate_summary: null })
    }
    if (url.includes('/api/oura/summary')) {
      return ok({
        total_days: 30,
        first_date: fx.dates30[0],
        last_date: fx.dates30[fx.dates30.length - 1],
        avg_sleep_score: 83.2,
        avg_activity_score: 81.5,
        avg_readiness_score: 84.1,
        avg_steps: 9420,
        avg_active_calories: 580,
        total_heart_rate_records: 8400,
        avg_stress_high: 65,
        avg_recovery_high: 112,
      })
    }
    if (url.includes('/api/oura/vo2-max')) {
      const vals = [44.5, 45.2, 45.8, 46.4, 47.0]
      const pts = fx.vo2Dates.map((day, idx) => ({
        day,
        value: vals[idx],
        source: 'oura',
        method: 'Oura estimate',
      }))
      return ok({
        data: pts,
        all_time_data: pts,
        latest: pts[pts.length - 1],
        delta: 2.5,
        source: 'oura',
        age_years: 42,
        sex: 'male',
        freshness: {
          last_measured: pts[pts.length - 1].day,
          days_ago: 5,
          out_of_date: false,
          out_of_date_after_days: 90,
        },
      })
    }
    if (url.includes('/api/oura/scores')) {
      return ok({
        data: fx.dates30.slice().reverse().map((day, idx) => ({
          day,
          sleep_score: 78 + ((idx * 3) % 13),
          readiness_score: 81 + ((idx * 5) % 12),
          activity_score: 76 + ((idx * 7) % 15),
          total_sleep_duration: 26400 + (idx % 5) * 900,
          average_hrv: 48 + (idx % 12),
          active_calories: 520 + (idx % 6) * 65,
        })),
      })
    }
    if (url.includes('/api/oura/trends')) {
      const isHrv = url.includes('avg_hrv')
      return ok({
        data: fx.dates30.map((day, i) => ({
          day,
          value: isHrv ? 46 + (i % 14) : 52 + (i % 5),
        })),
      })
    }
    if (url.includes('/api/withings/summary')) {
      return ok({ latest_weight: 82.4, latest_fat_ratio: 15.8, weight_change_30d: -1.2, fat_ratio_change_30d: -0.6, last_date: fx.today })
    }
    if (url.includes('/api/withings/latest')) {
      return ok({ weight: 82.4, fat_ratio: 15.8, date: fx.today })
    }
    if (url.includes('/api/withings/trend')) {
      const isFat = url.includes('fat')
      return ok({
        data: fx.dates30.map((date, i) => ({
          date,
          value: isFat ? 16.4 - i * 0.02 : 83.6 - i * 0.04,
        })),
      })
    }
    if (url.includes('/api/apple-health/vitals')) return ok({ data: [] })
    if (url.includes('/api/food/log')) {
      return ok({
        date: fx.today,
        meals: {
          breakfast: [
            { id: 1, log_date: fx.today, meal: 'breakfast', food_name: 'Greek yogurt, whey isolate & blueberries', servings: 1, calories: 520, protein: 52, carbs: 46, fat: 12, fiber: 8, created_at: `${fx.today}T08:15:00Z` },
          ],
          lunch: [
            { id: 2, log_date: fx.today, meal: 'lunch', food_name: 'Grilled salmon salad with avocado and quinoa', servings: 1, calories: 900, protein: 72, carbs: 72, fat: 34, fiber: 14, created_at: `${fx.today}T13:05:00Z` },
          ],
          dinner: [],
          snacks: [],
        },
      })
    }
    if (url.includes('/api/food/caffeine')) {
      return ok({
        date: fx.today,
        total_caffeine: 190,
        entries: [
          { id: 11, food_name: 'Double espresso', caffeine: 130, logged_at: `${fx.today}T07:45:00Z`, meal: 'breakfast' },
          { id: 12, food_name: 'Matcha latte', caffeine: 60, logged_at: `${fx.today}T12:30:00Z`, meal: 'lunch' },
        ],
      })
    }
    if (url.includes('/api/food/alcohol')) {
      return ok({
        date: fx.today,
        total_alcohol_drinks: 0,
        week_drinks: 3,
        weekly_guideline: 14,
        entries: [],
        week_by_day: fx.dates30.slice(-7).map((date, idx) => ({
          date,
          drinks: idx === 2 ? 1 : idx === 5 ? 2 : 0,
          tracked: true,
        })),
      })
    }
    if (url.includes('/api/food/summary')) {
      return ok({
        date: fx.today,
        total_calories: 1420,
        total_protein: 124,
        total_carbs: 118,
        total_fat: 46,
        total_fiber: 22,
        total_sugar: 18,
        total_sodium: 1420,
        total_caffeine: 190,
        total_alcohol_drinks: 0,
        calorie_goal: 2300,
        goal_mode: 'deficit',
        adjusted_calorie_goal: 2300,
        active_calories: 585,
        burned_calories: 2740,
        meals: {},
      })
    }
    if (url.includes('/api/food/goals')) {
      return ok({
        calorie_goal: 2250,
        protein_goal: 165,
        carbs_goal: 200,
        fat_goal: 75,
        fiber_goal: 35,
        protein_pct: 30,
        carbs_pct: 40,
        fat_pct: 30,
        activity_adjustment: true,
        goal_mode: 'deficit',
        calorie_deficit: 400,
        food_region: 'US',
        adjusted_calorie_goal: 2300,
        today_active_calories: 585,
        today_total_calories: 2740,
        is_set: true,
      })
    }
    if (url.includes('/api/food/energy-balance')) {
      return ok({
        date: fx.today,
        body: { measured_on: fx.today, weight_kg: 82.4, lean_mass_kg: 69.4, fat_ratio: 15.8 },
        bmr: { formula: 'Katch-McArdle', equation: '370 + 21.6 * lean_mass', value: 1869, oura_implied_resting: 2155 },
        burn: { total_calories: 2150, active_calories: 585, resting_calories: 1565, source: 'oura' },
        goal: {
          mode: 'deficit',
          base_goal: 2250,
          calorie_deficit: 400,
          adjusted_calorie_goal: 2280,
          floored: false,
          min_deficit_goal: 1600,
          planning_burn: 2680,
          typical_burn: 2740,
          burn_basis: 'so_far',
          typical_days: 14,
          end_of_day_goal_estimate: 2340,
          end_of_day_burn_estimate: 2740,
        },
        intake: { calories: 1420, entries: 2, remaining: 860, net_vs_burn: -730 },
        workouts: [],
      })
    }
    if (url.includes('/api/food/balance') || url.includes('/api/food/calorie-balance')) {
      const mDays = url.match(/[?&]days=(\d+)/)
      const requestedDays = Math.max(1, Math.min(365, mDays ? Number(mDays[1]) : 30))
      const anchor = new Date(`${fx.today}T12:00:00Z`)
      const dates = Array.from({ length: requestedDays }, (_, i) => {
        const d = new Date(anchor)
        d.setUTCDate(d.getUTCDate() - (requestedDays - 1 - i))
        return d.toISOString().slice(0, 10)
      })
      return ok({
        start_date: dates[0],
        end_date: dates[dates.length - 1],
        protein_goal: 165,
        carbs_goal: 200,
        fat_goal: 75,
        fiber_goal: 35,
        daily: dates.map((date, i) => {
          const isToday = date === fx.today
          // Gentle multi-week drift + realistic day-to-day noise so 14-day moving
          // averages show clear, smooth curves without left-edge truncation.
          const wave = Math.sin(i * 0.24)
          const swing = Math.cos(i * 0.65)
          const burned = Math.round(2680 + wave * 120)
          const goal = burned - 400
          if (isToday) {
            // Unfinished today (partial intake): should not drag down 14d MA or stats.
            return {
              date,
              consumed: 1420,
              burned: 2150,
              goal: 2300,
              net_burn: -730,
              net_goal: -880,
              protein: 124,
              carbs: 118,
              fat: 46,
              fiber: 22,
            }
          }
          const netBurn = Math.round(-260 + wave * 190 + swing * 210)
          const consumed = Math.max(1500, burned + netBurn)
          return {
            date,
            consumed,
            burned,
            goal,
            net_burn: netBurn,
            net_goal: consumed - goal,
            protein: Math.round(162 + wave * 18 + swing * 16),
            carbs: Math.round(195 + wave * 24 + swing * 20),
            fat: Math.round(68 + wave * 9 + swing * 8),
            fiber: Math.round(33 + wave * 6 + swing * 5),
          }
        }),
      })
    }
    if (url.includes('/api/workouts/log/active')) {
      return ok({
        id: 901,
        name: 'Upper Push / Pull',
        start_time: '2026-06-15T07:40:00Z',
        end_time: null,
        timezone: 'Europe/London',
        duration_seconds: null,
        notes: null,
        status: 'in_progress',
        sets: [],
        exercise_count: 3,
        set_count: 8,
        total_volume: 3200,
        calories: null,
        exercise_notes: {},
      })
    }
    if (url.includes('/api/workouts/home') || url.includes('/api/workouts/dashboard')) {
      return ok({
        has_any: true,
        oura_connected: true,
        active: {
          id: 901,
          name: 'Upper Push / Pull',
          start_time: '2026-06-15T07:40:00Z',
          exercise_count: 3,
          set_count: 8,
        },
        planned_today: [],
        week: { sessions: 4, hard_sets: 42, avg_sessions_8w: 4.4, avg_hard_sets_8w: 44, week_start: '2026-06-15' },
        last_strength: { id: '1', source: 'manual', name: 'Upper Push / Pull', date: '2026-06-14', days_ago: 1 },
        recent: [{ id: '1', source: 'manual', name: 'Upper Push / Pull', date: '2026-06-14', duration_seconds: 3720 }],
        weeks: Array.from({ length: 12 }, (_, i) => {
          const d = new Date('2026-03-30T00:00:00Z')
          d.setUTCDate(d.getUTCDate() + i * 7)
          const z2 = 110 + (i % 4) * 20
          return {
            week_start: d.toISOString().slice(0, 10),
            tonnage_kg: 9200 + i * 320,
            hard_sets: 36 + (i % 10),
            strength_sessions: 3,
            zone2_minutes: z2,
            zone2_goal_met: z2 >= 150,
          }
        }),
        zone2_goal_minutes: 150,
        zone2_range: { min_bpm: 126, max_bpm: 144 },
      })
    }
    if (url.includes('/api/workouts/fitness-brief')) {
      return ok({
        as_of: fx.today,
        profile: { age_years: 42, sex: 'male' },
        strength_index: {
          delta_90d_pct: 4.8,
          tracked_count: 4,
          improving_count: 3,
          declining_count: 0,
          series: [
            { date: '2026-03-20', value: 100.0 },
            { date: '2026-04-04', value: 101.2 },
            { date: '2026-04-19', value: 100.8 },
            { date: '2026-05-04', value: 102.4 },
            { date: '2026-05-19', value: 103.5 },
            { date: '2026-06-03', value: 104.1 },
            { date: '2026-06-15', value: 104.8 },
          ],
        },
        vo2_max: fx.vo2Dates.map((date, idx) => ({
          date,
          value: [44.5, 45.2, 45.8, 46.4, 47.0][idx],
          source: 'oura',
          method: 'Oura estimate',
        })),
        lifts: [
          { exercise_name: 'Back Squat', display_name: 'Back Squat', pattern: 'quads', role: 'Quad & axial bone load', current_e1rm_kg: 122, prev_90d_e1rm_kg: 115, pr_e1rm_kg: 122, delta_90d_pct: 6.2, sessions_90d: 10, total_sessions: 24, plateau: false, last_date: '2026-06-12', is_pr: true, points: [114, 116, 118, 120, 122].map((e1rm_kg, i) => ({ date: `2026-05-0${i + 1}`, e1rm_kg, max_weight_kg: 100, max_reps: 5, volume_kg: 2400, top_set_weight_kg: 100, top_set_reps: 5 })) },
          { exercise_name: 'Bench Press', display_name: 'Bench Press', pattern: 'push', role: 'Pressing strength', current_e1rm_kg: 98, prev_90d_e1rm_kg: 95, pr_e1rm_kg: 98, delta_90d_pct: 3.1, sessions_90d: 9, total_sessions: 22, plateau: false, last_date: '2026-06-14', is_pr: false, points: [94, 95, 96, 97, 98].map((e1rm_kg, i) => ({ date: `2026-05-0${i + 1}`, e1rm_kg, max_weight_kg: 82, max_reps: 5, volume_kg: 1900, top_set_weight_kg: 82, top_set_reps: 5 })) },
          { exercise_name: 'Deadlift', display_name: 'Deadlift', pattern: 'posterior', role: 'Hip hinge & posterior chain', current_e1rm_kg: 152, prev_90d_e1rm_kg: 144, pr_e1rm_kg: 152, delta_90d_pct: 5.4, sessions_90d: 8, total_sessions: 18, plateau: false, last_date: '2026-06-11', is_pr: true, points: [142, 145, 147, 150, 152].map((e1rm_kg, i) => ({ date: `2026-05-0${i + 1}`, e1rm_kg, max_weight_kg: 130, max_reps: 5, volume_kg: 2600, top_set_weight_kg: 130, top_set_reps: 5 })) },
        ],
        muscle_balance: [
          { key: 'push', label: 'Push (Chest & Delts)', weekly_sets: 10, total_sets_28d: 40, target_low: 6, target_high: 12, status: 'ok', top_exercises: ['Bench Press'] },
          { key: 'pull', label: 'Pull (Back & Biceps)', weekly_sets: 9, total_sets_28d: 36, target_low: 6, target_high: 12, status: 'ok', top_exercises: ['Pull-Up'] },
          { key: 'quads', label: 'Quads (Squat & Lunge)', weekly_sets: 8, total_sets_28d: 32, target_low: 6, target_high: 12, status: 'ok', top_exercises: ['Back Squat'] },
          { key: 'posterior', label: 'Posterior Chain (Hinge)', weekly_sets: 4, total_sets_28d: 16, target_low: 6, target_high: 10, status: 'low', top_exercises: ['Deadlift'] },
        ],
        cardio_zones: { available: true, vigorous_threshold_bpm: 148, peak_threshold_bpm: 162, vigorous_minutes_28d: 24, peak_minutes_28d: 8, days_since_vigorous: 4, weeks: [] },
      })
    }
    if (url.includes('/api/workouts/planned')) return ok([])
    if (url.includes('/api/workouts/list')) {
      return ok([
        { id: 'w1', name: 'Upper Push / Pull', date: fx.today, start_time: `${fx.today}T08:00:00Z`, duration_seconds: 3720, source: 'strong', activity_type: 'strength', calories: 420, distance: null, exercise_count: 6, set_count: 18, total_volume: 6840, intensity: null, average_heart_rate: null, max_heart_rate: null, status: 'completed', zone2_minutes: 14 },
        { id: 'w2', name: 'Zone 2 Ride', date: fx.dates30[fx.dates30.length - 2], start_time: null, duration_seconds: 2700, source: 'oura', activity_type: 'cycling', calories: 380, distance: null, exercise_count: null, set_count: null, total_volume: null, intensity: 'moderate', average_heart_rate: 134, max_heart_rate: 148, status: null, zone2_minutes: 38 },
      ])
    }
    if (url.includes('/api/workouts/unified')) {
      return ok({
        workouts: [
          { id: 'w1', name: 'Upper Push / Pull', date: fx.today, duration_minutes: 62, source: 'strong', activity_type: 'strength', total_volume_kg: 6840 },
          { id: 'w2', name: 'Zone 2 Ride', date: fx.dates30[fx.dates30.length - 2], duration_minutes: 45, source: 'apple_health', activity_type: 'cycling', avg_hr: 134 },
        ],
        total: 2,
      })
    }
    if (url.includes('/api/habits/list')) {
      return ok([
        { id: 1, name: 'Morning sunlight', frequency_type: 'daily', frequency_value: 1, current_streak: 14 },
        { id: 2, name: 'No caffeine after 2pm', frequency_type: 'daily', frequency_value: 1, current_streak: 9 },
        { id: 3, name: 'Zone 2 cardio (3×/wk)', frequency_type: 'weekly', frequency_value: 3, current_streak: 6 },
      ])
    }
    if (url.includes('/api/habits/completions/range')) {
      return ok({ '1': { '2026-11-26': 1, '2026-11-27': 1 }, '2': { '2026-11-25': 1, '2026-11-26': 1 }, '3': { '2026-11-25': 1 } })
    }
    if (url.includes('/api/supplements/list')) return ok(fx.supplements)
    if (url.includes('/api/supplements/periods')) {
      return ok(fx.supplements.map((s) => ({
        definition_id: s.id, name: s.name, kind: s.kind, morning_dose: s.morning_dose,
        evening_dose: s.evening_dose, start_date: s.start_date, end_date: s.end_date,
      })))
    }
    if (url.includes('/api/supplements/context')) return ok(fx.dnaContext)
    if (/\/api\/supplements\/1\/impact/.test(url)) {
      return ok({ biomarkers: [], available_biomarkers: ['Vitamin D', 'Calcium'], dna_matches: fx.dnaContext.dna_matches['1'], intake_tip: fx.dnaContext.intake_tips['1'], side_effects: [] })
    }
    if (/\/api\/supplements\/1\/periods/.test(url)) {
      return ok([
        { id: 101, brand: 'Demo Labs', morning_dose: '2000 IU', evening_dose: null, notes: 'Synthetic demo current period.', start_date: '2026-06-01', end_date: null, created_at: '2026-06-01T08:00:00', form: 'softgel', frequency: 'daily', end_reason: null },
        { id: 100, brand: 'Demo Labs', morning_dose: '1000 IU', evening_dose: null, notes: 'Synthetic demo prior period.', start_date: '2026-01-10', end_date: '2026-05-31', created_at: '2026-01-10T08:00:00', form: 'softgel', frequency: 'daily', end_reason: 'dose_change' },
      ])
    }
    if (/\/api\/supplements\/1\/notes/.test(url)) return ok({ page: null, blocks: [] })
    if (/\/api\/supplements\/1\/wiki-references/.test(url)) return ok([])
    if (/\/api\/supplements\/1$/.test(url)) return ok(fx.supplements[0])

    if (url.includes('/api/wiki/today')) {
      const includeFull = url.includes('include=full') || url.includes('include=blocks')
      return ok({
        id: 1,
        title: fx.today,
        content: '',
        mode: 'outline',
        mood: 'good',
        blocks: includeFull
          ? [
              { id: 101, page_id: 1, parent_block_id: null, position: 0, content: 'Morning sunlight walk and reviewed [[Health Stack]] notes.', created_at: `${fx.today}T07:45:00Z` },
              { id: 102, page_id: 1, parent_block_id: null, position: 1, content: 'Taken [[supp:Magnesium Glycinate]] and read [[book:Outlive]].', created_at: `${fx.today}T08:15:00Z` },
              { id: 103, page_id: 1, parent_block_id: null, position: 2, content: 'Zone 2 session felt steady; follow up on [[Training Notes]].', created_at: `${fx.today}T12:30:00Z` },
            ]
          : [],
        aliases: [],
        is_daily: true,
        created_at: `${fx.today}T07:00:00Z`,
        updated_at: `${fx.today}T12:30:00Z`,
      })
    }
    if (url.includes('/api/wiki/pages')) {
      return ok([
        { id: 1, title: fx.today, is_daily: true, mood: 'good', updated_at: `${fx.today}T12:30:00Z` },
        { id: 2, title: fx.dates30[fx.dates30.length - 2], is_daily: true, mood: 'excellent', updated_at: `${fx.dates30[fx.dates30.length - 2]}T19:00:00Z` },
        { id: 10, title: 'Health Stack', is_daily: false, mood: null, updated_at: `${fx.today}T09:00:00Z` },
        { id: 11, title: 'Training Notes', is_daily: false, mood: null, updated_at: `${fx.today}T09:00:00Z` },
        { id: 12, title: 'Reading List', is_daily: false, mood: null, updated_at: `${fx.today}T09:00:00Z` },
      ])
    }
    if (/\/api\/wiki\/page\/[^/]+\/properties/.test(url)) {
      return ok({ properties: {}, collection: null })
    }
    if (url.includes('/api/wiki/page/')) {
      const title = decodeURIComponent(new URL(url).pathname.slice('/api/wiki/page/'.length))
      const isDaily = /^\d{4}-\d{2}-\d{2}$/.test(title)
      return ok({
        id: isDaily ? 1 : 10,
        title,
        content: '',
        mode: 'outline',
        mood: isDaily ? 'good' : null,
        blocks: isDaily
          ? [
              { id: 101, page_id: 1, parent_block_id: null, position: 0, content: 'Morning sunlight walk and reviewed [[Health Stack]] notes.', created_at: `${fx.today}T07:45:00Z` },
              { id: 102, page_id: 1, parent_block_id: null, position: 1, content: 'Taken [[supp:Magnesium Glycinate]] and read [[book:Outlive]].', created_at: `${fx.today}T08:15:00Z` },
              { id: 103, page_id: 1, parent_block_id: null, position: 2, content: 'Zone 2 session felt steady; follow up on [[Training Notes]].', created_at: `${fx.today}T12:30:00Z` },
            ]
          : [
              { id: 201, page_id: 10, parent_block_id: null, position: 0, content: 'Core reading: [[book:Outlive]] and [[Reading List]].' },
              { id: 202, page_id: 10, parent_block_id: null, position: 1, content: 'Daily stack: [[supp:Vitamin D3]] and [[supp:Magnesium Glycinate]].' },
              { id: 203, page_id: 10, parent_block_id: null, position: 2, content: 'Key lift focus: [[exercise:Back Squat]] alongside [[Training Notes]].' },
            ],
        aliases: [],
        is_daily: isDaily,
        created_at: `${fx.today}T07:00:00Z`,
        updated_at: `${fx.today}T12:30:00Z`,
      })
    }
    if (url.includes('/api/wiki/backlinks/')) {
      return ok([
        {
          page: { id: 2, title: fx.dates30[fx.dates30.length - 2], is_daily: true, updated_at: `${fx.dates30[fx.dates30.length - 2]}T19:00:00Z` },
          matches: [{ kind: 'block', id: 501, content: 'Updated [[Health Stack]] and reviewed [[Training Notes]].', children: [] }],
        },
      ])
    }
    if (url.includes('/api/wiki/concept-context/')) {
      return ok({
        concept: 'health stack',
        path: [{ id: 'health', label: 'Health', has_page: true }],
        members: [{ id: 'training notes', label: 'Training Notes', has_page: true }],
        member_count: 1,
        children: [],
        child_count: 0,
        related: [{ id: 'reading list', label: 'Reading List', has_page: true, count: 3 }],
      })
    }
    if (/\/api\/wiki\/day\/[^/]+\/location/.test(url)) {
      return ok({
        day: fx.today,
        has_fixes: true,
        tz_source: 'gps',
        primary_tz: 'Europe/London',
        start_tz: 'Europe/London',
        place: 'London',
        places_visited: ['London'],
        distance_km: 4.2,
        weather: { temp_max_c: 18, temp_min_c: 11, temp_max_f: 64, temp_min_f: 52, conditions: 'Partly cloudy', cloud_cover_pct: 40, precipitation_mm: 0, aqi: null },
        visits: [],
      })
    }
    if (url.includes('/api/wiki/resolve-batch')) {
      const resolveMap = {
        'book:Outlive': { type: 'book', id: 1, title: 'Outlive', author: 'Peter Attia', href: '/books' },
        'supp:Vitamin D3': { type: 'supp', id: 1, title: 'Vitamin D3', dose: '2000 IU', href: '/supplements/1' },
        'supp:Magnesium Glycinate': { type: 'supp', id: 2, title: 'Magnesium Glycinate', dose: '200 mg', href: '/supplements/2' },
        'exercise:Back Squat': { type: 'exercise', id: 'Back Squat', title: 'Back Squat', workout_count: 24, max_weight: 120, href: '/workouts' },
      }
      const body = JSON.parse(route.request().postData() || '{}')
      const items = Array.isArray(body.items) ? body.items : []
      return ok({ results: items.map((it) => resolveMap[`${it.type}:${it.q}`] ?? null) })
    }
    if (url.includes('/api/wiki/resolve')) {
      const u = new URL(url)
      const key = `${u.searchParams.get('type')}:${u.searchParams.get('q')}`
      const resolveMap = {
        'book:Outlive': { type: 'book', id: 1, title: 'Outlive', author: 'Peter Attia', href: '/books' },
        'supp:Vitamin D3': { type: 'supp', id: 1, title: 'Vitamin D3', dose: '2000 IU', href: '/supplements/1' },
        'supp:Magnesium Glycinate': { type: 'supp', id: 2, title: 'Magnesium Glycinate', dose: '200 mg', href: '/supplements/2' },
        'exercise:Back Squat': { type: 'exercise', id: 'Back Squat', title: 'Back Squat', workout_count: 24, max_weight: 120, href: '/workouts' },
      }
      if (!resolveMap[key]) return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: 'not found' }) })
      return ok(resolveMap[key])
    }
    if (url.includes('/api/location/places/by-title')) return ok({ place: null, visits: [] })

    return ok({})
  })
}

async function auditPage(page) {
  return page.evaluate(() => {
    const overflow = document.documentElement.scrollWidth - window.innerWidth
    const smallTargets = []
    const els = document.querySelectorAll('button, a, input[type="checkbox"], input[type="radio"], select')
    for (const el of els) {
      const r = el.getBoundingClientRect()
      if (r.width === 0 || r.height === 0) continue
      const style = window.getComputedStyle(el)
      if (style.visibility === 'hidden' || style.display === 'none') continue
      if (r.height < 40 && r.width < 320) {
        const label = (el.getAttribute('aria-label') || el.textContent || el.tagName).trim().replace(/\s+/g, ' ').slice(0, 32)
        smallTargets.push({ tag: el.tagName.toLowerCase(), h: Math.round(r.height), w: Math.round(r.width), label })
      }
    }
    return {
      overflowPx: Math.max(0, Math.round(overflow)),
      scrollHeight: document.documentElement.scrollHeight,
      smallTargetCount: smallTargets.length,
      smallestExamples: smallTargets.slice(0, 8),
    }
  })
}

async function main() {
  const args = parseArgs(process.argv)
  fs.mkdirSync(args.out, { recursive: true })
  const { chromium } = loadPlaywright()

  let staticHandle = null
  let baseUrl = args.url
  if (!baseUrl) {
    staticHandle = await startStaticServer(args.dist)
    baseUrl = `http://127.0.0.1:${staticHandle.port}`
  }

  const browser = await chromium.launch({
    executablePath: fs.existsSync('/opt/google/chrome/chrome') ? '/opt/google/chrome/chrome' : undefined,
  })
  const fx = buildMockFixtures()
  const viewports = [
    { name: 'mobile-390', width: 390, height: 844, isMobile: true, hasTouch: true },
    { name: 'desktop-1280', width: 1280, height: 800, isMobile: false, hasTouch: false },
  ]
  const themes = args.dark ? ['light', 'dark'] : ['light']
  const report = []

  try {
    for (const vp of viewports) {
      for (const theme of themes) {
        const context = await browser.newContext({
          viewport: { width: vp.width, height: vp.height },
          isMobile: vp.isMobile,
          hasTouch: vp.hasTouch,
          colorScheme: theme,
        })
        const page = await context.newPage()
        await page.addInitScript((t) => {
          localStorage.setItem('theme', t)
          if (t === 'dark') document.documentElement.classList.add('dark')
          else document.documentElement.classList.remove('dark')
        }, theme)
        if (!args.url) await attachMockRoutes(page, fx)

        for (const r of args.routes) {
          const slug = r === '/' ? 'dashboard' : r.replace(/^\/+/, '').replace(/[^a-z0-9]+/gi, '_')
          await page.goto(`${baseUrl}${r}`, { waitUntil: 'networkidle' })
          await page.waitForTimeout(450)
          // A deep link (`/insights#genome-labs`): wait for lazy content above
          // it to settle, then record where the target landed (HUD-548). It
          // should sit at or near the top of the viewport.
          let anchorTop
          const anchor = r.includes('#') ? r.slice(r.indexOf('#') + 1) : ''
          if (anchor) {
            await page.waitForTimeout(3000)
            anchorTop = await page.evaluate((id) => {
              const el = document.getElementById(id)
              return el ? Math.round(el.getBoundingClientRect().top) : null
            }, anchor)
          }
          const metrics = { ...(await auditPage(page)), ...(anchor ? { anchorTop } : {}) }
          const file = path.join(args.out, `${slug}__${vp.name}__${theme}.png`)
          await page.screenshot({ path: file, fullPage: true })
          report.push({ route: r, viewport: vp.name, theme, file, ...metrics })

          if (args.modalDemo && r === '/dna') {
            const insightBtn = page.locator('button[data-insight-id="ugt1a1-bilirubin"]:visible').first()
            if (await insightBtn.isVisible().catch(() => false)) {
              await insightBtn.click()
              await page.waitForTimeout(250)
              const dialogFile = path.join(args.out, `dna_brief_insight_dialog__${vp.name}__${theme}.png`)
              await page.screenshot({ path: dialogFile, fullPage: false })
              const dialogMetrics = await auditPage(page)
              report.push({ route: '/dna (brief insight dialog)', viewport: vp.name, theme, file: dialogFile, ...dialogMetrics })
            }
          }
          if (args.modalDemo && r === '/upload') {
            const trayBtn = page.locator('button[aria-label^="Imports"]:visible').first()
            if (await trayBtn.isVisible().catch(() => false)) {
              await trayBtn.click()
              await page.waitForTimeout(250)
              const trayFile = path.join(args.out, `upload_tray_open__${vp.name}__${theme}.png`)
              await page.screenshot({ path: trayFile, fullPage: false })
              const trayMetrics = await auditPage(page)
              report.push({ route: '/upload (activity tray)', viewport: vp.name, theme, file: trayFile, ...trayMetrics })
            }
          }
          if (args.modalDemo && r === '/supplements' && theme === 'light') {
            const stopBtn = page.locator('button:has-text("Stop / Pause")').first()
            if (await stopBtn.isVisible().catch(() => false)) {
              await stopBtn.click()
              await page.waitForTimeout(250)
              const modalFile = path.join(args.out, `supplements_stop_modal__${vp.name}__${theme}.png`)
              await page.screenshot({ path: modalFile, fullPage: false })
              report.push({ route: '/supplements (stop modal)', viewport: vp.name, theme, file: modalFile, overflowPx: 0 })
            }
          }
        }
        await context.close()
      }
    }
  } finally {
    await browser.close()
    staticHandle?.server.close()
  }

  console.log(JSON.stringify(report, null, 2))
  const overflows = report.filter((r) => r.overflowPx > 0)
  if (overflows.length) {
    console.error(`\nWARNING: horizontal overflow detected on ${overflows.length} view(s)`)
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
