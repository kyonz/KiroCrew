/**
 * Wires the `kirocrew-embed/1` host channel to this frame: answers the host's
 * requests through the router, the store and the theme, and reports what the
 * person does here (navigation, the session on screen, a running turn, the
 * frame's height, a token about to expire).
 *
 * Mounted by `EmbedShell` only while the embed context is active, so the
 * IntelliJ and desktop embeddings, which carry no embed token, never open it.
 */
import { useEffect, useRef, type RefObject } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useAppDispatch, useAppSelector } from '../store'
import { setPendingInput } from '../store/chatSlice'
import { changeLanguage } from '../i18n'
import { isRestorableLanguage } from '../i18n/languages'
import type { EmbedContext } from '../api/client/embedding'
import { embedComponentForPath } from './catalog'
import { HostChannel } from './hostChannel'
import { handleHostRequest } from './hostRequests'
import { EmbedThemeOverrides, type EmbedThemeMode } from './themeOverrides'

/** Re-announce `ready` on this backoff until the host's `init` arrives. Bounded. */
export const READY_RETRY_DELAYS_MS = [250, 500, 1000, 2000, 4000]
/** Warn the host this long before the token expires. */
export const TOKEN_EXPIRY_WARNING_MS = 60_000
/** The capabilities `ready` advertises; theme tokens only where the operator allows them. */
export function embedCapabilities(allowThemeOverrides: boolean): string[] {
  return ['navigate', 'theme.mode', ...(allowThemeOverrides ? ['theme.tokens'] : []), 'composer.prefill', 'resize']
}

interface Props {
  context: EmbedContext & { origin: string }
  /** The element whose height the host is told. */
  rootRef: RefObject<HTMLElement | null>
  /** A mode the frame's URL asked for (`?theme=`), applied before the host speaks. */
  initialMode: EmbedThemeMode | null
  /** The component the URL named but the token does not allow, reported once. */
  refusedComponent: string | null
}

export default function EmbedHostBridge({ context, rootRef, initialMode, refusedComponent }: Props) {
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  const { pathname } = useLocation()
  const channelRef = useRef<HostChannel | null>(null)
  const pathnameRef = useRef(pathname)
  pathnameRef.current = pathname

  // The channel, its request handler, the theme it paints and the ready handshake.
  useEffect(() => {
    const channel = new HostChannel(context.origin)
    channelRef.current = channel
    const theme = new EmbedThemeOverrides()
    if (initialMode) theme.setMode(initialMode)
    let initialized = false
    const timers: number[] = []
    channel.setHandler((type, payload) => handleHostRequest(type, payload, {
      allowedComponents: context.components,
      allowThemeOverrides: context.allow_theme_overrides,
      currentComponent: () => embedComponentForPath(pathnameRef.current)?.id ?? null,
      navigate: path => navigate(path),
      setMode: mode => theme.setMode(mode),
      setTokens: tokens => theme.setTokens(tokens),
      prefill: text => dispatch(setPendingInput(text)),
      setLocale: tag => {
        const code = [tag, tag.split('-')[0]].find(isRestorableLanguage)
        if (!code) return false
        void changeLanguage(code)
        return true
      },
      onInit: () => {
        initialized = true
        for (const t of timers) window.clearTimeout(t)
        timers.length = 0
      },
    }))

    const announce = () => {
      if (initialized) return
      const here = embedComponentForPath(pathnameRef.current)
      channel.post('ready', {
        component: here?.id ?? null,
        version: __APP_VERSION__,
        capabilities: embedCapabilities(context.allow_theme_overrides),
      })
    }
    announce()
    let elapsed = 0
    for (const delay of READY_RETRY_DELAYS_MS) {
      elapsed += delay
      timers.push(window.setTimeout(announce, elapsed))
    }
    if (refusedComponent) channel.post('error', { code: 'component_not_allowed', message: refusedComponent })

    if (context.expires_at) {
      const warnAt = context.expires_at * 1000 - TOKEN_EXPIRY_WARNING_MS
      timers.push(window.setTimeout(
        () => channel.post('token.expiring', { expires_at: context.expires_at }),
        Math.max(0, warnAt - Date.now()),
      ))
    }

    return () => {
      for (const t of timers) window.clearTimeout(t)
      channel.dispose()
      theme.clear()
      channelRef.current = null
    }
  }, [context, initialMode, refusedComponent, navigate, dispatch])

  // Navigation.
  useEffect(() => {
    const here = embedComponentForPath(pathname)
    if (!here) return
    channelRef.current?.post('navigated', { component: here.id, path: pathname, ...(here.slug ? { slug: here.slug } : {}) })
  }, [pathname])

  // The session on screen and its turn state.
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const slot = useAppSelector(s => (activeSlot ? s.dashboard.slots.find(x => x.key === activeSlot) : undefined))
  const title = slot?.title ?? ''
  const running = slot?.running === true
  useEffect(() => {
    if (!activeSlot) return
    channelRef.current?.post('session.changed', { slug: activeSlot, title })
  }, [activeSlot, title])
  useEffect(() => {
    if (!activeSlot) return
    channelRef.current?.post('turn.state', { slug: activeSlot, running })
  }, [activeSlot, running])

  // The frame's height, on every change of the root's size.
  useEffect(() => {
    const root = rootRef.current
    if (!root || typeof ResizeObserver === 'undefined') return
    let last = -1
    let frame = 0
    const report = () => {
      frame = 0
      const height = Math.ceil(root.scrollHeight)
      if (height === last) return
      last = height
      channelRef.current?.post('resize', { height })
    }
    const observer = new ResizeObserver(() => {
      if (!frame) frame = requestAnimationFrame(report)
    })
    observer.observe(root)
    report()
    return () => {
      observer.disconnect()
      if (frame) cancelAnimationFrame(frame)
    }
  }, [rootRef])

  return null
}
