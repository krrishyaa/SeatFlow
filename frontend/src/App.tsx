import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './App.css'

const API = (import.meta.env.VITE_API_URL || `${window.location.origin}/api`).replace(/\/$/, '')
const MAX_SEATS = 6

type EventItem = {
  id: number
  title: string
  description: string
  start_time: string
  end_time: string
  booking_status: string
  venue: { id: number; name: string; address: string; timezone: string }
}
type Seat = {
  id: number
  label: string
  row: string
  number: number
  grid_row: number
  grid_column: number
  type: string
  price?: string
  status: string
}
type Zone = { id: number; name: string; description: string; seats: Seat[] }
type User = { id: number; email: string; name: string }
type Booking = {
  id: string
  reference: string
  status: string
  created_at: string
  seats: string[]
  event: EventItem
}
type MapData = { event: EventItem; zones: Zone[] }
type HoldState = { id: number; token: string; expiry: number; labels: string[]; idempotencyKey: string }
type PendingHold = { id: number; expires_at: string; seats: string[]; event: EventItem }

class ApiError extends Error {
  status: number
  code?: string
  constructor(message: string, status: number, code?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

function cookie(name: string) {
  return document.cookie.split('; ').find(x => x.startsWith(`${name}=`))?.split('=').slice(1).join('=') ?? ''
}

async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const method = (options.method ?? 'GET').toUpperCase()
  const request = async (url: string, init: RequestInit) => {
    try {
      return await fetch(url, init)
    } catch {
      throw new ApiError('Cannot reach the SeatFlow API. Check that the backend is running and try again.', 0)
    }
  }
  const ensureCsrf = async () => {
    const csrfResponse = await request(`${API}/csrf/`, { credentials: 'include' })
    if ([500, 502, 503, 504].includes(csrfResponse.status)) {
      throw new ApiError('Cannot reach the SeatFlow API. Check that the backend is running and try again.', csrfResponse.status)
    }
    if (!csrfResponse.ok) throw new ApiError('Could not initialize the reservation request. Please try again.', csrfResponse.status)
  }
  const isWrite = method !== 'GET' && method !== 'HEAD'
  if (isWrite && !cookie('csrftoken')) {
    await ensureCsrf()
  }
  const send = () =>
    request(`${API}${path}`, {
      credentials: 'include',
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...(method !== 'GET' ? { 'X-CSRFToken': decodeURIComponent(cookie('csrftoken')) } : {}),
        ...options.headers,
      },
    })
  let response = await send()
  if (isWrite && response.status === 403) {
    await ensureCsrf()
    response = await send()
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new ApiError(data.detail ?? `Request failed (${response.status})`, response.status, data.code)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

const dateLabel = (date: string, timeZone = 'Asia/Kolkata') =>
  new Intl.DateTimeFormat('en-IN', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    timeZone,
  }).format(new Date(date))

function seatStateGlyph(status: string, isSelected: boolean) {
  if (isSelected) return '✓'
  if (status === 'HELD') return '◷'
  if (status === 'BOOKED') return '×'
  return ''
}

function App() {
  const [events, setEvents] = useState<EventItem[]>([])
  const [eventsError, setEventsError] = useState('')
  const [user, setUser] = useState<User | null>(null)
  const [bookings, setBookings] = useState<Booking[]>([])
  const [pendingHolds, setPendingHolds] = useState<PendingHold[]>([])
  const [holdsError, setHoldsError] = useState('')
  const [releasingId, setReleasingId] = useState<number | null>(null)
  const [bookingsLoading, setBookingsLoading] = useState(false)
  const [bookingsError, setBookingsError] = useState('')
  const [active, setActive] = useState<EventItem | null>(null)
  const [map, setMap] = useState<MapData | null>(null)
  const [mapLoading, setMapLoading] = useState(false)
  const [mapError, setMapError] = useState('')
  const [zoneId, setZoneId] = useState<number | null>(null)
  const [selected, setSelected] = useState<number[]>([])
  const [hold, setHold] = useState<HoldState | null>(null)
  const [remaining, setRemaining] = useState(0)
  const [booking, setBooking] = useState<Booking | null>(null)
  const [auth, setAuth] = useState<'login' | 'register' | null>(null)
  const [openBookingsAfterLogin, setOpenBookingsAfterLogin] = useState(false)
  const [authForm, setAuthForm] = useState({ name: '', email: '', password: '' })
  const [authBusy, setAuthBusy] = useState(false)
  const [holdBusy, setHoldBusy] = useState(false)
  const [confirmBusy, setConfirmBusy] = useState(false)
  const [cancellingId, setCancellingId] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [loading, setLoading] = useState(true)
  const [authChecking, setAuthChecking] = useState(true)
  const pendingBookingsOnAuthRef = useRef(false)
  const [view, setView] = useState<'discover' | 'bookings'>('discover')

  const zone = map?.zones.find(item => item.id === zoneId) ?? map?.zones[0]

  const refreshMap = useCallback(async (id: number) => {
    const result = await api<MapData>(`/events/${id}/seats/`)
    setMap(result)
    setMapError('')
    setZoneId(current => (result.zones.some(z => z.id === current) ? current : result.zones[0]?.id ?? null))
  }, [])

  useEffect(() => {
    let cancelled = false
    Promise.all([
      api<EventItem[]>('/events/')
        .then(data => {
          if (cancelled) return
          setEvents(data)
          setEventsError('')
        })
        .catch(error => {
          if (!cancelled) setEventsError((error as Error).message)
        }),
      api<User>('/auth/me/')
        .then(restoredUser => {
          if (cancelled) return
          setUser(restoredUser)
          if (pendingBookingsOnAuthRef.current) {
            pendingBookingsOnAuthRef.current = false
            setActive(null)
            setBookingsLoading(true)
            setView('bookings')
          }
        })
        .catch(() => {
          if (cancelled) return
          setUser(null)
          if (pendingBookingsOnAuthRef.current) {
            pendingBookingsOnAuthRef.current = false
            setOpenBookingsAfterLogin(true)
            setAuth('login')
          }
        })
        .finally(() => {
          if (!cancelled) setAuthChecking(false)
        }),
    ]).finally(() => {
      if (!cancelled) setLoading(false)
    })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!active) return
    const id = active.id
    let cancelled = false
    api<MapData>(`/events/${id}/seats/`)
      .then(result => {
        if (cancelled) return
        setMap(result)
        setMapError('')
        setZoneId(current => (result.zones.some(z => z.id === current) ? current : result.zones[0]?.id ?? null))
      })
      .catch(error => {
        if (!cancelled) setMapError((error as Error).message)
      })
      .finally(() => {
        if (!cancelled) setMapLoading(false)
      })
    const timer = setInterval(() => {
      refreshMap(id).catch(() => {})
    }, 5000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [active, refreshMap])

  useEffect(() => {
    if (view !== 'bookings' || !user) return
    let cancelled = false
    api<Booking[]>('/bookings/')
      .then(data => {
        if (!cancelled) {
          setBookings(data)
          setBookingsError('')
        }
      })
      .catch(error => {
        if (!cancelled) setBookingsError((error as Error).message)
      })
      .finally(() => {
        if (!cancelled) setBookingsLoading(false)
      })
    api<PendingHold[]>('/holds/')
      .then(data => {
        if (!cancelled) {
          setPendingHolds(data)
          setHoldsError('')
        }
      })
      .catch(error => {
        if (!cancelled) setHoldsError((error as Error).message)
      })
    return () => {
      cancelled = true
    }
  }, [view, user])

  useEffect(() => {
    if (!auth) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setAuth(null)
        setOpenBookingsAfterLogin(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [auth])

  useEffect(() => {
    if (view !== 'bookings' || !pendingHolds.length) return
    const timer = setInterval(() => {
      setPendingHolds(list => list.filter(item => new Date(item.expires_at).getTime() > Date.now()))
    }, 1000)
    return () => clearInterval(timer)
  }, [view, pendingHolds.length])

  useEffect(() => {
    if (!hold) return
    const updateRemaining = () => {
      const left = Math.max(0, Math.ceil((hold.expiry - Date.now()) / 1000))
      setRemaining(left)
      if (left === 0) {
        setHold(null)
        setSelected([])
        setMessage('Your hold expired. Those seats are available again.')
        if (active) void refreshMap(active.id).catch(() => {})
      }
    }
    updateRemaining()
    const timer = setInterval(updateRemaining, 1000)
    return () => clearInterval(timer)
  }, [hold, active, refreshMap])

  const openEvent = (event: EventItem) => {
    setActive(event)
    setMap(null)
    setMapLoading(true)
    setMapError('')
    setSelected([])
    setHold(null)
    setBooking(null)
    setMessage('')
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  const toggleSeat = (seat: Seat) => {
    if (hold || seat.status !== 'AVAILABLE') return
    setSelected(list => {
      if (list.includes(seat.id)) return list.filter(id => id !== seat.id)
      if (list.length >= MAX_SEATS) {
        setMessage(`You can hold at most ${MAX_SEATS} seats at a time.`)
        return list
      }
      return [...list, seat.id]
    })
  }

  const startHold = async () => {
    if (!user) {
      setAuth('login')
      return
    }
    if (!active || !selected.length || holdBusy) return
    setHoldBusy(true)
    try {
      const result = await api<{ hold_id: number; hold_token: string; expires_at: string }>('/holds/', {
        method: 'POST',
        body: JSON.stringify({ event_id: active.id, seat_ids: selected }),
      })
      const labels =
        map?.zones.flatMap(z => z.seats).filter(s => selected.includes(s.id)).map(s => s.label) ?? []
      const expiry = new Date(result.expires_at).getTime()
      setRemaining(Math.max(0, Math.ceil((expiry - Date.now()) / 1000)))
      setHold({
        id: result.hold_id,
        token: result.hold_token,
        expiry,
        labels,
        idempotencyKey: crypto.randomUUID(),
      })
      setMessage('Seats held for you. Confirm before the timer ends.')
      await refreshMap(active.id).catch(() => {})
    } catch (error) {
      const err = error as ApiError
      if (err.status === 409) {
        setMessage('That seat was just taken by someone else. The map has been refreshed — please pick another seat.')
      } else {
        setMessage(err.message)
      }
      setSelected([])
      await refreshMap(active.id).catch(() => {})
    } finally {
      setHoldBusy(false)
    }
  }

  const cancelHold = async () => {
    if (!hold || confirmBusy) return
    setConfirmBusy(true)
    try {
      await api(`/holds/${hold.id}/`, { method: 'DELETE' })
    } catch (error) {
      setMessage((error as Error).message)
      return
    } finally {
      setConfirmBusy(false)
    }
    setHold(null)
    setSelected([])
    if (active) await refreshMap(active.id).catch(() => {})
    setMessage('Your hold was released.')
  }

  const confirm = async () => {
    if (!hold || confirmBusy) return
    setConfirmBusy(true)
    try {
      const result = await api<Booking>(`/holds/${hold.id}/confirm/`, {
        method: 'POST',
        headers: { 'Idempotency-Key': hold.idempotencyKey },
        body: JSON.stringify({ hold_token: hold.token }),
      })
      setBooking(result)
      setBookings(list => [result, ...list.filter(item => item.id !== result.id)])
      setHold(null)
      setSelected([])
      setMessage('Reservation confirmed. No payment was taken.')
      if (active) await refreshMap(active.id).catch(() => {})
    } catch (error) {
      const err = error as ApiError
      if (err.status === 409) {
        setMessage('That seat is no longer available. The map has been refreshed.')
      } else if (err.status === 410) {
        setMessage('Your hold expired before confirmation. Please select seats again.')
      } else {
        setMessage(err.message)
      }
      if ([404, 409, 410].includes(err.status)) {
        setHold(null)
        setSelected([])
      }
      if (active) await refreshMap(active.id).catch(() => {})
    } finally {
      setConfirmBusy(false)
    }
  }

  const cancelBooking = async (bookingId: string) => {
    if (cancellingId) return
    setCancellingId(bookingId)
    try {
      const updated = await api<Booking>(`/bookings/${bookingId}/cancel/`, { method: 'POST' })
      setBookings(list => list.map(item => (item.id === bookingId ? updated : item)))
      setBooking(current => current?.id === bookingId ? updated : current)
      setMessage('Booking cancelled. Your seats are available again.')
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setCancellingId(null)
    }
  }

  const releasePendingHold = async (id: number) => {
    if (releasingId !== null) return
    setReleasingId(id)
    try {
      await api(`/holds/${id}/`, { method: 'DELETE' })
      setPendingHolds(list => list.filter(item => item.id !== id))
      if (hold?.id === id) {
        setHold(null)
        setSelected([])
      }
      setMessage('Your held seats were released.')
    } catch (error) {
      setMessage((error as Error).message)
      api<PendingHold[]>('/holds/')
        .then(data => {
          setPendingHolds(data)
          setHoldsError('')
        })
        .catch(refreshError => setHoldsError((refreshError as Error).message))
    } finally {
      setReleasingId(null)
    }
  }

  const submitAuth = async (event: React.FormEvent) => {
    event.preventDefault()
    if (authBusy) return
    setAuthBusy(true)
    try {
      const path = auth === 'register' ? '/auth/register/' : '/auth/login/'
      const result = await api<User>(path, { method: 'POST', body: JSON.stringify(authForm) })
      setUser(result)
      setAuth(null)
      if (openBookingsAfterLogin) {
        setActive(null)
        setBookingsLoading(true)
        setView('bookings')
        setOpenBookingsAfterLogin(false)
      }
      setMessage(`Welcome, ${result.name}.`)
      setAuthForm({ name: '', email: '', password: '' })
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setAuthBusy(false)
    }
  }

  const logout = async () => {
    try {
      await api('/auth/logout/', { method: 'POST' })
    } finally {
      setUser(null)
      setBookings([])
      setPendingHolds([])
      setHoldsError('')
      setHold(null)
      setSelected([])
      setView('discover')
      setMessage('You are signed out.')
    }
  }

  const availableCount = useMemo(
    () => map?.zones.reduce((sum, z) => sum + z.seats.filter(s => s.status === 'AVAILABLE').length, 0) ?? 0,
    [map]
  )

  return (
    <div className="app-shell">
      <header className="topbar">
        <a
          className="brand"
          href="#home"
          onClick={e => {
            e.preventDefault()
            pendingBookingsOnAuthRef.current = false
            setActive(null)
            setView('discover')
          }}
        >
          <span className="brand-mark">S</span> seatflow
        </a>
        <nav>
          <button
            className={!active && view === 'discover' ? 'nav-active' : ''}
            onClick={() => {
              pendingBookingsOnAuthRef.current = false
              setActive(null)
              setView('discover')
            }}
          >
            Discover
          </button>
          <button
            className={view === 'bookings' ? 'nav-active' : ''}
            onClick={() => {
              if (authChecking) {
                pendingBookingsOnAuthRef.current = true
              } else if (!user) {
                setOpenBookingsAfterLogin(true)
                setAuth('login')
              } else {
                setActive(null)
                setBookingsLoading(true)
                setView('bookings')
              }
            }}
          >
            My bookings
          </button>
        </nav>
        <div className="account">
          {user ? (
            <>
              <span className="user-name">{user.name}</span>
              <button className="text-button" onClick={logout}>
                Sign out
              </button>
            </>
          ) : (
            <button className="sign-in" onClick={() => {
              pendingBookingsOnAuthRef.current = false
              setOpenBookingsAfterLogin(false)
              setAuth('login')
            }}>
              Sign in <span>↗</span>
            </button>
          )}
        </div>
      </header>

      {message && (
        <div className="notice" role="status">
          <span>{message}</span>
          <button aria-label="Dismiss message" onClick={() => setMessage('')}>
            ×
          </button>
        </div>
      )}

      {!active && view === 'discover' && (
        <>
          <section className="hero" id="home">
            <div className="hero-copy">
              <span className="eyebrow">
                <i /> YOUR NIGHT, YOUR SEAT
              </span>
              <h1>
                Find your
                <br />
                <em>front row.</em>
              </h1>
              <p>Live music, shared moments, and the seat that makes it yours. Find your next night out.</p>
              <button
                className="button-primary"
                onClick={() => document.getElementById('events')?.scrollIntoView({ behavior: 'smooth' })}
              >
                Explore events <span>↓</span>
              </button>
              <div className="hero-foot">
                <span>✳</span> Real seats. Instant holds. No guesswork.
              </div>
            </div>
            <div className="hero-art" aria-label="Abstract stage lights">
              <div className="art-glow" />
              <div className="art-disc disc-one" />
              <div className="art-disc disc-two" />
              <div className="art-disc disc-three" />
              <div className="stage-line" />
              <div className="art-caption">
                <span>LIVE IS BETTER</span>
                <b>Make a night of it.</b>
              </div>
              <span className="art-star star-a">✳</span>
              <span className="art-star star-b">✳</span>
            </div>
          </section>

          <main className="event-section" id="events">
            <div className="section-heading">
              <div>
                <span className="eyebrow">THE UPCOMING LIST</span>
                <h2>
                  Good nights ahead<span>.</span>
                </h2>
              </div>
              <span className="event-count">{events.length.toString().padStart(2, '0')} EVENTS</span>
            </div>
            {loading ? (
              <div className="loading">Finding the good stuff…</div>
            ) : eventsError ? (
              <div className="error-state" role="alert">
                Could not load events: {eventsError}
              </div>
            ) : events.length === 0 ? (
              <div className="empty">No upcoming events just yet. Check back soon.</div>
            ) : (
              <div className="event-grid">
                {events.map((event, index) => (
                  <article className={`event-card card-${index % 3}`} key={event.id}>
                    <div className="event-art">
                      <div className="event-art-text">
                        {index === 0 ? 'AFTER' : 'LIVE'}
                        <br />
                        {index === 1 ? 'HOURS' : 'TONIGHT'}
                      </div>
                      <span className="event-symbol">{index === 0 ? '♫' : index === 1 ? '✳' : '◒'}</span>
                      <span className="card-index">0{index + 1}</span>
                    </div>
                    <div className="event-info">
                      <div className="event-meta">
                        <span>{dateLabel(event.start_time, event.venue.timezone)}</span>
                        <span>BOOKING OPEN</span>
                      </div>
                      <h3>{event.title}</h3>
                      <p>
                        {event.venue.name} <span>·</span> {event.venue.address}
                      </p>
                      <button className="event-action" onClick={() => openEvent(event)}>
                        Find your seats <span>↗</span>
                      </button>
                    </div>
                  </article>
                ))}
              </div>
            )}
          </main>
        </>
      )}

      {active && view === 'discover' && (
        <main className="booking-page">
          <button
            className="back-link"
            onClick={() => {
              setActive(null)
              setMap(null)
            }}
          >
            ← Back to events
          </button>
          <div className="booking-heading">
            <div>
              <span className="eyebrow">{active.venue.name.toUpperCase()}</span>
              <h1>{active.title}</h1>
              <p>
                {dateLabel(active.start_time, active.venue.timezone)} <span>·</span> {active.venue.address}
              </p>
            </div>
            <span className="availability-pill">
              <i /> {availableCount} seats available
            </span>
          </div>

          {booking ? (
            <section className="confirmation">
              <div className="confirm-icon">{booking.status === 'CANCELLED' ? '×' : '✓'}</div>
              <span className="eyebrow">{booking.status === 'CANCELLED' ? 'BOOKING CANCELLED' : 'YOU’RE ON THE LIST'}</span>
              <h2>{booking.status === 'CANCELLED' ? 'Reservation cancelled.' : 'It’s a date.'}</h2>
              <p>{booking.status === 'CANCELLED'
                ? `Your seats for ${booking.event.title} have been released.`
                : `Your seats are confirmed for ${booking.event.title}.`}</p>
              <div className="receipt">
                <div>
                  <span>BOOKING REFERENCE</span>
                  <b>{booking.reference}</b>
                </div>
                <div>
                  <span>YOUR SEATS</span>
                  <b>{booking.seats.join(', ')}</b>
                </div>
                <div>
                  <span>VENUE</span>
                  <b>{booking.event.venue.name}</b>
                </div>
              </div>
              <button
                className="button-primary"
                onClick={() => {
                  setBooking(null)
                  setActive(null)
                  setBookingsLoading(true)
                  setView('bookings')
                }}
              >
                View my bookings <span>↗</span>
              </button>
              {booking.status === 'CONFIRMED' && (
                <button
                  className="release-button"
                  disabled={cancellingId !== null}
                  onClick={() => cancelBooking(booking.id)}
                >
                  {cancellingId === booking.id ? 'Cancelling…' : 'Cancel booking'}
                </button>
              )}
            </section>
          ) : (
            <div className="seat-layout">
              <section className="seat-panel">
                <div className="stage">
                  <span>STAGE</span>
                </div>
                {mapLoading && !map ? (
                  <div className="loading">Loading seat map…</div>
                ) : mapError && !map ? (
                  <div className="error-state" role="alert">
                    Could not load seat map: {mapError}
                  </div>
                ) : !map || map.zones.length === 0 ? (
                  <div className="empty">No seats configured for this event yet.</div>
                ) : (
                  <>
                    <div className="zone-tabs">
                      {map.zones.map(z => (
                        <button
                          key={z.id}
                          onClick={() => {
                            setZoneId(z.id)
                            setSelected([])
                          }}
                          className={zone?.id === z.id ? 'zone-selected' : ''}
                        >
                          {z.name}
                          <span>{z.seats.length} seats</span>
                        </button>
                      ))}
                    </div>
                    {zone && (
                      <>
                        <div className="seat-legend">
                          <span>
                            <i className="available-dot" /> Available
                          </span>
                          <span>
                            <i className="selected-dot">✓</i> Selected
                          </span>
                          <span>
                            <i className="held-dot">◷</i> Held
                          </span>
                          <span>
                            <i className="booked-dot">×</i> Booked
                          </span>
                        </div>
                        {zone.seats.length === 0 ? (
                          <div className="empty">No seats in this zone.</div>
                        ) : (
                          <div className="seat-scroll">
                            <div
                              className="seat-grid"
                              style={{
                                gridTemplateColumns: `repeat(${Math.max(
                                  ...zone.seats.map(s => s.grid_column),
                                  1
                                )}, minmax(30px,1fr))`,
                              }}
                            >
                              {zone.seats.map(seat => {
                                const isSelected = selected.includes(seat.id)
                                const glyph = seatStateGlyph(seat.status, isSelected)
                                return (
                                  <button
                                    key={seat.id}
                                    style={{ gridRow: seat.grid_row, gridColumn: seat.grid_column }}
                                    title={`${seat.label} · ${seat.status}`}
                                    aria-label={`${seat.label}, ${seat.status.toLowerCase()}${isSelected ? ', selected' : ''}`}
                                    aria-pressed={isSelected}
                                    disabled={seat.status !== 'AVAILABLE' || !!hold}
                                    onClick={() => toggleSeat(seat)}
                                    className={`seat seat-${seat.status.toLowerCase()} ${
                                      isSelected ? 'seat-selected' : ''
                                    }`}
                                  >
                                    <span className="seat-num">{seat.number}</span>
                                    {glyph && (
                                      <span className="seat-glyph" aria-hidden="true">
                                        {glyph}
                                      </span>
                                    )}
                                  </button>
                                )
                              })}
                            </div>
                          </div>
                        )}
                        <p className="zone-note">
                          {zone.name} · {zone.description} · Max {MAX_SEATS} seats per hold
                        </p>
                      </>
                    )}
                  </>
                )}
              </section>

              <aside className="selection-panel">
                <span className="eyebrow">YOUR SELECTION</span>
                <h2>{hold ? 'Seats are on hold' : 'Choose your seats'}</h2>
                <p className="selection-copy">
                  {hold
                    ? 'These seats are saved just for you. Complete your reservation before time runs out.'
                    : 'Select up to 6 available seats on the map. Your seats are only secured after you place a hold.'}
                </p>
                <div className="selection-seats">
                  {hold ? (
                    hold.labels.map(label => <span key={label}>{label}</span>)
                  ) : selected.length ? (
                    map?.zones
                      .flatMap(z => z.seats)
                      .filter(s => selected.includes(s.id))
                      .map(s => <span key={s.id}>{s.label}</span>)
                  ) : (
                    <span className="muted">No seats selected</span>
                  )}
                </div>
                {hold && (
                  <div className="countdown" aria-live="polite">
                    <span>HOLD EXPIRES IN</span>
                    <b data-testid="countdown-timer">
                      {String(Math.floor(remaining / 60)).padStart(2, '0')}:
                      {String(remaining % 60).padStart(2, '0')}
                    </b>
                  </div>
                )}
                {hold ? (
                  <>
                    <button
                      disabled={confirmBusy}
                      className="button-primary wide"
                      onClick={confirm}
                    >
                      {confirmBusy ? 'Confirming…' : 'Confirm reservation'} <span>↗</span>
                    </button>
                    <button
                      disabled={confirmBusy}
                      className="release-button"
                      onClick={cancelHold}
                    >
                      Release these seats
                    </button>
                  </>
                ) : (
                  <button
                    disabled={!selected.length || holdBusy}
                    className="button-primary wide"
                    onClick={startHold}
                  >
                    {holdBusy
                      ? 'Holding seats…'
                      : `Hold ${selected.length || ''} seat${selected.length === 1 ? '' : 's'}`}{' '}
                    <span>↗</span>
                  </button>
                )}
                <small>Seat status is verified by SeatFlow when you place a hold. Live updates every 5s.</small>
              </aside>
            </div>
          )}
        </main>
      )}

      {!active && view === 'bookings' && (
        <main className="booking-page">
          <div className="section-heading">
            <div>
              <span className="eyebrow">YOUR PLANS</span>
              <h2>
                My bookings<span>.</span>
              </h2>
            </div>
          </div>
          {bookingsLoading ? (
            <div className="loading">Loading your bookings…</div>
          ) : bookingsError ? (
            <div className="error-state" role="alert">
              Could not load bookings: {bookingsError}
            </div>
          ) : bookings.length ? (
            <div className="booking-list">
              {bookings.map(item => (
                <article key={item.id} className="booking-row">
                  <div className="booking-check">✓</div>
                  <div>
                    <h3>{item.event.title}</h3>
                    <p>
                      {item.event.venue.name} · {dateLabel(item.event.start_time, item.event.venue.timezone)}
                    </p>
                  </div>
                  <div>
                    <span>SEATS</span>
                    <b>{item.seats.join(', ')}</b>
                  </div>
                  <div>
                    <span>REFERENCE</span>
                    <b>{item.reference}</b>
                  </div>
                  <div className="booking-actions">
                    <span className={item.status === 'CANCELLED' ? 'cancelled-tag' : 'confirmed-tag'}>
                      {item.status}
                    </span>
                    {item.status === 'CONFIRMED' && (
                      <button
                        className="cancel-booking-button"
                        disabled={cancellingId === item.id}
                        onClick={() => cancelBooking(item.id)}
                      >
                        {cancellingId === item.id ? 'Cancelling…' : 'Cancel'}
                      </button>
                    )}
                  </div>
                </article>
              ))}
            </div>
          ) : pendingHolds.length === 0 && !holdsError ? (
            <div className="empty">No bookings yet. Find a show that feels like you.</div>
          ) : null}
          {holdsError && <div className="error-state" role="alert">Could not load held seats: {holdsError}</div>}
          {pendingHolds.length > 0 && (
            <section>
              <h3>Seats on hold</h3>
              <div className="booking-list">
                {pendingHolds.map(item => (
                  <article key={item.id} className="booking-row hold-row">
                    <div className="booking-check">◷</div>
                    <div>
                      <h3>{item.event.title}</h3>
                      <p>Hold expires {dateLabel(item.expires_at, item.event.venue.timezone)}</p>
                    </div>
                    <div><span>SEATS</span><b>{item.seats.join(', ')}</b></div>
                    <div className="booking-actions">
                      <span className="confirmed-tag">HELD</span>
                      <button
                        className="cancel-booking-button"
                        disabled={releasingId !== null}
                        onClick={() => releasePendingHold(item.id)}
                      >
                        {releasingId === item.id ? 'Releasing…' : 'Release seats'}
                      </button>
                    </div>
                  </article>
                ))}
              </div>
            </section>
          )}
        </main>
      )}

      <footer>
        <span className="brand">
          <span className="brand-mark small">S</span> seatflow
        </span>
        <span>Good seats. Better nights.</span>
        <span>MADE FOR THE MOMENT · 2026</span>
      </footer>

      {auth && (
        <div className="modal-backdrop" onClick={() => {
          setAuth(null)
          setOpenBookingsAfterLogin(false)
        }}>
          <section
            className="auth-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="auth-modal-title"
            onClick={e => e.stopPropagation()}
          >
            <button className="modal-close" aria-label="Close dialog" onClick={() => {
              setAuth(null)
              setOpenBookingsAfterLogin(false)
            }}>
              ×
            </button>
            <span className="eyebrow">SEATFLOW ACCOUNT</span>
            <h2 id="auth-modal-title">{auth === 'login' ? 'Welcome back.' : 'Make it a night.'}</h2>
            <p>
              {auth === 'login'
                ? 'Sign in to hold seats and keep your bookings together.'
                : 'Create an account to reserve the seats you love.'}
            </p>
            <form onSubmit={submitAuth}>
              {auth === 'register' && (
                <label>
                  Your name
                  <input
                    required
                    value={authForm.name}
                    onChange={e => setAuthForm({ ...authForm, name: e.target.value })}
                    autoComplete="name"
                  />
                </label>
              )}
              <label>
                Email address
                <input
                  required
                  type="email"
                  value={authForm.email}
                  onChange={e => setAuthForm({ ...authForm, email: e.target.value })}
                  autoComplete="email"
                />
              </label>
              <label>
                Password
                <input
                  required
                  minLength={auth === 'register' ? 8 : undefined}
                  type="password"
                  value={authForm.password}
                  onChange={e => setAuthForm({ ...authForm, password: e.target.value })}
                  autoComplete={auth === 'login' ? 'current-password' : 'new-password'}
                />
              </label>
              <button disabled={authBusy} className="button-primary wide">
                {authBusy ? 'Please wait…' : auth === 'login' ? 'Sign in' : 'Create account'} <span>↗</span>
              </button>
            </form>
            <button className="switch-auth" onClick={() => setAuth(auth === 'login' ? 'register' : 'login')}>
              {auth === 'login' ? 'New to SeatFlow? Create an account' : 'Already have an account? Sign in'}
            </button>
          </section>
        </div>
      )}
    </div>
  )
}

export default App
