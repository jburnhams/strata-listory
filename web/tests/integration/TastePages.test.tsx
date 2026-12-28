import { expect, it, vi } from 'vitest'
import { toast } from 'strata-react'
import { http, HttpResponse } from 'msw'
import TickOffPage from '../../src/components/TickOffPage'
import DiscoverPage from '../../src/components/DiscoverPage'
import ToGetPage from '../../src/components/ToGetPage'
import type { TasteMark } from '../../src/api'
import { setup, screen, waitFor } from '../utils/render'
import { server } from '../utils/server'

const book = { id: 1, asin: 'B0AAAAAAA1', region: 'uk', title: 'Salt Roads', title_key: 'salt roads', author_key: 'mara quill', authors: ['Mara Quill'], series: 'Tides', series_pos: '2', rating: 4.5, ratings: 900, theme: 'Crime' }
const suggested = { ...book, score: 1.2, start_with: 'Glass Orchard', because: [{ seed: 'The Orchard', routes: ['also', 'alike'] }] }

function serve() {
  let marks: TasteMark[] = []
  const posted: unknown[] = []
  server.use(
    http.get('/api/recommend/marks', () => HttpResponse.json(marks)),
    http.post('/api/recommend/marks', async ({ request }) => {
      const body = await request.json() as TasteMark & { on: boolean }
      posted.push(body)
      marks = body.on ? [...marks, { ...body, id: posted.length }] : marks.filter(m => m.mark !== body.mark)
      return HttpResponse.json(marks)
    }),
    http.get('/api/recommend/suggestions', () => HttpResponse.json({ books: [suggested], seeds: 1 })),
    http.get('/api/recommend/to-get/authors', () => HttpResponse.json([{ author_key: 'mara quill', name: 'Mara Quill', books: [book] }])),
    http.get('/api/recommend/to-get', () => HttpResponse.json(marks.some(m => m.mark === 'want') ? [book] : [])),
    http.get('/api/recommend/shelf', () => HttpResponse.json({ books: [book], total: 1 })),
    http.get('/api/recommend/author', () => HttpResponse.json([book])),
    http.get('/api/recommend/missed', () => HttpResponse.json([{ author_key: 'mara quill', name: 'Mara Quill', total: 1, books: [book] }])),
    http.get('/api/recommend/search', () => HttpResponse.json({ books: [], authors: [{ author_key: 'mara quill', name: 'Mara Quill' }] })),
  )
  return posted
}

it('discovers new authors with why and where to start, grouped by theme, and records a verdict', async () => {
  const posted = serve()
  const { user } = setup(<DiscoverPage />)
  expect(await screen.findByText(/readers who liked it liked this, similar description/)).toBeInTheDocument()
  expect(screen.getByText('Start with Glass Orchard')).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'Crime' })).toBeInTheDocument()
  await user.click(screen.getByRole('checkbox', { name: 'Group by theme' }))
  await waitFor(() => expect(screen.getByRole('button', { name: 'Like: Salt Roads' })).toBeEnabled())
  await user.click(screen.getByRole('button', { name: 'Like: Salt Roads' }))
  await waitFor(() => expect(screen.getByRole('button', { name: 'Like: Salt Roads' })).toHaveAttribute('aria-pressed', 'true'))
  expect(posted).toEqual([expect.objectContaining({ mark: 'like', on: true, title_key: 'salt roads' })])
})

it('asks first about the books probably read', async () => {
  serve()
  setup(<TickOffPage />)
  expect(await screen.findByRole('checkbox', { name: 'Salt Roads (Tides #2) by Mara Quill' })).toBeInTheDocument()
})

it('finds an author to favourite and lists it in the history, where it can be removed', async () => {
  const posted = serve()
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=find' })
  await user.type(await screen.findByLabelText('Find a book or author'), 'quill')
  const star = await screen.findByRole('button', { name: 'Favourite author: Mara Quill' })
  await waitFor(() => expect(star).toBeEnabled())
  await user.click(star)
  await waitFor(() => expect(posted).toHaveLength(1))
  await user.click(screen.getByRole('tab', { name: 'History' }))
  await user.click(await screen.findByRole('button', { name: 'Remove Mara Quill' }))
  await waitFor(() => expect(screen.getByText('No history yet')).toBeInTheDocument())
})

it('offers the shelf for rating', async () => {
  serve()
  setup(<TickOffPage />, { route: '/tick-off?tab=shelf' })
  expect(await screen.findByText(/1 book in your library with no rating/)).toBeInTheDocument()
})

it('stars an author and ticks off their books in a few clicks', async () => {
  const posted = serve()
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=find' })
  await user.type(await screen.findByLabelText('Find a book or author'), 'quill')
  await user.click(await screen.findByRole('button', { name: 'Tick off books by Mara Quill' }))
  const box = await screen.findByRole('checkbox', { name: 'Salt Roads (Tides #2)' })
  await waitFor(() => expect(box).toBeEnabled())
  await user.click(box)
  await waitFor(() => expect(screen.getByRole('checkbox', { name: 'Salt Roads (Tides #2)' })).toBeChecked())
  expect(posted).toEqual([expect.objectContaining({ mark: 'read', on: true })])
})

it('lists what is missed by the authors already known', async () => {
  serve()
  setup(<TickOffPage />, { route: '/tick-off?tab=missed' })
  expect(await screen.findByText('1 book not ticked')).toBeInTheDocument()
})

it('unticks a book, and takes a like and a dislike from the list', async () => {
  const posted = serve()
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=missed' })
  const tick = await screen.findByRole('checkbox', { name: 'Salt Roads (Tides #2)' })
  await waitFor(() => expect(tick).toBeEnabled())
  await user.click(tick)
  await waitFor(() => expect(tick).toBeChecked())
  await user.click(tick)
  await waitFor(() => expect(tick).not.toBeChecked())
  await user.click(screen.getByRole('button', { name: 'Dislike: Salt Roads' }))
  await waitFor(() => expect(tick).toBeChecked())
  expect(posted).toHaveLength(3)
})

it('says what to do when there is nothing yet', async () => {
  serve()
  server.use(
    http.get('/api/recommend/suggestions', () => HttpResponse.json({ books: [], seeds: 0 })),
    http.post('/api/recommend/marks', () => HttpResponse.json({ detail: 'the database is away' }, { status: 503 })),
  )
  const { user } = setup(<DiscoverPage />)
  expect(await screen.findByText('Nothing to suggest yet')).toBeInTheDocument()
  setup(<TickOffPage />, { route: '/tick-off?tab=shelf' })
  const show = vi.spyOn(toast, 'show')
  const like = await screen.findByRole('button', { name: 'Like: Salt Roads' })
  await waitFor(() => expect(like).toBeEnabled())
  await user.click(like)
  await waitFor(() => expect(show).toHaveBeenCalledWith(expect.objectContaining({ tone: 'warning' })))
  expect(like).toHaveAttribute('aria-pressed', 'false')
})

it('lists books with no series, rating or theme plainly', async () => {
  serve()
  const bare = { ...suggested, series: '', series_pos: '', rating: 0, theme: '', start_with: '', because: [{ seed: 'Lune', routes: ['other'] }], region: 'us' }
  server.use(http.get('/api/recommend/suggestions', () => HttpResponse.json({ books: [bare], seeds: 2 })))
  setup(<DiscoverPage />)
  expect(await screen.findByRole('heading', { name: 'Other' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Salt Roads' })).toHaveAttribute('href', 'https://www.audible.com/pd/B0AAAAAAA1')
})

it('adds a known author\'s book to the list to get, and takes it off again', async () => {
  const posted = serve()
  const { user } = setup(<ToGetPage />, { route: '/to-get?tab=authors' })
  const add = await screen.findByRole('button', { name: 'To get: Salt Roads' })
  await waitFor(() => expect(add).toBeEnabled())
  await user.click(add)
  await waitFor(() => expect(add).toHaveAttribute('aria-pressed', 'true'))
  await user.click(screen.getByRole('tab', { name: 'My list' }))
  expect(await screen.findByText('1 book to get')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'To get: Salt Roads' }))
  expect(await screen.findByText('Nothing on the list')).toBeInTheDocument()
  expect(posted).toHaveLength(2)
})

it('moves a book from Discover to the list to get', async () => {
  serve()
  let wanted = false
  server.use(
    http.get('/api/recommend/suggestions', () => HttpResponse.json({ books: wanted ? [] : [suggested], seeds: 1 })),
    http.post('/api/recommend/marks', async ({ request }) => {
      wanted = true
      return HttpResponse.json([{ ...(await request.json() as object), id: 1 }])
    }),
  )
  const { user } = setup(<DiscoverPage />)
  const add = await screen.findByRole('button', { name: 'To get: Salt Roads' })
  await waitFor(() => expect(add).toBeEnabled())
  await user.click(add)
  expect(await screen.findByText('Nothing to suggest yet')).toBeInTheDocument()
})

it('takes a book turned down off the list to tick', async () => {
  const posted = serve()
  const { user } = setup(<TickOffPage />)
  const no = await screen.findByRole('button', { name: 'Not interested: Salt Roads' })
  await waitFor(() => expect(no).toBeEnabled())
  await user.click(no)
  await waitFor(() => expect(screen.queryByRole('checkbox', { name: /Salt Roads/ })).not.toBeInTheDocument())
  expect(posted).toEqual([expect.objectContaining({ mark: 'not_interested', on: true })])
})
