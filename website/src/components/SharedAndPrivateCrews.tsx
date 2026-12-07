/**
 * Settings → Remote Crew's Crews that other people run for you: the Kiro relay's
 * "Shared with me" card, then the Private Shared Crews servers this gateway
 * connected to. Each hides itself on its own rule, so either can show alone.
 */
import SharedCrewsCards from './SharedCrewsCards'
import PrivateServersSection from './PrivateServersSection'

export default function SharedAndPrivateCrews() {
  return (
    <>
      <SharedCrewsCards />
      <PrivateServersSection />
    </>
  )
}
