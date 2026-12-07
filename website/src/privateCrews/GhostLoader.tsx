/**
 * The portal's "working on it" mark: the chat footer's ghost carousel
 * (`SwapCarousel` over `GHOST_POSE_ICONS`), drawn large, with a line under it.
 * A white label with the mascot off gets a quiet pulse instead.
 */
import { Loader2 } from 'lucide-react'
import { GHOST_POSE_ICONS } from '../components/GhostPoses'
import { SwapCarousel } from '../pages/chat/ChatFooter'
import { useWhiteLabel } from '../whiteLabel/useWhiteLabel'

export function GhostLoader({ label, detail }: { label: string; detail?: string }) {
  const { mascot } = useWhiteLabel()
  return (
    <div role="status" aria-live="polite" className="flex flex-col items-center gap-5 text-center" data-testid="ghost-loader">
      {mascot ? (
        <div aria-hidden="true" className="flex h-12 items-center justify-center" style={{ transform: 'scale(2.6)' }}>
          <SwapCarousel icons={GHOST_POSE_ICONS} />
        </div>
      ) : (
        <Loader2 size={28} className="animate-spin text-accent" aria-hidden="true" />
      )}
      <div>
        <div className="text-base font-semibold text-text-strong">{label}</div>
        {detail && <div className="mt-1 text-[13px] text-muted">{detail}</div>}
      </div>
    </div>
  )
}

/** The whole page while the portal learns who is here. */
export function BootScreen({ label }: { label: string }) {
  return (
    <div className="flex h-dvh items-center justify-center bg-bg p-safe" data-testid="portal-boot">
      <GhostLoader label={label} />
    </div>
  )
}
