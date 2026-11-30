import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Thumb } from './InboxBits'

describe('Thumb', () => {
  it('falls back to the no-image placeholder when the picture fails to load', () => {
    const { container } = render(<Thumb fileId={7} />)
    const img = container.querySelector('img')
    expect(img).toHaveAttribute('src', '/api/files/7/content')
    fireEvent.error(img!)
    expect(screen.getByRole('img', { name: 'No image' })).toBeInTheDocument()
    expect(container.querySelector('img')).toBeNull()
  })

  it('shows nothing for a failed large picture', () => {
    const { container } = render(<Thumb fileId={7} size="large" />)
    fireEvent.error(container.querySelector('img')!)
    expect(container.firstChild).toBeNull()
  })
})
