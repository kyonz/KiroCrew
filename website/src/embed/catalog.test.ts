import { describe, expect, it } from 'vitest'
import { EMBED_CATALOG, embedFrameKeepsDesktopForm } from './catalog'

describe('embedFrameKeepsDesktopForm', () => {
  it('holds the chat surfaces to the desktop form at any width', () => {
    for (const path of ['/embed/chat', '/embed/chat/abc', '/embed/sessions', '/embed/settings', '/embed/unknown']) {
      expect(embedFrameKeepsDesktopForm(path)).toBe(true)
    }
  })

  it('lets a list-and-detail page follow a narrow frame into the phone form', () => {
    // A 320px Projects frame kept its desktop rail beside the form and squeezed
    // the form's buttons to one letter a line; Channels kept a 50px empty pane.
    expect(embedFrameKeepsDesktopForm('/embed/projects')).toBe(false)
    expect(embedFrameKeepsDesktopForm('/embed/channels')).toBe(false)
    expect(EMBED_CATALOG.filter(e => e.phoneForm).map(e => e.id)).toEqual(['projects', 'channels'])
  })

  it('says nothing about a dashboard path', () => {
    expect(embedFrameKeepsDesktopForm('/projects')).toBe(false)
    expect(embedFrameKeepsDesktopForm('/')).toBe(false)
  })
})
