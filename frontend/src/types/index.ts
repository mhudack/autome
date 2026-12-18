export type MagnitudeSource = 'genotype' | 'unresolved'

export interface Variant {
  id: number
  evidence_tier?: string | null
  tier_rule?: string | null
  chrom: string
  pos: number
  rsid: string | null
  ref: string
  alt: string
  genotype: string
  zygosity: string | null
  depth: number | null
  quality: number | null
  magnitude: number | null
  /** `genotype` when SNPedia's page for the carried genotype supplied the
   *  magnitude; `unresolved` when it is the rsID-level fallback. */
  magnitude_source?: MagnitudeSource | null
  repute: string | null
  summary: string | null
  clinical_significance: string | null
  review_status?: string | null
  review_stars?: number | null
  last_evaluated?: string | null
  clinvar_phenotype: string | null
  /** ClinVar's gene symbol, on /clinical rows. */
  gene_symbol?: string | null
  /** HUD-29: 'wgs' or 'array' (a genotyping chip). */
  assay?: 'wgs' | 'array' | null
  strand_ambiguous?: boolean | null
  /** On a ClinVar-joined row: 'sequenced', 'array', or 'array_unconfirmed'. */
  confirmation?: 'sequenced' | 'array' | 'array_unconfirmed' | null
  confirmation_label?: string | null
  max_af?: number | null
  /** HUD-322: a sequenced call's quality grade, and why when it isn't 'ok'. */
  call_quality?: 'ok' | 'capped' | 'demoted' | 'excluded' | null
  call_quality_label?: string | null
  /** HUD-66: an APOE site while the person has not chosen to see APOE.
   *  Every result field is empty; render the hidden state, nothing else. */
  hidden_by_preference?: boolean | null
  note?: string | null
}

export interface PharmGKBAnnotation {
  evidence_tier?: string | null
  tier_rule?: string | null
  gene: string | null
  drug: string | null
  phenotype_category: string | null
  significance: string | null
  phenotype: string | null
  evidence_level: string | null
  clinical_annotation_id: string | null
  pmid: string | null
  user_genotype?: string | null
  pharmgkb_genotype?: string | null
  genotype_text?: string | null
  strand?: string | null
  summary: string | null
}

export type EffectType = 'or' | 'beta'
export type EffectDirection = 'increase' | 'decrease'

export interface GWASAnnotation {
  trait: string | null
  mapped_trait: string | null
  p_value: number | null
  or_beta: number | null
  /** Whether `or_beta` is an odds ratio or a beta, parsed from the catalog's CI text. */
  effect_type?: EffectType | null
  effect_direction?: EffectDirection | null
  /** or_beta split by type: an odds ratio, or a beta signed by its direction in beta_unit. */
  odds_ratio?: number | null
  beta?: number | null
  beta_unit?: string | null
  first_author?: string | null
  date?: string | null
  /** The effect rendered with its citation: "β=+0.038 unit (Savage 2018)". */
  effect?: string | null
  evidence_tier?: string | null
  tier_rule?: string | null
  ci_95: string | null
  risk_allele: string | null
  risk_allele_freq: number | null
  gene: string | null
  mapped_gene: string | null
  study: string | null
  pubmed_id: string | null
  sample_size: string | null
  risk_base?: string | null
  risk_copies?: number | null
  strand?: string | null
}

export interface VariantDetail extends Variant {
  evidence_tier?: string | null
  tier_rule?: string | null
  allele_freq: number | null
  genotype_quality: number | null
  filter: string | null
  gene: string | null
  categories: string[] | null
  clinvar_gene: string | null
  clinvar_origin: string | null
  clinvar_id: number | null
  pharmgkb_annotations: PharmGKBAnnotation[] | null
  /** PharmGKB rows at this site whose genotype is not the one carried. */
  other_genotypes?: PharmGKBAnnotation[] | null
  gwas_annotations: GWASAnnotation[] | null
  /** HUD-367: the person's insights that cite this rsID (title and tier
   *  only, never the verdict), under the APOE disclosure. Null when there
   *  is no rsID, the site is hidden, or the lookup failed. */
  cited_in?: CitedInsight[] | null
}

export interface CitedInsight {
  id: number
  title: string
  domain: string
  evidence_tier: string | null
}

export interface VariantListResponse {
  data: Variant[]
  total: number
  page: number
  page_size: number
  has_more: boolean
}

export interface StatsOverview {
  total_variants: number
  variants_with_rsid: number
  annotated_variants: number
  high_importance_count: number
  bad_repute_count: number
  good_repute_count: number
  clinvar_variants: number
  pathogenic_count: number
  likely_pathogenic_count: number
  trait_variants: number
  pharmgkb_variants: number
  unique_drugs: number
  gwas_variants: number
  unique_traits: number
}

// Lightweight stats for dashboard
export interface DashboardStats {
  total_variants: number
  annotated_variants: number
  good_repute_count: number
  bad_repute_count: number
  clinvar_variants: number
  pathogenic_count: number
  likely_pathogenic_count: number
  pharmgkb_variants: number
}

export interface PharmGKBVariant {
  id: number
  chrom: string
  pos: number
  rsid: string | null
  ref: string
  alt: string
  genotype: string
  zygosity: string | null
  gene: string | null
  drug: string | null
  phenotype_category: string | null
  significance: string | null
  phenotype: string | null
  evidence_level: string | null
  summary: string | null
  // The person's genotype in letters, PharmGKB's spelling of it, and the
  // per-genotype text that applies to it. strand: forward | complement | ambiguous.
  user_genotype?: string | null
  pharmgkb_genotype?: string | null
  genotype_text?: string | null
  strand?: string | null
}

export interface PharmGKBListResponse {
  data: PharmGKBVariant[]
  total: number
  page: number
  page_size: number
  has_more: boolean
}

export interface GWASVariant {
  id: number
  chrom: string
  pos: number
  rsid: string | null
  ref: string
  alt: string
  genotype: string
  zygosity: string | null
  trait: string | null
  mapped_trait: string | null
  p_value: number | null
  or_beta: number | null
  effect_type?: EffectType | null
  effect_direction?: EffectDirection | null
  odds_ratio?: number | null
  beta?: number | null
  beta_unit?: string | null
  first_author?: string | null
  date?: string | null
  risk_allele: string | null
  // The risk allele on the forward strand and how many copies are carried;
  // null when the catalog reported no allele or the site is strand-ambiguous.
  user_genotype?: string | null
  risk_base?: string | null
  risk_copies?: number | null
  strand?: string | null
  gene: string | null
  mapped_gene: string | null
  study: string | null
  pubmed_id: string | null
}

export interface GWASListResponse {
  data: GWASVariant[]
  total: number
  page: number
  page_size: number
  has_more: boolean
}

export interface ChromosomeCount {
  chromosome: string
  count: number
  annotated: number
}

export interface ChromosomeDistribution {
  chromosomes: ChromosomeCount[]
}

export interface ProcessingTask {
  task: string
  status: string
  current: number
  total: number
  percent: number
  started_at: string | null
  completed_at: string | null
}

export interface NotableFinding {
  id: number
  evidence_tier?: string | null
  tier_rule?: string | null
  rsid: string | null
  chrom: string
  pos: number
  /** Letters where the allele-binding layer supplied them, else the index call. */
  genotype: string
  zygosity: string | null
  ref?: string | null
  alt?: string | null
  source: 'ClinVar' | 'SNPedia' | 'PharmGKB' | 'GWAS'
  /** ClinVar: pathogenic | likely_pathogenic | pathogenic_unreviewed (no
   *  assertion criteria). SNPedia: the repute. PharmGKB: the category.
   *  GWAS: trait_association. */
  category: string
  significance: string | null
  description: string | null
  gene: string | null
  score: number
  review_status?: string | null
  review_stars?: number | null
  last_evaluated?: string | null
  risk_allele?: string | null
  risk_copies?: number | null
}

export interface PriorPhenotypeEntry {
  entry_key: string
  prior_label: string | null
  prior_type: string | null
  prior_value: {
    prs?: { pgs_id: string; percentile: number; ancestry_method?: string | null; coverage?: number | null }
    pgx?: { gene: string; diplotype: string; phenotype?: string | null }
    sites?: { rsid: string; name?: string | null; status: string; genotype: string | null; alleles?: string | null; depth: number | null; copies: number | null; strand_ambiguous?: boolean; basis: string }[]
    level?: 'high' | 'low' | 'mid' | null
    direction?: 'higher' | 'lower' | string
    kind?: 'explains' | 'medication' | string
    recommended_test?: string
    observation_count?: number
    note?: string
  } | null
  prior_percentile: number | null
  prior_tier: string | null
  prior_available: boolean
  observed: Record<string, { date: string; value: number; unit: string | null; low: number | null; high: number | null }[]> | null
  latest_observed: Record<string, { date: string; value: number; unit: string | null; low: number | null; high: number | null; context_only?: boolean }> | null
  trend: string | null
  status: 'concordant' | 'discordant-high' | 'discordant-low' | 'insufficient-data'
  rule: string | null
  framing: string | null
  evaluated_at: string | null
}

export interface PriorPhenotypeResponse {
  entries: PriorPhenotypeEntry[]
  count: number
}

export interface NotableFindingsResponse {
  data: NotableFinding[]
  total: number
}

// ── Genome-level endpoints ───────────────────────────────────────────────────

export type PharmCatStatus = 'called' | 'ambiguous' | 'unknown' | 'not_callable' | 'not_determined'

export interface PharmCatGene {
  /** pharmcat_diplotypes.id, for "Report a problem with this" (HUD-68).
   *  /api/genome/pharmcat drops it today; the link appears once it's sent. */
  id?: number | null
  gene: string
  diplotype: string | null
  phenotype: string | null
  activity_score?: string | number | null
  tool_version?: string | null
  status?: PharmCatStatus | null
  /** The diplotype the imported .genome bundle called for the same gene. */
  bundle_diplotype?: string | null
  /** PGx positions the preprocessor filled as reference, and whether read depth confirms them. */
  n_positions_missing?: number | null
  missing_depth_ok?: boolean | null
  missing_min_depth?: number | null
  /** HUD-71: "Rare variants not tested on this chip" on a chip phenotype resting on the common alleles. */
  coverage_note?: string | null
  /** HUD-71: the chip's called non-reference positions identifying a non-normal allele. */
  variants_detected?: { rsid: string | null; chrom: string; pos: number; genotype: string }[] | null
  /** HUD-112: a called single-variant gene's genotype ("−1639 G/A" for
   *  VKORC1, which PharmCAT gives no phenotype); null otherwise. */
  genotype_label?: string | null
  /** HUD-112: 'array_unconfirmed' on a positive RYR1/CACNA1S chip call. */
  confirmation?: 'array_unconfirmed' | null
  confirmation_label?: string | null
}

export interface ApoeSite {
  chrom: string
  pos: number
  genotype: string | null
  depth: number | null
  basis: string
  /** HUD-29: variant | hom_ref | no_call | not_determined | not_assayed. */
  status?: string | null
}

export interface ApoeResponse {
  /** HUD-66: `hidden_by_preference` until the person chooses to see it. */
  status: 'called' | 'not_determined' | 'no_genome' | 'hidden_by_preference'
  diplotype: string | null
  note: string | null
  summary: string | null
  called_at?: string | null
  sites: Record<string, ApoeSite>
  genome?: { source: string | null; label?: string | null } | null
  /** HUD-29: called | not_assayed | no_call | not_determined. */
  state?: 'called' | 'not_assayed' | 'no_call' | 'not_determined' | 'hidden_by_preference' | null
  hidden_by_preference?: boolean | null
  disclosure?: 'ask' | 'show' | 'hide' | null
}

export interface PharmCatRecommendation {
  drug: string | null
  source: string | null
  classification: string | null
  recommendation: string | null
  implications: string | null
  /** HUD-71: the note of a chip gene the recommendation rests on. */
  coverage_note?: string | null
  /** HUD-112: the comma-separated genes it rests on. */
  genes?: string | null
  /** HUD-112: 'array_unconfirmed' when it rests on a positive RYR1/CACNA1S chip call. */
  confirmation?: 'array_unconfirmed' | null
  confirmation_label?: string | null
}

export interface PharmCatResponse {
  genes: PharmCatGene[]
  recommendations: PharmCatRecommendation[]
  counts: { genes: number; recommendations: number }
  generated_at?: string | null
  input_source?: string | null
  /** Genes PharmCAT could not call from this input, by name. */
  not_callable?: string[] | null
  /** HUD-29: chip coverage; null for whole-genome data. */
  coverage?: {
    positions_total: number
    positions_assayed: number
    label: string
    per_gene: Record<string, { defining: number | null; assayed: number | null; label: string | null }>
  } | null
}

export interface Haplogroup {
  haplogroup: string
  quality?: string | number | null
  /** YCC longhand for the paternal line (e.g. R1a1a1b1a1a1a1). */
  long_form?: string | null
  method?: string | null
  generated_at?: string | null
  n_informative?: number | null
  n_sites_lifted?: number | null
}

export interface HaplogroupsResponse {
  maternal?: Haplogroup | null
  paternal?: Haplogroup | null
}

export interface PrsScore {
  /** HUD-29 coverage (absent_as_homref, below, is false on a chip genome). */
  n_called?: number | null
  n_not_assayed?: number | null
  site_coverage?: number | null
  weight_coverage?: number | null
  /** Array only: both coverages >= 80%. Null for whole-genome data. */
  coverage_gate_passed?: boolean | null
  /** Rendered as-is: "Array · 41% of score sites, 63% of score weight assayed · not computed below 80%". */
  coverage_label?: string | null
  /** HUD-109: the score's APOE-excluded version (served while APOE is hidden). */
  apoe_excluded?: boolean
  /** "PGS000019_xAPOE" for an excluded version, else the PGS id. */
  score_id?: string | null
  /** Constant per score: "Calculated without the APOE region", where it applies. Rendered as-is. */
  label?: string | null
  /** HUD-519: true when published PGS Catalog weights were sign-inverted and normalized on ingest. */
  polarity_flipped?: boolean
  polarity_note?: string | null
  pgs_id: string
  trait: string
  /** The ontology's definition of the trait, from the PGS Catalog. */
  trait_description?: string | null
  category?: 'clinical' | 'fun' | string | null
  n_score_variants: number
  n_used: number
  /** Score variants resolved in this genome (the person's own coverage). */
  n_resolved?: number | null
  n_skipped_unalignable?: number | null
  /** Fraction of score variants the reference panel itself covered. */
  reference_coverage?: number | null
  coverage: number
  ancestry_used: string | null
  calibrated: boolean
  percentile?: number | null
  /** Per-superpopulation percentiles, sent when the headline is withheld. */
  percentiles_by_population?: Record<string, number> | null
  /** Why no headline percentile was given. */
  reason?: string | null
  skipped_chromosomes?: string[] | null
  z?: number | null
  reference_n?: number | null
  /** From the prs stage: how the percentile was calibrated and against what. */
  ancestry_method?: 'pc-regression' | 'population-matched' | string | null
  reference_population?: string | null
  reference_version?: string | null
  score_version?: string | null
  raw?: number | null
  coverage_flag?: boolean | null
  coverage_depth_backed?: number | null
  training_ancestry?: string | null
  portability_flag?: boolean | null
  portability_note?: string | null
  evidence_tier?: string | null
  tier_rule?: string | null
  n_gwas?: number | null
  external_validation?: boolean | null
  publication?: { first_author?: string; year?: number; pmid?: number; doi?: string; title?: string; journal?: string } | null
  histogram?: { edges: number[]; counts: number[]; user_bin: number | null } | null
  previous_percentile?: number | null
  previous_method?: string | null
  run_id?: string | null
  scored_at?: string | null
  /** Rule-selected catalog panel (pgsc_calc rows): screening / clinical / biomarker / fun. */
  panel?: 'screening' | 'clinical' | 'biomarker' | 'fun' | string | null
  source?: 'in_app' | 'pgsc_calc' | string | null
  /** Set when the percentile sits above 99 or below 1, where the reference is a handful of people. */
  tail_flag?: string | null
  /** A retired score: the genome-wide score that replaced it. */
  superseded_by?: string | null
  method_name?: string | null
  catalog_eval_count?: number | null
  /** The scorer took sites absent from the hard-filtered VCF as homozygous reference. */
  absent_as_homref?: boolean | null
  trait_efo?: string | null
}

/** HUD-330: what a high (>= 90th) percentile means, from /api/genome/prs/context. */
export interface PrsContextItem {
  condition: string
  percentile: number
  absolute:
    | { available: true; model?: string | null; horizon_years: number | null; by_age?: number; with_score_per_100: number; average_per_100: number; note?: string }
    | { available: false; reason: string }
  doesnt_mean: string
  factors: { key: string; label: string; value: string | null; date: string | null; status: 'known' | 'out_of_date' | 'unknown' }[]
  action: string
}

export interface PrsContextResponse {
  threshold: number
  items: Record<string, PrsContextItem>
}

export interface PrsResponse {
  error?: string | null
  reference_version?: string | null
  run_id?: string | null
  scored_at?: string | null
  /** Scores per panel tag, retired rows excluded. */
  panels?: Record<string, number> | null
  n_retired?: number | null
  sources?: string[] | null
  ancestry: {
    superpopulation: string
    confidence: number
    confident: boolean
    pcs: number[]
    margin?: number | null
  } | null
  portability_caveat: string | null
  scores: PrsScore[]
  disclaimer: string
}

export interface RegionalPopulationMatch {
  code: string
  name: string
  official_name?: string
  region: string
  superpopulation: string
  n: number
  distance: number
  spread?: number | null
  is_matched_superpop?: boolean
}

export interface RegionalZoomPopulation {
  code: string
  name: string
  region: string
  n: number
  distance: number
  coords: [number, number]
}

export interface RegionalZoom {
  superpopulation: string
  axes: [number, number]
  axis_labels: [string, string]
  you: [number, number]
  populations: RegionalZoomPopulation[]
}

export interface RegionalAffinity {
  available: boolean
  reference: string
  pcs_used: number
  n_populations: number
  matched_superpopulation?: string | null
  nearest_populations: RegionalPopulationMatch[]
  regional_zoom?: RegionalZoom | null
  framing_note?: string | null
}

export interface ArchaicMarkerResult {
  rsid: string
  chrom: string
  pos: number
  gene: string
  lineage: 'Neanderthal' | 'Denisovan' | string
  category: string
  title: string
  trait_story: string
  archaic_allele: string
  copies: number | null
  carried: boolean
  status: 'carried' | 'not_carried' | 'not_determined' | 'not_assayed' | 'no_call'
  copy_label: string
  reference_freq?: Record<string, number>
  citation?: string | null
  pmid?: string | null
}

export interface ArchaicMarkersSection {
  available: boolean
  total_panel_loci: number
  total_tested_loci: number
  carried_loci: number
  archaic_allele_copies: number
  max_possible_copies?: number
  by_lineage?: Record<string, {
    carried_loci: number
    tested_loci: number
    total_loci: number
    allele_copies: number
  }>
  absent_as_homref?: boolean
  framing_note?: string | null
  markers: ArchaicMarkerResult[]
}

export interface EvolutionaryAdaptationResult {
  rsid: string
  chrom: string
  pos: number
  gene: string
  title: string
  era: string
  era_kya?: number | null
  region?: string | null
  story: string
  derived_allele: string
  copies: number | null
  status: 'derived' | 'ancestral' | 'not_determined' | 'not_assayed' | 'no_call'
  copy_label: string
  interpretation?: string | null
  reference_freq?: Record<string, number>
  citation?: string | null
  pmid?: string | null
}

export interface EvolutionaryAdaptationsSection {
  available: boolean
  total_panel_loci: number
  total_tested_loci: number
  derived_loci_carried: number
  absent_as_homref?: boolean
  framing_note?: string | null
  markers: EvolutionaryAdaptationResult[]
}

export interface AncestryResponse {
  available: boolean
  pcs?: number[]
  pcs_full?: number[]
  pcs_used?: number
  superpopulation?: string
  confidence?: number
  confident?: boolean
  margin?: number | null
  markers_resolved?: number | null
  centroids?: Record<string, number[]>
  distances?: Record<string, number>
  n_markers?: number
  reference?: string
  regional_affinity?: RegionalAffinity | null
  archaic_markers?: ArchaicMarkersSection | null
  evolutionary_adaptations?: EvolutionaryAdaptationsSection | null
}

export interface BundlePgxCall {
  gene_symbol?: string | null
  gene?: string | null
  diplotype?: string | null
  phenotype?: string | null
  cpic_level?: string | null
  affected_drugs?: string[] | null
  caller?: string | null
  caller_version?: string | null
}

export interface BundlePrsScore {
  trait?: string | null
  score_value?: number | null
  percentile?: number | null
  reference_population?: string | null
  training_source?: string | null
  training_date?: string | null
  model_type?: string | null
}

export interface GenomeBundle {
  id: number
  filename: string | null
  sha256?: string | null
  schema_version?: string | null
  pipeline_version?: string | null
  genome_build?: string | null
  generated_at?: string | null
  imported_at?: string | null
  normalization?: string | null
  variant_count?: number | null
  pgx_calls?: BundlePgxCall[] | null
  prs_scores?: BundlePrsScore[] | null
  findings?: unknown
}

export interface BundleResponse {
  bundle: GenomeBundle | null
}
