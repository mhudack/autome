/**
 * The landing page's demo-backed genome summary, read from the public demo's
 * fixtures at build time (HUD-123).
 *
 * frontend/demoStory.ts reads backend/data/demo/pgx.json during Vite build
 * and inlines the tiny result as `__DEMO_STORY__`. Change the demo genome and
 * the landing card follows; a fixture whose phenotype no longer fits the
 * card's advice fails the build rather than shipping mismatched guidance.
 */

/** What frontend/demoStory.ts `buildDemoStory` returns. Declared here, not
 *  imported from it: that file is in the node project, which this one can't
 *  import from without building it; frontend/test_demo_story.py checks the
 *  two agree. */
export interface DemoStory {
  /** From the demo's synthetic genome: how many PGx genes it reports, and
   *  the two the landing card shows. The build fails unless each phenotype
   *  is one the card's hand-written advice fits. */
  genome: {
    genes: number
    slco1b1: { diplotype: string; phenotype: string }
    cyp2c9: { diplotype: string; phenotype: string }
  }
}

declare const __DEMO_STORY__: DemoStory

export const DEMO_STORY: DemoStory = __DEMO_STORY__
