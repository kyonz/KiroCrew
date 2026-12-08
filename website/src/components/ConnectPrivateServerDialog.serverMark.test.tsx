import { fireEvent, render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ServerMark } from './ConnectPrivateServerDialog'

// What the gateway's probe hands over for a logo on the server: a data: URL.
const LOGO = 'data:image/png;base64,iVBORw0KGgo='

describe('ServerMark', () => {
  it('draws the server logo the probe handed over', () => {
    const { container } = render(<ServerMark name="Acme Crews" logoUrl={LOGO} size={40} />)
    const img = container.querySelector('img')
    expect(img?.getAttribute('src')).toBe(LOGO)
    expect(container).not.toHaveTextContent('A')
  })

  it('falls back to the initial tile with no logo, or one that does not load', () => {
    const none = render(<ServerMark name="acme Crews" logoUrl={null} />)
    expect(none.container.querySelector('img')).toBeNull()
    expect(none.container).toHaveTextContent('A')
    const broken = render(<ServerMark name="Beta" logoUrl={LOGO} />)
    fireEvent.error(broken.container.querySelector('img')!)
    expect(broken.container.querySelector('img')).toBeNull()
    expect(broken.container).toHaveTextContent('B')
  })
})
