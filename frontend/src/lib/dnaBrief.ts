/**
 * Barrel re-exporting focused DNA Clinical Brief modules so callers and
 * tests importing `lib/dnaBrief` keep working while UI code imports narrow
 * sub-modules (`dnaUi`, `dnaMedBrief`, `dnaPrsBrief`, `dnaGvrBrief`).
 */
export * from './dnaUi'
export * from './dnaMedBrief'
export * from './dnaPrsBrief'
export * from './dnaGvrBrief'
