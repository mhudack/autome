import { CoverageLabel } from '../components/genome/CoverageLabel'
import { useGenomeSource } from '../hooks/useGenomeSource'
import { ApoeHidden } from '../components/genome/ApoeChoice'
import type { ReactNode } from 'react'
import { useParams, useLocation, Link } from 'react-router-dom'
import { FindingCard, significanceHue } from '../components/genome/FindingCard'
import { backThen, readBackLink } from '../lib/backLink'
import { useBackHere } from '../hooks/useBackHere'
import { ApiError } from '../services/api'
import { useQuery } from '@tanstack/react-query'
import { GenotypeDisplay } from '../components/variants/GenotypeDisplay'
import { GenomeGate } from '../components/genome/NoGenome'

interface GeneVariant {
  id: number
  rsid: string | null
  chrom: string
  pos: number
  ref: string
  alt: string
  genotype: string | null
  zygosity: string | null
  magnitude: number | null
  repute: string | null
  summary: string | null
  clinical_significance: string | null
  phenotype: string | null
}

interface PharmGKBHit {
  rsid: string | null
  drug: string | null
  phenotype_category: string | null
  significance: string | null
  phenotype: string | null
  evidence_level: string | null
  summary: string | null
}

interface GWASHit {
  rsid: string | null
  trait: string | null
  mapped_trait: string | null
  p_value: number | null
  or_beta: number | null
  risk_allele: string | null
  risk_allele_freq: number | null
  study: string | null
}

interface ClinGenValidity {
  disease: string | null
  mondo_id: string | null
  moi: string | null
  classification: string | null
  online_report: string | null
  gcep: string | null
}

interface ClinGenVariant {
  rsid: string | null
  disease: string | null
  classification: string | null
  criteria: string | null
  report_link: string | null
  vcep: string | null
}

interface WikiBacklink {
  page_title: string
  block_id: number
  content: string
}

interface GeneResponse {
  gene: string
  variant_count: number
  max_magnitude: number | null
  clinical_significance_counts: Record<string, number>
  variants: GeneVariant[]
  pharmgkb: PharmGKBHit[]
  gwas: GWASHit[]
  clingen_gene_validity: ClinGenValidity[]
  clingen_variants: ClinGenVariant[]
  wiki_backlinks: WikiBacklink[]
  /** HUD-66: the APOE page while the person has not chosen to see APOE. */
  hidden_by_preference?: boolean
}

/** GET /api/variants/by-gene/:gene. A failure carries its status
 *  (ApiError): only a 404 is "no variants". */
export async function fetchGene(symbol: string): Promise<GeneResponse> {
  const res = await fetch(`/api/variants/by-gene/${encodeURIComponent(symbol)}`, {
    credentials: 'include',
  })
  if (!res.ok) throw new ApiError(res.status)
  return res.json()
}

export function useGene(symbol: string | undefined) {
  return useQuery<GeneResponse>({
    queryKey: ['gene', symbol],
    queryFn: () => fetchGene(symbol!),
    enabled: !!symbol,
  })
}

/** "Uncertain_significance" → "Uncertain significance": ClinVar's terms in
 *  words, the same in the header line and the table. */
function formatSig(sig: string): string {
  const t = sig.replace(/_/g, ' ')
  return t.charAt(0).toUpperCase() + t.slice(1)
}

function clinSigColor(sig: string | null): string {
  if (!sig) return ''
  return significanceHue(sig) || 'text-neutral-900 dark:text-white'
}

/** ClinGen's gene-disease classification says how well established the
 *  link is: a confidence, so weight, not hue. */
function clinGenClassColor(cls: string | null): string {
  if (!cls) return 'text-neutral-500 dark:text-neutral-400'
  const c = cls.toLowerCase()
  if (c.includes('definitive') || c.includes('strong')) return 'text-neutral-900 dark:text-white font-semibold'
  if (c.includes('moderate')) return 'text-neutral-700 dark:text-neutral-300 font-medium'
  return 'text-neutral-500 dark:text-neutral-400'
}

/** Ink, dotted underline (THEME.md "Links"). */
const LINK_CLS =
  'text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid'

function fmtPValue(p: number | null): string {
  if (p == null) return '—'
  if (p === 0) return '0'
  if (p < 1e-6) return p.toExponential(1)
  return p.toPrecision(2)
}

/** A section is a FindingCard: small-caps label, the count as its aside.
 *  A table inside scrolls sideways within the card, never the page. */
function Section({ title, count, children, pad = false }: { title: string; count?: number; children: ReactNode; pad?: boolean }) {
  return (
    <FindingCard label={title} aside={count}>
      <div className={pad ? 'divide-y divide-neutral-100 dark:divide-neutral-800' : 'overflow-x-auto'}>{children}</div>
    </FindingCard>
  )
}

const TRY_AGAIN_CLS =
  'inline-flex items-center min-h-8 px-3 rounded-full text-[11px] uppercase tracking-[0.14em] border border-neutral-300 dark:border-neutral-700 text-neutral-900 dark:text-white hover:bg-neutral-50 dark:hover:bg-neutral-900/60 disabled:opacity-50'
const TITLE_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
const BACK_FALLBACK = { to: '/dna', label: 'DNA' }

/** Back link and the gene symbol as a small-caps title, over every state of
 *  the page, as the variant page does. */
function GeneHeader({ gene, children }: { gene: string; children?: ReactNode }) {
  const { state } = useLocation()
  const back = readBackLink(state, BACK_FALLBACK)
  // An rsID keeps its case ("‹ rs1801133"); a section name is small caps.
  const rsid = /^rs\d+$/i.test(back.label)
  return (
    <header className="space-y-1.5">
      <Link
        to={back.to}
        state={backThen(state)}
        className={`inline-block mb-2 text-[10px] tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white ${rsid ? 'normal-case' : 'uppercase'}`}
      >
        ‹ {back.label}
      </Link>
      <h1 className={TITLE_CLS}>{gene}</h1>
      {children}
    </header>
  )
}

// For someone with no genome, the genome empty state instead.
export default function GeneDetail() {
  return <GenomeGate><GeneDetailPage /></GenomeGate>
}

const PAGE_CLS = 'max-w-3xl mx-auto space-y-4 sm:space-y-5'

function GeneDetailPage() {
  const { gene } = useParams<{ gene: string }>()
  const { data, isLoading, error, refetch, isFetching } = useGene(gene)
  // Each variant link brings the reader back to this gene, keeping the way
  // back from here (the variant this page was opened from, and its own).
  const backHere = useBackHere(gene ?? '', useLocation().state)
  const { isArray, chipLabel } = useGenomeSource()
  // On a chip genome a gene's list holds only what the chip read; the rest
  // is not tested, never "no variants" (spec §4.4).
  const chipLine = isArray ? `${chipLabel} array genotypes` : null

  if (!gene) return null

  if (isLoading) {
    return <div className="text-sm text-neutral-500 dark:text-neutral-400">Loading {gene}…</div>
  }

  if (error || !data) {
    // Only a confirmed 404 is "no variants"; anything else failed.
    const absent = error instanceof ApiError && error.status === 404
    return (
      <div className={PAGE_CLS}>
        <GeneHeader gene={gene}>
          <p className="text-sm text-neutral-500 dark:text-neutral-400">
            {!absent ? `${gene} didn't load.`
              : isArray ? `No variant calls at the positions the ${chipLabel} chip assayed.`
              : 'No variants found for this gene in your data.'}
          </p>
          {!absent && (
            <button type="button" onClick={() => refetch()} disabled={isFetching} className={TRY_AGAIN_CLS}>
              Try again
            </button>
          )}
        </GeneHeader>
      </div>
    )
  }

  if (data.hidden_by_preference) {
    return (
      <div className={PAGE_CLS}>
        <GeneHeader gene={data.gene}>
          <ApoeHidden />
        </GeneHeader>
      </div>
    )
  }

  return (
    <div className={PAGE_CLS}>
      <GeneHeader gene={data.gene}>
        <p className="text-sm tabular-nums text-neutral-600 dark:text-neutral-400">
          {data.variant_count} variant{data.variant_count === 1 ? '' : 's'}
          {data.max_magnitude != null && ` · max SNPedia magnitude ${data.max_magnitude.toFixed(1)}`}
        </p>
        {chipLine && <CoverageLabel>{chipLine}</CoverageLabel>}
        {Object.keys(data.clinical_significance_counts).length > 0 && (
          <p className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
            {Object.entries(data.clinical_significance_counts).map(([sig, n], i) => (
              <span key={sig}>
                {i > 0 && <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>}
                <span className={clinSigColor(sig)}>{formatSig(sig)}</span> {n}
              </span>
            ))}
          </p>
        )}
      </GeneHeader>

      {/* Variants */}
      <Section title="Variants" count={data.variants.length}>
          <ul className="sm:hidden divide-y divide-neutral-100 dark:divide-neutral-800">
            {data.variants.map((v) => (
              <li key={v.id} className="px-4 py-3 space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 min-w-0">
                  <span className="font-mono text-sm">
                    {v.rsid ? (
                      <Link to={`/variant/${v.rsid}`} state={backHere} className={LINK_CLS}>{v.rsid}</Link>
                    ) : (
                      <span className="text-neutral-400">—</span>
                    )}
                  </span>
                  <span className="text-sm">
                    <GenotypeDisplay genotype={v.genotype} refAllele={v.ref} alt={v.alt} zygosity={v.zygosity} />
                  </span>
                  <span className="text-xs tabular-nums text-neutral-900 dark:text-white">
                    Mag {v.magnitude != null ? v.magnitude.toFixed(1) : '—'}
                  </span>
                </div>
                {v.summary && <p className="text-sm text-neutral-700 dark:text-neutral-300">{v.summary}</p>}
                {v.clinical_significance && (
                  <p className={`text-sm ${clinSigColor(v.clinical_significance)}`}>
                    <span className="font-medium">{formatSig(v.clinical_significance)}</span>
                    {v.phenotype && <span className="text-xs text-neutral-500 dark:text-neutral-400"> · {v.phenotype}</span>}
                  </p>
                )}
              </li>
            ))}
          </ul>
          <table className="hidden sm:table w-full text-sm">
            <thead className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
              <tr>
                <th className="px-3 py-2 text-left">rsID</th>
                <th className="px-3 py-2 text-left">Genotype</th>
                <th className="px-3 py-2 text-left">Mag</th>
                <th className="px-3 py-2 text-left">SNPedia</th>
                <th className="px-3 py-2 text-left">Clinical</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800">
              {data.variants.map((v) => (
                <tr key={v.id} className="hover:bg-neutral-50 dark:hover:bg-neutral-900/60">
                  <td className="px-3 py-2 font-mono">
                    {v.rsid ? (
                      <Link to={`/variant/${v.rsid}`} state={backHere} className={LINK_CLS}>
                        {v.rsid}
                      </Link>
                    ) : (
                      <span className="text-neutral-400">—</span>
                    )}
                  </td>
                  <td className="px-3 py-2">
                    <GenotypeDisplay
                      genotype={v.genotype}
                      refAllele={v.ref}
                      alt={v.alt}
                      zygosity={v.zygosity}
                    />
                  </td>
                  <td className="px-3 py-2 tabular-nums text-neutral-900 dark:text-white">
                    {v.magnitude != null ? v.magnitude.toFixed(1) : '—'}
                  </td>
                  <td className="px-3 py-2 text-neutral-700 dark:text-neutral-300">
                    {v.summary ? (
                      <span className="line-clamp-2">{v.summary}</span>
                    ) : (
                      <span className="text-neutral-400">—</span>
                    )}
                  </td>
                  <td className={`px-3 py-2 ${clinSigColor(v.clinical_significance)}`}>
                    {v.clinical_significance ? (
                      <div>
                        <div className="font-medium">{formatSig(v.clinical_significance)}</div>
                        {v.phenotype && (
                          <div className="text-xs text-neutral-500 dark:text-neutral-400 line-clamp-1">
                            {v.phenotype}
                          </div>
                        )}
                      </div>
                    ) : (
                      <span className="text-neutral-400">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
      </Section>

      {/* PharmGKB drug interactions */}
      {data.pharmgkb.length > 0 && (
        <Section title="Drug interactions (PharmGKB)" count={data.pharmgkb.length} pad>
          <div className="contents">
            {data.pharmgkb.map((p, i) => (
              <div
                key={i}
                className="px-4 sm:px-5 py-3"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-medium text-neutral-900 dark:text-white">{p.drug || '—'}</span>
                      {p.phenotype_category && (
                        <span className="text-xs text-neutral-500 dark:text-neutral-400">· {p.phenotype_category}</span>
                      )}
                    </div>
                    {p.summary && (
                      <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 mt-1">{p.summary}</p>
                    )}
                    {(p.significance || p.phenotype) && (
                      <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-1">
                        {[p.significance, p.phenotype].filter(Boolean).join(' · ')}
                      </p>
                    )}
                  </div>
                  <div className="flex flex-col items-end gap-1 flex-shrink-0">
                    {p.evidence_level && (
                      <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400"
                        title="PharmGKB level of evidence">
                        Level {p.evidence_level}
                      </span>
                    )}
                    {p.rsid && (
                      <Link to={`/variant/${p.rsid}`} state={backHere} className={`text-xs tabular-nums ${LINK_CLS}`}>
                        {p.rsid}
                      </Link>
                    )}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </Section>
      )}

      {/* GWAS associations */}
      {data.gwas.length > 0 && (
        <Section title="GWAS associations" count={data.gwas.length}>
            <ul className="sm:hidden divide-y divide-neutral-100 dark:divide-neutral-800">
            {data.gwas.map((g, i) => (
              <li key={i} className="px-4 py-3 space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 min-w-0">
                  <span className="font-mono text-sm">
                    {g.rsid ? (
                      <Link to={`/variant/${g.rsid}`} state={backHere} className={LINK_CLS}>{g.rsid}</Link>
                    ) : (
                      <span className="text-neutral-400">—</span>
                    )}
                  </span>
                  <span className="font-mono text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                    p {fmtPValue(g.p_value)} · OR/β {g.or_beta != null ? g.or_beta.toFixed(2) : '—'}
                  </span>
                </div>
                <p className="text-sm text-neutral-700 dark:text-neutral-300">{g.mapped_trait || g.trait || '—'}</p>
                <p className="text-xs text-neutral-500 dark:text-neutral-400">
                  Risk allele {g.risk_allele || '—'}
                  {g.risk_allele_freq != null && ` (${(g.risk_allele_freq * 100).toFixed(0)}%)`}
                  {g.study && ` · ${g.study}`}
                </p>
              </li>
            ))}
          </ul>
          <table className="hidden sm:table w-full text-sm">
              <thead className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                <tr>
                  <th className="px-3 py-2 text-left">rsID</th>
                  <th className="px-3 py-2 text-left">Trait</th>
                  <th className="px-3 py-2 text-left">p-value</th>
                  <th className="px-3 py-2 text-left">OR/β</th>
                  <th className="px-3 py-2 text-left">Risk allele</th>
                  <th className="px-3 py-2 text-left">Study</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800">
                {data.gwas.map((g, i) => (
                  <tr key={i} className="hover:bg-neutral-50 dark:hover:bg-neutral-900/60">
                    <td className="px-3 py-2 font-mono">
                      {g.rsid ? (
                        <Link to={`/variant/${g.rsid}`} state={backHere} className={LINK_CLS}>
                          {g.rsid}
                        </Link>
                      ) : (
                        <span className="text-neutral-400">—</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-neutral-700 dark:text-neutral-300">
                      {g.mapped_trait || g.trait || '—'}
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">{fmtPValue(g.p_value)}</td>
                    <td className="px-3 py-2 font-mono text-xs">
                      {g.or_beta != null ? g.or_beta.toFixed(2) : '—'}
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">
                      {g.risk_allele || '—'}
                      {g.risk_allele_freq != null && (
                        <span className="ml-1 text-neutral-400">({(g.risk_allele_freq * 100).toFixed(0)}%)</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-xs text-neutral-500 dark:text-neutral-400 line-clamp-2">
                      {g.study || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
        </Section>
      )}

      {/* ClinGen gene-disease validity */}
      {data.clingen_gene_validity.length > 0 && (
        <Section title="ClinGen gene-disease validity" count={data.clingen_gene_validity.length} pad>
          <div className="contents">
            {data.clingen_gene_validity.map((cg, i) => (
              <div
                key={i}
                className="px-4 sm:px-5 py-3"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex-1 min-w-0">
                    <div className="font-medium text-neutral-900 dark:text-white">{cg.disease || '—'}</div>
                    <div className="text-xs text-neutral-500 dark:text-neutral-400 mt-1 flex flex-wrap gap-2">
                      {cg.moi && <span>MOI: {cg.moi}</span>}
                      {cg.gcep && <span>· {cg.gcep}</span>}
                      {cg.mondo_id && <span>· {cg.mondo_id}</span>}
                    </div>
                  </div>
                  <div className="flex flex-col items-end gap-1 flex-shrink-0">
                    <span className={`text-sm font-medium ${clinGenClassColor(cg.classification)}`}>
                      {cg.classification || '—'}
                    </span>
                    {cg.online_report && (
                      <a
                        href={cg.online_report}
                        target="_blank"
                        rel="noopener noreferrer"
                        className={`text-xs ${LINK_CLS}`}
                      >
                        Report ↗
                      </a>
                    )}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </Section>
      )}

      {/* ClinGen variant-level classifications */}
      {data.clingen_variants.length > 0 && (
        <Section title="ClinGen variant classifications" count={data.clingen_variants.length}>
            <ul className="sm:hidden divide-y divide-neutral-100 dark:divide-neutral-800">
            {data.clingen_variants.map((cv, i) => (
              <li key={i} className="px-4 py-3 space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 min-w-0">
                  <span className="font-mono text-sm">
                    {cv.rsid ? (
                      <Link to={`/variant/${cv.rsid}`} state={backHere} className={LINK_CLS}>{cv.rsid}</Link>
                    ) : (
                      <span className="text-neutral-400">—</span>
                    )}
                  </span>
                  <span className={`text-sm ${clinSigColor(cv.classification)}`}>{cv.classification || '—'}</span>
                </div>
                <p className="text-sm text-neutral-700 dark:text-neutral-300">{cv.disease || '—'}</p>
                {(cv.vcep || cv.report_link) && (
                  <p className="text-xs text-neutral-500 dark:text-neutral-400">
                    {cv.report_link ? (
                      <a href={cv.report_link} target="_blank" rel="noopener noreferrer" className={LINK_CLS}>{cv.vcep || 'Report'} ↗</a>
                    ) : (
                      cv.vcep
                    )}
                  </p>
                )}
              </li>
            ))}
          </ul>
          <table className="hidden sm:table w-full text-sm">
              <thead className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                <tr>
                  <th className="px-3 py-2 text-left">rsID</th>
                  <th className="px-3 py-2 text-left">Disease</th>
                  <th className="px-3 py-2 text-left">Classification</th>
                  <th className="px-3 py-2 text-left">VCEP</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800">
                {data.clingen_variants.map((cv, i) => (
                  <tr key={i} className="hover:bg-neutral-50 dark:hover:bg-neutral-900/60">
                    <td className="px-3 py-2 font-mono">
                      {cv.rsid ? (
                        <Link to={`/variant/${cv.rsid}`} state={backHere} className={LINK_CLS}>
                          {cv.rsid}
                        </Link>
                      ) : (
                        <span className="text-neutral-400">—</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-neutral-700 dark:text-neutral-300">{cv.disease || '—'}</td>
                    <td className={`px-3 py-2 ${clinSigColor(cv.classification)}`}>
                      {cv.classification || '—'}
                    </td>
                    <td className="px-3 py-2 text-xs text-neutral-500 dark:text-neutral-400">
                      {cv.report_link ? (
                        <a href={cv.report_link} target="_blank" rel="noopener noreferrer" className={LINK_CLS}>
                          {cv.vcep || 'Report'} ↗
                        </a>
                      ) : (
                        cv.vcep || '—'
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
        </Section>
      )}

      {/* Wiki backlinks */}
      {data.wiki_backlinks.length > 0 && (
        <Section title="From your wiki" count={data.wiki_backlinks.length} pad>
          <div className="contents">
            {data.wiki_backlinks.map((b, i) => (
              <Link
                key={i}
                to={`/wiki/${encodeURIComponent(b.page_title)}`}
                className="block px-4 sm:px-5 py-3 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
              >
                <div className="text-sm font-medium text-neutral-900 dark:text-white">{b.page_title}</div>
                <div className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 mt-1 line-clamp-2">
                  {b.content}
                </div>
              </Link>
            ))}
          </div>
        </Section>
      )}
    </div>
  )
}
