import { createContext, useContext } from 'react'
import type { MemberRosterRow } from '../api/client'
import { crewDisplayName } from '../components/AgentSelector'
import { getProductName } from '../i18n'

/**
 * Who proposed the card, as the person reads them: the crewmate's display name
 * inside its chat, the product name everywhere else. The card copy says this
 * name ("Pebble's reason"), never "the agent".
 */
export function cardAuthorDefault(): string {
  return getProductName()
}

/** Empty means "no named author": `useCardAuthor` reads it as the product
 *  name, resolved per render so a white label's runtime name applies. */
export const CardAuthorContext = createContext<string>('')

export function useCardAuthor(): string {
  return useContext(CardAuthorContext) || cardAuthorDefault()
}

/**
 * The crewmate that proposed a card, read from the card itself rather than the
 * page showing it: a card proposed in a crewmate's own chat carries that chat's
 * slot key, which the roster binds to the crewmate. It is named as the roster
 * names it (`crewDisplayName`), so the first Bot reads "Bot", not its key.
 * `null` when no crewmate owns the slot (the main assistant proposed it) or the
 * roster is not loaded yet; the caller then keeps the current author.
 */
export function cardProposer(slotKey: string | undefined, rows: readonly MemberRosterRow[] | undefined): string | null {
  if (!slotKey || !rows) return null
  const row = rows.find(r => r.slot_key && r.slot_key === slotKey)
  if (!row) return null
  return crewDisplayName(row).trim() || null
}
