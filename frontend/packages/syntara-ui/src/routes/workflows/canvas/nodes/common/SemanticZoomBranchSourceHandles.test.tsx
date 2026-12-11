import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { axe } from 'vitest-axe'

import { SemanticZoomBranchSourceHandles } from './SemanticZoomBranchSourceHandles'

// React Flow renders Handle as a plain div with no role; the mock mirrors that
// markup so aria-label placed on the real element surfaces in accessibility rules.
vi.mock('@xyflow/react', () => ({
  Handle: ({
    type,
    id,
    style,
    'aria-label': ariaLabel,
  }: {
    type: string
    id: string
    style?: React.CSSProperties
    'aria-label'?: string
  }) => <div data-testid={`handle-${id}`} data-type={type} style={style} aria-label={ariaLabel} />,
  Position: {
    Top: 'top',
    Bottom: 'bottom',
    Left: 'left',
    Right: 'right',
  },
}))

describe('SemanticZoomBranchSourceHandles', () => {
  it('renders no output when handles is empty', () => {
    render(<SemanticZoomBranchSourceHandles handles={[]} />)
    expect(screen.queryByRole('group')).not.toBeInTheDocument()
  })

  it('names each branch handle through a named wrapper without the role-less handle div', () => {
    render(
      <SemanticZoomBranchSourceHandles
        handles={[
          { id: 'true', ariaLabel: 'True branch output' },
          { id: 'false', ariaLabel: 'False branch output' },
        ]}
      />
    )

    expect(screen.getByRole('group', { name: 'True branch output' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'False branch output' })).toBeInTheDocument()
    expect(screen.getByTestId('handle-true')).not.toHaveAttribute('aria-label')
    expect(screen.getByTestId('handle-false')).not.toHaveAttribute('aria-label')
    expect(screen.queryByText('True')).not.toBeInTheDocument()
    expect(screen.queryByText('False')).not.toBeInTheDocument()
  })

  it('has no accessibility violations when branch handles render', async () => {
    const { container } = render(
      <SemanticZoomBranchSourceHandles
        handles={[
          { id: 'true', ariaLabel: 'True branch output' },
          { id: 'false', ariaLabel: 'False branch output' },
        ]}
      />
    )

    expect(await axe(container)).toHaveNoViolations()
  })
})
