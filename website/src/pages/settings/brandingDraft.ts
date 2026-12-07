/**
 * Settings > Branding's text fields: the draft the person types, what it would
 * send, and which field the gateway's own rules would refuse. Pure, so the
 * rules are tested without rendering the panel.
 */
import { isHexColor, isSupportUrl } from '../../whiteLabel/whiteLabel'
import {
  ASSET_MAX_BYTES,
  ASSET_TYPES,
  PRODUCT_NAME_MAX,
  SHORT_NAME_MAX,
  type WhiteLabelConfig,
  type WhiteLabelPatch,
} from '../../whiteLabel/settingsTypes'

/** The fields one Save writes. Toggles and the checklist save on their own. */
export interface BrandingTextDraft {
  product_name: string
  short_name: string
  support_url: string
  theme_color: string
}

export type BrandingTextField = keyof BrandingTextDraft

/** Why a field cannot be saved, as a catalog key under `pages.settings.brandingPanel`. */
export type BrandingFieldProblem = 'too_long' | 'control_chars' | 'support_url_invalid' | 'theme_color_invalid'

/** The catalog key for each problem, as literals the key gates can see. */
export const FIELD_PROBLEM_KEYS = {
  too_long: 'pages.settings.brandingPanel.too_long',
  control_chars: 'pages.settings.brandingPanel.control_chars',
  support_url_invalid: 'pages.settings.brandingPanel.support_url_invalid',
  theme_color_invalid: 'pages.settings.brandingPanel.theme_color_invalid',
} as const satisfies Record<BrandingFieldProblem, string>

export const ASSET_PROBLEM_KEYS = {
  asset_too_large: 'pages.settings.brandingPanel.asset_too_large',
  asset_wrong_type: 'pages.settings.brandingPanel.asset_wrong_type',
} as const

export const TEXT_FIELDS: readonly BrandingTextField[] = ['product_name', 'short_name', 'support_url', 'theme_color']

export function draftFromConfig(config: WhiteLabelConfig): BrandingTextDraft {
  return {
    product_name: config.product_name,
    short_name: config.short_name,
    support_url: config.support_url,
    theme_color: config.theme_color,
  }
}

const CONTROL_CHARS = /[\u0000-\u001f\u007f]/

/** The first problem with each field, mirroring the gateway's validation. */
export function draftProblems(draft: BrandingTextDraft): Partial<Record<BrandingTextField, BrandingFieldProblem>> {
  const out: Partial<Record<BrandingTextField, BrandingFieldProblem>> = {}
  const name = draft.product_name.trim()
  if (CONTROL_CHARS.test(name)) out.product_name = 'control_chars'
  else if ([...name].length > PRODUCT_NAME_MAX) out.product_name = 'too_long'
  const short = draft.short_name.trim()
  if (CONTROL_CHARS.test(short)) out.short_name = 'control_chars'
  else if ([...short].length > SHORT_NAME_MAX) out.short_name = 'too_long'
  const url = draft.support_url.trim()
  if (url && !isSupportUrl(url)) out.support_url = 'support_url_invalid'
  const color = draft.theme_color.trim()
  if (color && !isHexColor(color)) out.theme_color = 'theme_color_invalid'
  return out
}

/** Only the fields that differ from what is saved, trimmed; `{}` when nothing changed. */
export function draftPatch(draft: BrandingTextDraft, saved: WhiteLabelConfig): WhiteLabelPatch {
  const patch: WhiteLabelPatch = {}
  for (const field of TEXT_FIELDS) {
    const value = draft[field].trim()
    if (value !== saved[field]) patch[field] = value
  }
  return patch
}

/** The gateway's `{"error", "field"}` refusal names the field it refused. */
export function refusedField(body: string): BrandingTextField | null {
  try {
    const field = (JSON.parse(body) as { field?: unknown }).field
    return typeof field === 'string' && (TEXT_FIELDS as readonly string[]).includes(field) ? field as BrandingTextField : null
  } catch {
    return null
  }
}

export type AssetProblem = keyof typeof ASSET_PROBLEM_KEYS

/**
 * A quick check before the upload, so an obvious mismatch is caught without a
 * round trip. The gateway still sniffs the bytes; a file this lets through can
 * be refused there and that refusal is shown too. A type the browser could not
 * name is left for the gateway to decide.
 */
export function assetProblem(file: { size: number; type: string }): AssetProblem | null {
  if (file.size > ASSET_MAX_BYTES) return 'asset_too_large'
  if (file.type && !ASSET_TYPES.includes(file.type)) return 'asset_wrong_type'
  return null
}
