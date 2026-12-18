import { useLocation } from 'react-router-dom'
import { backState, pathHere, type BackLinkState } from '../lib/backLink'

/** Router state that brings the reader back to this exact view, labelled
 *  with where that is ("SNPedia", "Clinical", "Drugs"). `carry` is this
 *  view's own incoming state, kept so its back link survives the trip. */
export function useBackHere(label: string, carry?: unknown): BackLinkState {
  const { pathname, search } = useLocation()
  return backState(pathHere(pathname, search), label, carry)
}
