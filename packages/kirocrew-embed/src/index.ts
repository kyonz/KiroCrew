/**
 * @kirocrew/embed: bring Kiro Crew dashboard components into your own console.
 *
 * Importing this module defines `<kiro-crew-embed>` (where custom elements
 * exist); `mount()` is the imperative form, and `mountPrivateCrew()` frames a
 * Crew hosted by a Private Shared Crews server. Protocol and security model:
 * docs/system-specs/modules/embedding.md in the Kiro Crew repository.
 */
import { defineKiroCrewEmbedElement } from './element'

export { mount, EmbedRequestError, DEFAULT_REQUEST_TIMEOUT_MS } from './mount'
export type { EmbedEvent, EmbedHandle, EmbedListener, FrameOptions, MountOptions, ReadyInfo, ThemeInput, ThemeMode, TokenSource } from './mount'
export { brandTokens } from './brand'
export type { BrandAccentFamily } from './brand'
export { mountPrivateCrew, privateCrewSource } from './privateCrew'
export type { MountPrivateCrewOptions, OpenResult, OpenSource } from './privateCrew'
export { defineKiroCrewEmbedElement, fetchToken, ELEMENT_NAME } from './element'
export { EMBED_PROTOCOL, EMBED_COMPONENT_IDS } from './protocol'
export type { EmbedComponent } from './protocol'

defineKiroCrewEmbedElement()
