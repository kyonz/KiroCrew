import { useLocation } from 'react-router-dom'
import { getBuiltinSurfaces } from '../surfaces/registry'
import { hiddenSurfaceForPath } from './whiteLabel'
import { useWhiteLabel } from './useWhiteLabel'

/**
 * The nav id of the white-label-hidden surface the current route belongs to,
 * or null. The shell's routes redirect home on a non-null answer, so a bookmark
 * or a typed address cannot open a page the operator took out of the rail.
 *
 * Cosmetic, like the rail filter: the gateway still serves the surface's API to
 * anyone the governance profile allows. Hiding is not access control.
 */
export function useHiddenSurfaceRoute(): string | null {
  const { pathname } = useLocation()
  const { hiddenSurfaces } = useWhiteLabel()
  return hiddenSurfaceForPath(pathname, hiddenSurfaces, getBuiltinSurfaces())
}
