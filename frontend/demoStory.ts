/**
 * Build-time half of src/pages/landing/demoStory.ts: read the demo PGx
 * fixture and reduce it to the genome summary the landing card draws. Runs
 * inside vite.config.ts, under node, so it may read files; the browser never
 * sees the raw fixture itself.
 */
import { readFileSync } from 'node:fs'

function load(dir: URL, name: string): any {
  return JSON.parse(readFileSync(new URL(name, dir), 'utf8'))
}

export function buildDemoStory(dir: URL) {
  // The genome card's rows. Visuals.tsx writes advice for each phenotype
  // below by hand, so a fixture whose phenotype changes fails the build
  // here rather than shipping that advice under a result it doesn't fit.
  const pgx = load(dir, 'pgx.json')
  const gene = (name: string, phenotypes: string[]) => {
    const g = pgx.genes.find((x: any) => x.gene === name)
    if (!g) throw new Error(`demo story: pgx.json has no ${name}`)
    if (!phenotypes.includes(g.phenotype))
      throw new Error(`demo story: ${name} is "${g.phenotype}", but the landing copy is written for ${phenotypes.join(' or ')}`)
    return { diplotype: g.diplotype as string, phenotype: g.phenotype as string }
  }

  return {
    genome: {
      genes: pgx.genes.length as number,
      slco1b1: gene('SLCO1B1', ['Decreased function', 'Poor function']),
      cyp2c9: gene('CYP2C9', ['Intermediate metabolizer']),
    },
  }
}
