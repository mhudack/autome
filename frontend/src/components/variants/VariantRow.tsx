import { Link } from 'react-router-dom'
import type { Variant } from '../../types'
import { MagnitudeBadge } from './MagnitudeBadge'
import { ReputeBadge } from './ReputeBadge'
import { GenotypeDisplay } from './GenotypeDisplay'

interface VariantRowProps {
  variant: Variant
  style?: React.CSSProperties
}

/**
 * One variant, in the order you actually read one: what it means, whether it's
 * good or bad for you, how noteworthy it is, and then — quietly, at the end —
 * the identifiers you'd use to look it up.
 *
 * The row used to be tinted and left-barred red/orange/yellow by magnitude,
 * which made a page of high-magnitude variants look like a page of alarms.
 * Magnitude is "how interesting", not "how dangerous"; that's what repute says.
 * So the tinting is gone and MagnitudeBadge carries it as weight instead.
 */
export function VariantRow({ variant, style }: VariantRowProps) {
  return (
    <div
      style={style}
      className="flex h-full items-center px-3 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
    >
      {/* Description */}
      <div className="flex-1 min-w-0 pr-3">
        <p
          className="text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate"
          title={variant.summary || ''}
        >
          {variant.summary || <span className="text-neutral-300 dark:text-neutral-700">—</span>}
        </p>
      </div>

      {/* Repute */}
      <div className="w-20 shrink-0">
        <ReputeBadge repute={variant.repute} size="sm" />
      </div>

      {/* Magnitude */}
      <div className="w-14 shrink-0 text-right">
        <MagnitudeBadge value={variant.magnitude} size="sm" source={variant.magnitude_source} />
      </div>

      {/* Filing information: what you'd use to look the variant up, not what it
          tells you. Quiet, tabular, one group. */}
      <div className="w-56 shrink-0 pl-4 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
        {variant.rsid ? (
          <Link
            to={`/variant/${variant.rsid}`}
            className="hover:text-neutral-900 dark:hover:text-white"
          >
            {variant.rsid}
          </Link>
        ) : (
          '—'
        )}
        <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
        {variant.chrom.replace('chr', '')}:{variant.pos.toLocaleString('en-US')}
        <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
        <GenotypeDisplay
          genotype={variant.genotype}
          refAllele={variant.ref}
          alt={variant.alt}
          zygosity={variant.zygosity}
          className="text-[10px]"
        />
      </div>
    </div>
  )
}
