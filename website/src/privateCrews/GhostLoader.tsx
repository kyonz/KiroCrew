/**
 * The portal's "working on it" mark: the onboarding's filled looking ghost (or
 * the organization's logo), floating gently, with a line under it. A white
 * label with the mascot off gets the looking ghost's own plain disc with the
 * product's initial, so no ghost flashes for an organization that turned them
 * off. The float is a transform, which `AppMotionConfig` drops under reduced
 * motion.
 */
import { motion } from 'framer-motion'
import { LookingGhost } from '../assets/onboarding/LookingGhost'
import { useBranding } from '../hooks/useBranding'
import { STOCK_LOGO } from './branding'

const FLOAT = { y: [0, -6, 0] }
const FLOAT_TIMING = { duration: 2.6, repeat: Infinity, ease: 'easeInOut' } as const

/** The organization's logo when it set one, else the looking ghost (or its plain disc). */
export function OrgMark({ size = 64 }: { size?: number }) {
  const { avatar } = useBranding()
  if (avatar && avatar !== STOCK_LOGO) {
    return <img src={avatar} alt="" className="rounded-2xl object-contain" style={{ width: size, height: size }} data-testid="org-logo" />
  }
  return <LookingGhost size={size} />
}

export function GhostLoader({ label, detail }: { label: string; detail?: string }) {
  return (
    <div role="status" aria-live="polite" className="flex flex-col items-center gap-5 text-center" data-testid="ghost-loader">
      <motion.div aria-hidden="true" animate={FLOAT} transition={FLOAT_TIMING} className="flex items-center justify-center">
        <OrgMark size={72} />
      </motion.div>
      <div>
        <div className="text-base font-semibold text-text-strong">{label}</div>
        {detail && <div className="mt-1 text-[13px] text-muted">{detail}</div>}
      </div>
      <div aria-hidden="true" className="h-1 w-40 overflow-hidden rounded-full bg-bg-hover">
        <motion.div
          className="h-full w-1/3 rounded-full bg-accent"
          animate={{ x: ['-100%', '300%'] }}
          transition={{ duration: 1.4, repeat: Infinity, ease: 'easeInOut' }}
        />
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
