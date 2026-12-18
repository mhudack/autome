/** How long a query's data counts as fresh (HUD-406).
 *
 *  The default is five minutes: on a phone, every return to the foreground
 *  refetches whatever is stale, and at 30 seconds that was nearly every
 *  query on the screen, every time.
 *
 *  FRESH_ON_RETURN_MS is for what people expect to be current when they come
 *  back to it: the day's food log and totals and the habits with their ticks
 *  and streaks, which can
 *  change from another device, from Claude over MCP or from an Apple Health
 *  import while the app sits in the background. */
export const STALE_DEFAULT_MS = 5 * 60_000
export const FRESH_ON_RETURN_MS = 30_000
