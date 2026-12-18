interface GenotypeDisplayProps {
  /**
   * The call in any of the notations the API uses: an index call (`0/1`,
   * `1|1`, `1`, or the legacy `1/False` the VCF loader wrote for chrY and
   * chrM), or one already in letters (`(C;T)` from the allele-binding
   * layer, `C/T`, or a single `T`).
   */
  genotype: string | null | undefined
  /** Needed to letter an index call. Optional so a row without them still renders. */
  refAllele?: string | null
  alt?: string | null
  /** The stored zygosity, used only for the title when the call itself is ambiguous. */
  zygosity?: string | null
  className?: string
}

/**
 * One genotype notation for every page: letters, ref/alt separated by `/`.
 *
 * Three notations were in use — `0/1` on the browsers, `A/G` here, `(C;T)`
 * wherever the allele-binding layer supplied the text — so the same call read
 * three ways depending on the tab. Everything now goes through this.
 *
 * Zygosity is weight and words, not hue. The reference allele is muted and
 * the alternate alleles carry the surrounding text color; a homozygous-alt
 * call is bold. The `title` and `aria-label` say the zygosity outright, so
 * nothing here depends on color — and nothing here is a verdict. Which allele
 * you carry is filing information; whether that is good or bad is what
 * repute and clinical significance say, and those are the fields that keep
 * their color in a row.
 *
 * A haploid call (chrY, chrM, X in a male) is one letter with a hemizygous
 * marker. It used to be doubled into a diploid pair and styled heterozygous,
 * which was both wrong at once.
 */
export function GenotypeDisplay({
  genotype,
  refAllele,
  alt,
  zygosity,
  className = '',
}: GenotypeDisplayProps) {
  const parsed = parseGenotype(genotype, refAllele, alt)

  if (!parsed) {
    return (
      <span className={`font-mono text-neutral-300 dark:text-neutral-700 ${className}`} title="No call">
        —
      </span>
    )
  }

  const { alleles, isRef, haploid, raw } = parsed
  const label = describe(parsed, zygosity)

  // An index call with no ref/alt to letter it: show what we have, and say so.
  if (raw) {
    return (
      <span className={`font-mono ${className}`} title={label} aria-label={label}>
        {raw}
      </span>
    )
  }

  const homAlt = !haploid && isRef.every((r) => !r)

  return (
    <span className={`font-mono ${className}`} title={label} aria-label={label}>
      {alleles.map((a, i) => (
        <span key={i}>
          {i > 0 && <span className="text-neutral-400 dark:text-neutral-500">/</span>}
          <span
            className={
              isRef[i]
                ? 'text-neutral-400 dark:text-neutral-500'
                : homAlt
                ? 'font-semibold'
                : 'font-medium'
            }
          >
            {a}
          </span>
        </span>
      ))}
      {haploid && (
        <span className="ml-1 text-[9px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
          hemi
        </span>
      )}
    </span>
  )
}

interface ParsedGenotype {
  alleles: string[]
  /** Per allele: is it the reference? Unknown (lettered call, no ref) reads as false. */
  isRef: boolean[]
  haploid: boolean
  /** Set when the call is an index call we could not letter: rendered verbatim. */
  raw?: string
}

/**
 * Accepts every notation the API produces and returns alleles in letters.
 * Exported for the pages that build a text string around a genotype (the
 * GWAS risk-copies label) rather than rendering it.
 */
export function parseGenotype(
  genotype: string | null | undefined,
  refAllele?: string | null,
  alt?: string | null
): ParsedGenotype | null {
  if (!genotype) return null
  let g = genotype.trim()
  if (!g) return null

  // Lettered, SNPedia-style: (C;T), (T), (-;T).
  const bracketed = g.match(/^\((.*)\)$/)
  if (bracketed) g = bracketed[1]

  // The VCF loader appends cyvcf2's phase flag on haploid calls: "1/False".
  let tokens = g
    .split(/[/|;]/)
    .map((t) => t.trim())
    .filter((t) => t !== '' && t !== 'False' && t !== 'True')
  if (tokens.length === 0) return null

  // PharmGKB writes a diploid SNP genotype as two bare letters: "CT".
  if (tokens.length === 1 && /^[ACGT]{2}$/i.test(tokens[0])) {
    tokens = tokens[0].split('')
  }

  const indexCall = tokens.every((t) => /^\d+$/.test(t) || t === '.')
  if (indexCall) {
    if (tokens.every((t) => t === '.')) return null
    if (!refAllele) {
      // Nothing to letter it with. Keep the call rather than inventing one.
      return { alleles: tokens, isRef: tokens.map((t) => t === '0'), haploid: tokens.length === 1, raw: tokens.join('/') }
    }
    const table = [refAllele, ...(alt || '').split(',').filter(Boolean)]
    const alleles = tokens.map((t) => (t === '.' ? '?' : table[parseInt(t, 10)] ?? '?'))
    return { alleles, isRef: tokens.map((t) => t === '0'), haploid: tokens.length === 1 }
  }

  // Already letters. Reference status only when we know the reference.
  const ref = refAllele ? refAllele.toUpperCase() : null
  const alleles = tokens.map((t) => t.toUpperCase())
  return {
    alleles,
    isRef: alleles.map((a) => ref !== null && a === ref),
    haploid: alleles.length === 1,
  }
}

function describe(p: ParsedGenotype, zygosity?: string | null): string {
  const call = p.alleles.join('/')
  if (p.haploid) return `Hemizygous ${call}: one copy, on a chromosome carried singly`
  const refKnown = p.isRef.some(Boolean) || (zygosity && zygosity !== 'heterozygous') || false
  if (p.isRef.every(Boolean)) return `Homozygous reference ${call}: two copies of the reference allele`
  if (p.alleles.length === 2 && p.alleles[0] !== p.alleles[1]) {
    return `Heterozygous ${call}: one copy of each allele`
  }
  if (p.isRef.every((r) => !r) && refKnown) {
    return `Homozygous ${call}: two copies of the alternate allele`
  }
  // Letters without a reference to compare against: say what we can.
  const word = zygosity ? zygosity.replace(/_/g, ' ') : 'homozygous'
  return `${word.charAt(0).toUpperCase()}${word.slice(1)} ${call}`
}
