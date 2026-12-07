import StatusNotice from '../components/StatusNotice'
import { useWhiteLabel } from './useWhiteLabel'
import { i18nT } from '../i18n/t'

/** Whether the white label locks the theme and mode (`white_label.lock_theme`). */
export function useThemeLocked(): boolean {
  return useWhiteLabel().lockTheme
}

/**
 * Drawn where a theme or mode picker would be while the white label locks
 * them: the gateway refuses the write (409 `theme_locked`), so the pickers are
 * hidden and this says why.
 */
export function ThemeLockedNotice() {
  return <StatusNotice tone="info" testId="theme-locked-notice" message={i18nT('whiteLabel.theme_locked')} />
}
