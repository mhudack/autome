/**
 * The DNA page's database browsers: the Browse tab's source pills. Their
 * labels are also what a variant page's back link says when you arrive from
 * one ("‹ SNPedia"), so both read from here.
 */

export type SourceTab = 'browse' | 'important' | 'clinical' | 'traits' | 'drugs' | 'gwas' | 'clingen'

export const SOURCE_TABS: { id: SourceTab; label: string; description: string }[] = [
  { id: 'browse', label: 'SNPedia', description: 'Browse SNPedia variant annotations' },
  { id: 'important', label: 'Important', description: 'Significant SNPedia annotations' },
  { id: 'clinical', label: 'Clinical', description: 'ClinVar clinical annotations' },
  { id: 'traits', label: 'Traits', description: 'Physical characteristics' },
  { id: 'drugs', label: 'Drugs', description: 'Pharmacogenomics data' },
  { id: 'gwas', label: 'GWAS', description: 'Genome-wide associations' },
  { id: 'clingen', label: 'ClinGen', description: 'Expert-curated gene data' },
]

export const SOURCE_LABEL = Object.fromEntries(SOURCE_TABS.map((t) => [t.id, t.label])) as Record<SourceTab, string>
