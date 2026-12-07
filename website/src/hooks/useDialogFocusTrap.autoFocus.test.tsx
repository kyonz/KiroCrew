/**
 * A dialog whose field is marked `autoFocus` opens with the caret in that
 * field: the trap's own initial focus leaves a focus already inside the dialog
 * alone instead of moving it to the first control (usually the header's Close).
 */
import { describe, expect, it } from 'vitest'
import { useRef } from 'react'
import { render, screen } from '@testing-library/react'
import { useDialogFocusTrap } from './useDialogFocusTrap'

function Dialog({ autoFocusField }: { autoFocusField: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  useDialogFocusTrap(ref, () => {})
  return (
    <div ref={ref} role="dialog">
      <button type="button">Close</button>
      <input aria-label="Name" autoFocus={autoFocusField} />
    </div>
  )
}

describe('useDialogFocusTrap — initial focus', () => {
  it('keeps the focus on a field the dialog marked autoFocus', () => {
    render(<Dialog autoFocusField />)
    expect(document.activeElement).toBe(screen.getByLabelText('Name'))
  })

  it('still focuses the first control when nothing inside holds focus', () => {
    render(<Dialog autoFocusField={false} />)
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Close' }))
  })
})
