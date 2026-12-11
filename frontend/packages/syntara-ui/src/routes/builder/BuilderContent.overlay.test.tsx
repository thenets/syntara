import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ReactFlowProvider } from '@xyflow/react'
import type { ComponentProps, ReactNode } from 'react'
import * as React from 'react'
import { describe, expect, it, vi, beforeEach } from 'vitest'

import { approvalsClient, executionsClient, workflowClient } from '../../client'
import { AlertProvider } from '../../providers/alerts/AlertProvider'
import { FeatureFlagsProvider } from '../../providers/feature-flags-provider'
import { useWorkflowStore } from '../../stores/useWorkflowStore'

vi.mock('./components/StepEditorOverlay', () => ({
  StepEditorOverlay: ({ isOpen, onClose }: { isOpen: boolean; onClose: () => void }) =>
    isOpen ? (
      <div data-testid="step-editor-overlay">
        <button type="button" onClick={onClose}>
          Close editor
        </button>
      </div>
    ) : null,
}))

let shouldAutoSelectStep = false

vi.mock('./AddStepPanel', () => {
  return {
    AddStepPanel: ({ onSelectStep }: { onSelectStep: (stepTypeId: string, stepSubtypeId?: string | null) => void }) => {
      React.useEffect(() => {
        if (shouldAutoSelectStep) {
          onSelectStep('action', null)
        }
      }, [onSelectStep])
      return <div>Add step</div>
    },
  }
})

vi.mock('../../client', () => ({
  workflowClient: {
    useQuery: vi.fn(),
    useMutation: vi.fn(),
  },
  executionsClient: {
    useQuery: vi.fn(),
    useMutation: vi.fn(),
  },
  approvalsClient: {
    useQuery: vi.fn(),
    useMutation: vi.fn(),
  },
  authMiddleware: { onRequest: vi.fn() },
  interfaceTagMiddleware: { onRequest: vi.fn() },
}))

vi.mock('../../app/useUnsavedChanges', () => ({
  useUnsavedChanges: () => ({
    registerSaveHandler: vi.fn(),
    unregisterSaveHandler: vi.fn(),
  }),
}))

vi.mock('./useBuilderPermissions', () => ({
  useBuilderPermissions: () => ({
    canEdit: true,
    canCreate: true,
    canRun: true,
    canDelete: true,
    isLoading: false,
    tooltips: { edit: '', save: '', publish: '', unpublish: '', run: '', delete: '', create: '' },
  }),
}))

import { BuilderContent } from './BuilderContent'

type BuilderContentProps = ComponentProps<typeof BuilderContent>

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: false,
    },
  },
})

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={queryClient}>
    <FeatureFlagsProvider>
      <AlertProvider>
        <ReactFlowProvider>{children}</ReactFlowProvider>
      </AlertProvider>
    </FeatureFlagsProvider>
  </QueryClientProvider>
)

function renderBuilder(props: BuilderContentProps) {
  return render(<BuilderContent {...props} />, { wrapper })
}

describe('BuilderContent overlay', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    queryClient.clear()
    shouldAutoSelectStep = false

    // Reset workflow store to initial state to prevent test pollution
    useWorkflowStore.setState({
      currentWorkflow: null,
      workflowVersion: 0,
      edges: [],
      isDirty: false,
    })

    vi.mocked(approvalsClient.useQuery).mockReturnValue({ data: undefined, refetch: vi.fn() })
    vi.mocked(approvalsClient.useMutation).mockReturnValue({ mutate: vi.fn(), isPending: false })

    vi.mocked(executionsClient.useQuery).mockImplementation((method, path) => {
      if (method === 'get' && path === '/executions') {
        return {
          data: { resources: [] },
          isPending: false,
          isError: false,
          error: null,
          refetch: vi.fn(),
        }
      }
      return {
        data: undefined,
        isPending: false,
        isError: false,
        error: null,
        refetch: vi.fn(),
      }
    })
    vi.mocked(workflowClient.useQuery).mockImplementation((method, path) => {
      if (method === 'get' && path === '/workflows') {
        return {
          data: { resources: [] },
          isPending: false,
          isError: false,
          error: null,
          refetch: vi.fn(),
        }
      }
      return {
        data: undefined,
        isPending: false,
        isError: false,
        error: null,
        refetch: vi.fn(),
      }
    })
    vi.mocked(workflowClient.useMutation).mockReturnValue({
      mutate: vi.fn(),
      mutateAsync: vi.fn(),
      reset: vi.fn(),
      isPending: false,
      isError: false,
      isSuccess: false,
      isIdle: true,
      error: null,
      data: undefined,
      variables: undefined,
      context: undefined,
      failureCount: 0,
      failureReason: null,
      status: 'idle' as const,
      submittedAt: 0,
    })
    vi.mocked(executionsClient.useMutation).mockReturnValue({
      mutate: vi.fn(),
      mutateAsync: vi.fn(),
      reset: vi.fn(),
      isPending: false,
      isError: false,
      isSuccess: false,
      isIdle: true,
      error: null,
      data: undefined,
      variables: undefined,
      context: undefined,
      failureCount: 0,
      failureReason: null,
      status: 'idle' as const,
      submittedAt: 0,
    })
  })

  it('renders step editor overlay after selecting a step to add', async () => {
    const user = userEvent.setup()
    shouldAutoSelectStep = true

    renderBuilder({ workflow: undefined, isNew: true, workflowId: null })

    await user.click(screen.getByRole('button', { name: /add step/i }))

    await waitFor(() => {
      expect(screen.getByTestId('step-editor-overlay')).toBeInTheDocument()
    })
  })

  it('makes the canvas inert while the step editor overlay is open and restores it on close', async () => {
    const user = userEvent.setup()
    shouldAutoSelectStep = true

    renderBuilder({ workflow: undefined, isNew: true, workflowId: null })

    const canvas = screen.getByTestId('builder-canvas')
    expect(canvas).not.toHaveAttribute('inert')

    await user.click(screen.getByRole('button', { name: /add step/i }))

    await waitFor(() => {
      expect(screen.getByTestId('step-editor-overlay')).toBeInTheDocument()
    })
    // While the overlay covers it, the canvas subtree must not receive Tab focus.
    expect(canvas).toHaveAttribute('inert')

    // Stop auto-selecting: with no steps yet, the add-step panel remounts when
    // the editor closes and would immediately reopen it.
    shouldAutoSelectStep = false
    await user.click(screen.getByRole('button', { name: 'Close editor' }))

    await waitFor(() => {
      expect(screen.queryByTestId('step-editor-overlay')).not.toBeInTheDocument()
    })
    // Closing the overlay returns the canvas to the tab order.
    expect(canvas).not.toHaveAttribute('inert')
  })
})
