import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from './App'

const event = {
  id: 7,
  title: 'Jazz Under the Stars',
  description: '',
  start_time: '2027-01-15T19:00:00Z',
  end_time: '2027-01-15T22:00:00Z',
  booking_status: 'OPEN',
  venue: { id: 2, name: 'Meridian Hall', address: 'Mumbai', timezone: 'Asia/Kolkata' },
}

const makeMap = (statusA1 = 'AVAILABLE') => ({
  event,
  zones: [
    {
      id: 1,
      name: 'Platinum',
      description: 'Front rows',
      seats: [
        {
          id: 11,
          label: 'A1',
          row: 'A',
          number: 1,
          grid_row: 1,
          grid_column: 1,
          type: 'PREMIUM',
          status: statusA1,
        },
      ],
    },
    {
      id: 2,
      name: 'Balcony',
      description: 'Upper level',
      seats: [
        {
          id: 22,
          label: 'B1',
          row: 'B',
          number: 1,
          grid_row: 1,
          grid_column: 1,
          type: 'STANDARD',
          status: 'AVAILABLE',
        },
      ],
    },
  ],
})

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('SeatFlow', () => {
  beforeEach(() => {
    document.cookie = ''
    vi.stubGlobal('scrollTo', vi.fn())
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('shows upcoming events fetched from the API', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/auth/me/')) return json({ detail: 'Unauthorized' }, 401)
        if (url.pathname.endsWith('/events/')) return json([event])
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)
    expect(await screen.findByText('Jazz Under the Stars')).toBeInTheDocument()
    expect(screen.getByText(/Mumbai/)).toBeInTheDocument()
  })

  it('loads the event seat map, switches zones, and prompts sign-in when holding', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/csrf/')) {
          document.cookie = 'csrftoken=csrf-token'
          return json({ detail: 'CSRF cookie set' })
        }
        if (url.pathname.endsWith('/auth/me/')) return json({ detail: 'Unauthorized' }, 401)
        if (url.pathname.endsWith('/events/')) return json([event])
        if (url.pathname.endsWith('/seats/')) return json(makeMap())
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: /Find your seats/i }))
    expect(await screen.findByRole('button', { name: 'A1, available' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Balcony/ }))
    expect(await screen.findByRole('button', { name: 'B1, available' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'B1, available' }))
    expect(screen.getByText('B1')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Hold 1 seat/i }))
    expect(await screen.findByRole('heading', { name: 'Welcome back.' })).toBeInTheDocument()
  })

  it('shows conflict message and refreshes the map on 409', async () => {
    let seatMapCalls = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/csrf/')) {
          document.cookie = 'csrftoken=csrf-token'
          return json({ detail: 'CSRF cookie set' })
        }
        if (url.pathname.endsWith('/auth/me/')) {
          return json({ id: 1, email: 'user@example.test', name: 'Test User' })
        }
        if (url.pathname.endsWith('/events/')) return json([event])
        if (url.pathname.endsWith('/seats/')) {
          seatMapCalls += 1
          return json(makeMap(seatMapCalls >= 2 ? 'HELD' : 'AVAILABLE'))
        }
        if (url.pathname.endsWith('/holds/') && init?.method === 'POST') {
          return json({ detail: 'Conflict', code: 'conflict' }, 409)
        }
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: /Find your seats/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'A1, available' }))
    fireEvent.click(screen.getByRole('button', { name: /Hold 1 seat/i }))

    expect(
      await screen.findByText(/That seat was just taken by someone else/i)
    ).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'A1, held' })).toBeDisabled()
    })
  })

  it('runs the hold countdown from server expires_at and disables confirm while submitting', async () => {
    let resolveConfirm!: (value: Response) => void
    const confirmPromise = new Promise<Response>(resolve => {
      resolveConfirm = resolve
    })
    const bookingResponse = {
      id: 'bk-1',
      reference: 'ABCDE12345',
      status: 'CONFIRMED',
      created_at: '2026-12-22T12:00:00Z',
      seats: ['A1'],
      event,
    }

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/csrf/')) {
          document.cookie = 'csrftoken=csrf-token'
          return json({ detail: 'CSRF cookie set' })
        }
        if (url.pathname.endsWith('/auth/me/')) return json({ detail: 'Unauthorized' }, 401)
        if (url.pathname.endsWith('/auth/login/') && init?.method === 'POST') {
          return json({ id: 1, email: 'demo@seatflow.local', name: 'Demo Guest' })
        }
        if (url.pathname.endsWith('/events/')) return json([event])
        if (url.pathname.endsWith('/seats/')) return json(makeMap())
        if (url.pathname.endsWith('/holds/') && init?.method === 'POST') {
          const expiresAt = new Date(Date.now() + 120_000).toISOString()
          return json({ hold_id: 42, hold_token: 'tok-xyz', expires_at: expiresAt, seat_ids: [11] }, 201)
        }
        if (url.pathname.endsWith('/holds/42/confirm/') && init?.method === 'POST') {
          return confirmPromise
        }
        if (url.pathname.endsWith('/bookings/')) {
          return json([bookingResponse])
        }
        if (url.pathname.endsWith('/holds/') && (!init?.method || init.method === 'GET')) return json([])
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)

    // Sign in
    fireEvent.click(await screen.findByRole('button', { name: /Sign in/i }))
    fireEvent.change(screen.getByLabelText(/Email address/i), { target: { value: 'demo@seatflow.local' } })
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: 'demo-password-123' } })
    const modalButtons = screen.getAllByRole('button', { name: /Sign in/i })
    fireEvent.click(modalButtons[modalButtons.length - 1])
    expect(await screen.findByText('Demo Guest')).toBeInTheDocument()

    // Select & hold seat
    fireEvent.click(screen.getByRole('button', { name: /Find your seats/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'A1, available' }))
    fireEvent.click(screen.getByRole('button', { name: /Hold 1 seat/i }))

    // Countdown should appear near 02:00 / 01:59
    const timer = await screen.findByTestId('countdown-timer')
    expect(timer.textContent).toMatch(/0(1:5\d|2:00)/)

    // Confirm disables button while in progress
    const confirmBtn = screen.getByRole('button', { name: /Confirm reservation/i })
    fireEvent.click(confirmBtn)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Confirming…/i })).toBeDisabled()
    })

    // Resolve confirm -> receipt -> booking history
    resolveConfirm(json(bookingResponse, 201))
    expect(await screen.findByText('ABCDE12345')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /View my bookings/i }))
    expect(await screen.findByRole('heading', { name: /My bookings/i })).toBeInTheDocument()
    expect(await screen.findByText('ABCDE12345')).toBeInTheDocument()
  })

  it('cancels a confirmed booking from My bookings', async () => {
    const bookingResponse = {
      id: 'bk-cancel-1',
      reference: 'ZXCVB98765',
      status: 'CONFIRMED',
      created_at: '2026-12-22T12:00:00Z',
      seats: ['A1'],
      event,
    }

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/csrf/')) {
          document.cookie = 'csrftoken=csrf-token'
          return json({ detail: 'CSRF cookie set' })
        }
        if (url.pathname.endsWith('/auth/me/')) {
          return json({ id: 1, email: 'demo@seatflow.local', name: 'Demo Guest' })
        }
        if (url.pathname.endsWith('/events/')) return json([event])
        if (url.pathname.endsWith('/bookings/')) return json([bookingResponse])
        if (url.pathname.endsWith('/holds/')) return json([])
        if (url.pathname.endsWith('/bookings/bk-cancel-1/cancel/') && init?.method === 'POST') {
          return json({ ...bookingResponse, status: 'CANCELLED' })
        }
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: /My bookings/i }))
    expect(await screen.findByText('ZXCVB98765')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByText('CANCELLED')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument()
  })

  it('shows held seats in My bookings and releases them', async () => {
    const held = {
      id: 42,
      expires_at: new Date(Date.now() + 120_000).toISOString(),
      seats: ['A1'],
      event,
    }
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input))
      if (url.pathname.endsWith('/csrf/')) return json({})
      if (url.pathname.endsWith('/auth/me/')) return json({ id: 1, email: 'user@example.test', name: 'Test User' })
      if (url.pathname.endsWith('/events/')) return json([event])
      if (url.pathname.endsWith('/bookings/')) return json([])
      if (url.pathname.endsWith('/holds/')) return json([held])
      if (url.pathname.endsWith('/holds/42/') && init?.method === 'DELETE') return json({ released: 1 })
      return json({}, 404)
    }))

    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: /My bookings/i }))
    expect(await screen.findByText('Seats on hold')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Release seats/i }))
    await waitFor(() => expect(screen.queryByRole('button', { name: /Release seats/i })).not.toBeInTheDocument())
  })

  it('ticks the hold countdown down from server expires_at and clears expired holds', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-22T12:00:00Z'))
    let seatMapCalls = 0

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/csrf/')) {
          document.cookie = 'csrftoken=csrf-token'
          return json({ detail: 'CSRF cookie set' })
        }
        if (url.pathname.endsWith('/auth/me/')) {
          return json({ id: 1, email: 'user@example.test', name: 'Test User' })
        }
        if (url.pathname.endsWith('/events/')) return json([event])
        if (url.pathname.endsWith('/seats/')) {
          seatMapCalls += 1
          return json(makeMap())
        }
        if (url.pathname.endsWith('/holds/') && init?.method === 'POST') {
          return json(
            {
              hold_id: 99,
              hold_token: 'tok-expire',
              expires_at: new Date('2026-12-22T12:00:05Z').toISOString(),
              seat_ids: [11],
            },
            201
          )
        }
        return json({ detail: 'Not found' }, 404)
      })
    )

    const { act } = await import('@testing-library/react')
    const flush = async () => {
      await act(async () => {
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
        await Promise.resolve()
      })
    }

    render(<App />)
    await flush()
    fireEvent.click(screen.getByRole('button', { name: /Find your seats/i }))
    await flush()
    fireEvent.click(screen.getByRole('button', { name: 'A1, available' }))
    fireEvent.click(screen.getByRole('button', { name: /Hold 1 seat/i }))
    await flush()

    expect(screen.getByTestId('countdown-timer').textContent).toBe('00:05')
    const callsBeforeExpiry = seatMapCalls

    await act(async () => {
      vi.advanceTimersByTime(2000)
    })
    expect(screen.getByTestId('countdown-timer').textContent).toBe('00:03')

    await act(async () => {
      vi.advanceTimersByTime(3000)
    })
    await flush()

    expect(screen.queryByTestId('countdown-timer')).not.toBeInTheDocument()
    expect(screen.getByText(/Your hold expired\. Those seats are available again\./i)).toBeInTheDocument()
    expect(seatMapCalls).toBeGreaterThan(callsBeforeExpiry)
  })

  it('keeps the hold and reuses Idempotency-Key when confirm fails transiently', async () => {
    const keys: string[] = []
    let attempt = 0
    const bookingResponse = {
      id: 'bk-retry',
      reference: 'RETRY12345',
      status: 'CONFIRMED',
      created_at: '2026-12-22T12:00:00Z',
      seats: ['A1'],
      event,
    }

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/csrf/')) {
          document.cookie = 'csrftoken=csrf-token'
          return json({ detail: 'CSRF cookie set' })
        }
        if (url.pathname.endsWith('/auth/me/')) {
          return json({ id: 1, email: 'user@example.test', name: 'Test User' })
        }
        if (url.pathname.endsWith('/events/')) return json([event])
        if (url.pathname.endsWith('/seats/')) return json(makeMap())
        if (url.pathname.endsWith('/holds/') && init?.method === 'POST') {
          return json(
            { hold_id: 55, hold_token: 'tok-55', expires_at: new Date(Date.now() + 120_000).toISOString(), seat_ids: [11] },
            201
          )
        }
        if (url.pathname.endsWith('/holds/55/confirm/') && init?.method === 'POST') {
          const hdrs = init.headers as Record<string, string>
          keys.push(hdrs['Idempotency-Key'])
          attempt += 1
          if (attempt === 1) return json({ detail: 'Temporary outage' }, 503)
          return json(bookingResponse, 201)
        }
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: /Find your seats/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'A1, available' }))
    fireEvent.click(screen.getByRole('button', { name: /Hold 1 seat/i }))
    fireEvent.click(await screen.findByRole('button', { name: /Confirm reservation/i }))

    expect(await screen.findByText('Temporary outage')).toBeInTheDocument()
    // Hold stays active so the user can safely retry with the same token and key.
    expect(screen.getByTestId('countdown-timer')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Confirm reservation/i }))
    expect(await screen.findByText('RETRY12345')).toBeInTheDocument()
    expect(keys.length).toBe(2)
    expect(keys[0]).toBeTruthy()
    expect(keys[1]).toBe(keys[0])
  })

  it('positions seats by grid coordinates, closes auth dialog on Escape, and reuses existing CSRF cookie', async () => {
    document.cookie = 'csrftoken=existing-csrf-token'
    let csrfCalls = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/csrf/')) {
          csrfCalls += 1
          return json({ detail: 'CSRF cookie set' })
        }
        if (url.pathname.endsWith('/auth/me/')) return json({ detail: 'Unauthorized' }, 401)
        if (url.pathname.endsWith('/events/')) return json([event])
        if (url.pathname.endsWith('/seats/')) {
          return json({
            event,
            zones: [
              {
                id: 1,
                name: 'Platinum',
                description: 'Front rows',
                seats: [
                  { id: 11, label: 'B3', row: 'B', number: 3, grid_row: 2, grid_column: 3, type: 'PREMIUM', status: 'AVAILABLE' },
                ],
              },
            ],
          })
        }
        if (url.pathname.endsWith('/auth/login/') && init?.method === 'POST') {
          return json({ id: 1, email: 'user@example.test', name: 'Test User' })
        }
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: /Find your seats/i }))
    const seatBtn = await screen.findByRole('button', { name: 'B3, available' })
    expect(seatBtn.style.gridRow).toBe('2')
    expect(seatBtn.style.gridColumn).toBe('3')

    fireEvent.click(screen.getByRole('button', { name: /Sign in/i }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: /Sign in/i }))
    fireEvent.change(screen.getByLabelText(/Email address/i), { target: { value: 'user@example.test' } })
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: 'short' } })
    const buttons = screen.getAllByRole('button', { name: /Sign in/i })
    fireEvent.click(buttons[buttons.length - 1])
    expect(await screen.findByText('Test User')).toBeInTheDocument()
    expect(csrfCalls).toBe(0)
  })

  it('waits for session restoration before opening sign-in on immediate My bookings click', async () => {
    let resolveMe!: (value: Response) => void
    const mePromise = new Promise<Response>(resolve => {
      resolveMe = resolve
    })
    const bookingResponse = {
      id: 'bk-race-1',
      reference: 'RACE123456',
      status: 'CONFIRMED',
      created_at: '2026-12-22T12:00:00Z',
      seats: ['A1'],
      event,
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/auth/me/')) return mePromise
        if (url.pathname.endsWith('/events/')) return json([event])
        if (url.pathname.endsWith('/bookings/')) return json([bookingResponse])
        if (url.pathname.endsWith('/holds/')) return json([])
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)
    fireEvent.click(screen.getByRole('button', { name: /My bookings/i }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    resolveMe(json({ id: 1, email: 'user@example.test', name: 'Test User' }))
    expect(await screen.findByText('RACE123456')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('opens sign-in after session restoration fails for an immediate My bookings click', async () => {
    let resolveMe!: (value: Response) => void
    const mePromise = new Promise<Response>(resolve => {
      resolveMe = resolve
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input))
        if (url.pathname.endsWith('/auth/me/')) return mePromise
        if (url.pathname.endsWith('/events/')) return json([event])
        return json({ detail: 'Not found' }, 404)
      })
    )

    render(<App />)
    fireEvent.click(screen.getByRole('button', { name: /My bookings/i }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    resolveMe(json({ detail: 'Unauthorized' }, 401))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })
})
