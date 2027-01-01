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
const firstBook = { id: 2, asin: 'B0AAAAAAA2', region: 'uk', title: 'Glass Orchard', title_key: 'glass orchard', author_key: 'mara quill', authors: ['Mara Quill'], series: 'Tides', series_pos: '1', rating: 4.7, ratings: 1200, theme: 'Crime' }
const suggested = { ...book, score: 1.2, start_with: 'Glass Orchard', start_with_book: firstBook, because: [{ seed: 'The Orchard', routes: ['also', 'alike'] }] }
const ownedDetail = {
  title: 'Salt Roads', subtitle: 'Book Two', authors: ['Mara Quill'], narrators: ['Ada Penn'], series: 'Tides', series_pos: '2',
  release_date: '2022-05-01', publisher: 'Tide Press', runtime_minutes: 620, rating: 4.5, ratings: 900, theme: 'Crime',
  asin: 'B0AAAAAAA1', region: 'uk', cover_url: '/api/files/sig1/covers/thumbs/abc-480.jpg',
  synopsis: 'A gripping mystery on the salt flats.', synopsis_source: 'Audible',
  copies: [{
    listen_id: 42, label: 'Salt Roads', status: 'identified', minutes: 615, duration_seconds: 36900, total_bytes: 250_000_000,
    file_count: 2, group_id: 7, folder: '/audio/Mara Quill/Salt Roads', files_truncated: true,
    files: [
      { name: '01 - Intro.mp3', path: '/audio/Mara Quill/Salt Roads/01 - Intro.mp3', bytes: 1_500_000, duration_s: 45, codec: 'mp3' },
      { name: '02 - Chapter 1.mp3', path: '/audio/Mara Quill/Salt Roads/02 - Chapter 1.mp3', bytes: 248_500_000, duration_s: 36855, codec: 'mp3' },
    ],
  }],
}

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
    http.get('/api/recommend/potential', () => HttpResponse.json([book])),
    http.get('/api/recommend/want', () => HttpResponse.json([book])),
    http.get('/api/recommend/book/reviews', () => HttpResponse.json({ reviews: [] })),
    http.get('/api/recommend/book', () => HttpResponse.json(ownedDetail)),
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
  server.use(
    http.get('/api/recommend/suggestions', () => HttpResponse.json({ books: [bare], seeds: 2 })),
    http.get('/api/recommend/book', () => HttpResponse.json({ ...ownedDetail, region: 'us', copies: [] })),
  )
  const { user } = setup(<DiscoverPage />)
  expect(await screen.findByRole('heading', { name: 'Other' })).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Salt Roads' }))
  expect(await screen.findByRole('link', { name: 'Audible' })).toHaveAttribute('href', 'https://www.audible.com/pd/B0AAAAAAA1')
  expect(await screen.findByText('No reviews found.')).toBeInTheDocument()
})

it('expands book details with community reviews, spoiler reveal, and truncation on Discover', async () => {
  serve()
  const longText = 'A'.repeat(720)
  server.use(
    http.get('/api/recommend/book/reviews', () => HttpResponse.json({
      reviews: [
        { source: 'hardcover', label: 'Hardcover', user: 'MrH', rating: 4.5, title: 'Loved it', text: longText, spoilers: false, likes: 12, date: '2025-02-01', url: 'https://hardcover.app/books/salt' },
        { source: 'audible', label: 'Audible', user: 'Listener', rating: null, title: '', text: 'Secret ending revealed!', spoilers: true, likes: 0, date: '', url: '' },
      ],
    })),
  )
  const { user } = setup(<DiscoverPage />)
  await user.click(await screen.findByRole('button', { name: 'Salt Roads' }))
  expect(await screen.findByText('A gripping mystery on the salt flats.')).toBeInTheDocument()
  expect(await screen.findByText('Reviews (2)')).toBeInTheDocument()
  expect(screen.getByText('MrH')).toBeInTheDocument()
  expect(screen.getByText('Loved it')).toBeInTheDocument()
  expect(screen.getByText('12 likes')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Hardcover' })).toHaveAttribute('href', 'https://hardcover.app/books/salt')
  expect(screen.getByText(`${'A'.repeat(700)}…`)).toBeInTheDocument()
  expect(screen.queryByText('Secret ending revealed!')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Contains spoilers — show review' }))
  expect(screen.getByText('Secret ending revealed!')).toBeInTheDocument()
})

it('opens the first-in-series book card under Start with X with buttons and expandable details, and keeps plain label when no book card is present', async () => {
  const posted = serve()
  server.use(
    http.get('/api/recommend/book', ({ request }) => {
      const u = new URL(request.url)
      return HttpResponse.json({
        ...ownedDetail,
        title: u.searchParams.get('title_key') === 'glass orchard' ? 'Glass Orchard' : 'Salt Roads',
        synopsis: u.searchParams.get('title_key') === 'glass orchard' ? 'The first book in Tides.' : 'Book two synopsis.',
        copies: [],
      })
    }),
  )
  const { user } = setup(<DiscoverPage />)
  const startBtn = await screen.findByRole('button', { name: 'Start with Glass Orchard' })
  await user.click(startBtn)
  expect(startBtn).toHaveAttribute('aria-expanded', 'true')
  const toGetFirst = await screen.findByRole('button', { name: 'To get: Glass Orchard' })
  await waitFor(() => expect(toGetFirst).toBeEnabled())
  await user.click(screen.getByRole('button', { name: 'Glass Orchard' }))
  expect(await screen.findByText('The first book in Tides.')).toBeInTheDocument()
  await user.click(toGetFirst)
  await waitFor(() => expect(posted).toEqual([expect.objectContaining({ title_key: 'glass orchard', mark: 'want', on: true })]))
  await user.click(startBtn)
  expect(screen.queryByRole('button', { name: 'To get: Glass Orchard' })).not.toBeInTheDocument()

  server.use(
    http.get('/api/recommend/suggestions', () => HttpResponse.json({ books: [{ ...suggested, start_with_book: null }], seeds: 1 })),
  )
  setup(<DiscoverPage />)
  expect(await screen.findByText('Start with Glass Orchard')).toBeInTheDocument()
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

it('shows potential books unchecked, does not count them as read, and shows them in History', async () => {
  const posted = serve()
  server.use(
    http.get('/api/recommend/marks', () => HttpResponse.json([
      { id: 1, subject: 'book', title_key: 'salt roads', author_key: 'mara quill', mark: 'potential', title: 'Salt Roads', author: 'Mara Quill', asin: 'B0AAAAAAA1' },
    ])),
  )
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=potential' })
  const box = await screen.findByRole('checkbox', { name: 'Salt Roads (Tides #2) by Mara Quill' })
  expect(box).not.toBeChecked()
  expect(screen.queryByText(/mark so far/)).not.toBeInTheDocument()
  await user.click(box)
  await waitFor(() => expect(posted).toEqual([expect.objectContaining({ mark: 'read', on: true })]))
  await user.click(screen.getByRole('tab', { name: 'History' }))
  expect(await screen.findByText('Potential')).toBeInTheDocument()
})

it('shows empty state on Potential tab when books are turned down', async () => {
  serve()
  server.use(
    http.get('/api/recommend/marks', () => HttpResponse.json([
      { id: 1, subject: 'book', title_key: 'salt roads', author_key: 'mara quill', mark: 'not_interested', title: 'Salt Roads', author: 'Mara Quill', asin: 'B0AAAAAAA1' },
    ])),
  )
  setup(<TickOffPage />, { route: '/tick-off?tab=potential' })
  expect(await screen.findByText('No potential books')).toBeInTheDocument()
})

it('omits " by " when an unindexed book has no author', async () => {
  serve()
  server.use(
    http.get('/api/recommend/potential', () => HttpResponse.json([
      { ...book, id: -99, title: 'Unindexed Title', title_key: 'unindexed title', author_key: 'unknown', authors: [], series: '', series_pos: '' },
    ])),
  )
  setup(<TickOffPage />, { route: '/tick-off?tab=potential' })
  expect(await screen.findByRole('checkbox', { name: 'Unindexed Title' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Unindexed Title' })).toBeInTheDocument()
})

it('expands book details with local cover, synopsis, and audio copy metadata in Probably read and Potential', async () => {
  serve()
  const { user } = setup(<TickOffPage />)
  const titleBtn = await screen.findByRole('button', { name: 'Salt Roads (Tides #2) by Mara Quill' })
  await user.click(titleBtn)
  expect(await screen.findByText('A gripping mystery on the salt flats.')).toBeInTheDocument()
  expect(screen.getByRole('img', { name: 'Cover of Salt Roads' })).toHaveAttribute('src', expect.stringContaining('/api/files/sig1/covers/thumbs/abc-480.jpg'))
  expect(screen.getByText('Book Two')).toBeInTheDocument()
  expect(screen.getByText(/Narrated by Ada Penn/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Audible' })).toHaveAttribute('href', 'https://www.audible.co.uk/pd/B0AAAAAAA1')
  expect(screen.getByText('Your audio copy')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '/audio/Mara Quill/Salt Roads' })).toHaveAttribute('href', '/files?group=7')
  expect(screen.getByText(/01 - Intro\.mp3 · 45s/)).toBeInTheDocument()
  expect(screen.getByText('Showing first 2 of 2 files')).toBeInTheDocument()
  await user.click(titleBtn)
  expect(screen.queryByText('A gripping mystery on the salt flats.')).not.toBeInTheDocument()
})

it('expands book details in My shelf, Find, and History, including unowned external-cover books', async () => {
  serve()
  server.use(
    http.get('/api/recommend/marks', () => HttpResponse.json([
      { id: 1, subject: 'book', title_key: 'salt roads', author_key: 'mara quill', mark: 'potential', title: 'Salt Roads', author: 'Mara Quill', asin: 'B0AAAAAAA1' },
    ])),
    http.get('/api/recommend/search', () => HttpResponse.json({ books: [book], authors: [] })),
    http.get('/api/recommend/book', () => HttpResponse.json({
      title: 'Salt Roads', subtitle: '', authors: ['Mara Quill'], narrators: [], series: '', series_pos: '',
      release_date: '', publisher: '', runtime_minutes: null, rating: 0, ratings: 0, theme: '',
      asin: '', region: 'us', cover_url: 'https://m.media-amazon.com/images/I/cover.jpg',
      synopsis: '', synopsis_source: '', copies: [],
    })),
  )
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=shelf' })
  await user.click(await screen.findByRole('button', { name: 'Salt Roads' }))
  expect(await screen.findByText('No synopsis available.')).toBeInTheDocument()
  expect(screen.getByRole('img', { name: 'Cover of Salt Roads' })).toHaveAttribute('src', 'https://m.media-amazon.com/images/I/cover.jpg')
  expect(screen.queryByText(/Your audio cop/)).not.toBeInTheDocument()

  await user.click(screen.getByRole('tab', { name: 'Find' }))
  await user.type(await screen.findByLabelText('Find a book or author'), 'salt')
  await user.click(await screen.findByRole('button', { name: 'Salt Roads' }))
  expect(await screen.findByText('No synopsis available.')).toBeInTheDocument()

  await user.click(screen.getByRole('tab', { name: 'History' }))
  await user.click(await screen.findByRole('button', { name: 'Salt Roads' }))
  expect(await screen.findByText('No synopsis available.')).toBeInTheDocument()
})

it('renders multiple audio copies without group links when group_id is null', async () => {
  serve()
  server.use(
    http.get('/api/recommend/book', () => HttpResponse.json({
      ...ownedDetail,
      copies: [
        { ...ownedDetail.copies[0], listen_id: 10, label: 'Copy A', group_id: null, files_truncated: false, files: [] },
        { ...ownedDetail.copies[0], listen_id: 11, label: 'Copy B', group_id: null, folder: '', files_truncated: false, files: [] },
      ],
    })),
  )
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=potential' })
  await user.click(await screen.findByRole('button', { name: 'Salt Roads (Tides #2) by Mara Quill' }))
  expect(await screen.findByText('Your audio copies')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Copy A' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Copy B' })).toBeInTheDocument()
})

it('toggles Want on non-Want Tick off lists alongside Like, Dislike, and Not interested', async () => {
  const posted = serve()
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=potential' })
  const wantBtn = await screen.findByRole('button', { name: 'Want: Salt Roads' })
  await waitFor(() => expect(wantBtn).toBeEnabled())
  expect(screen.getByRole('button', { name: 'Like: Salt Roads' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Dislike: Salt Roads' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Not interested: Salt Roads' })).toBeInTheDocument()
  await user.click(wantBtn)
  await waitFor(() => expect(wantBtn).toHaveAttribute('aria-pressed', 'true'))
  await user.click(wantBtn)
  await waitFor(() => expect(wantBtn).toHaveAttribute('aria-pressed', 'false'))
  expect(posted).toEqual([
    expect.objectContaining({ mark: 'want', on: true, title_key: 'salt roads' }),
    expect.objectContaining({ mark: 'want', on: false, title_key: 'salt roads' }),
  ])
})

it('shows want books unchecked, ticks them read, expands details, and shows empty state when turned down', async () => {
  const posted = serve()
  server.use(
    http.get('/api/recommend/marks', () => HttpResponse.json([
      { id: 1, subject: 'book', title_key: 'salt roads', author_key: 'mara quill', mark: 'want', title: 'Salt Roads', author: 'Mara Quill', asin: 'B0AAAAAAA1' },
    ])),
  )
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=want' })
  const box = await screen.findByRole('checkbox', { name: 'Salt Roads (Tides #2) by Mara Quill' })
  expect(box).not.toBeChecked()
  const unwantBtn = screen.getByRole('button', { name: 'Unwant: Salt Roads' })
  expect(unwantBtn).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Want: Salt Roads' })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Salt Roads (Tides #2) by Mara Quill' }))
  expect(await screen.findByText('A gripping mystery on the salt flats.')).toBeInTheDocument()
  await user.click(box)
  await waitFor(() => expect(posted).toEqual([expect.objectContaining({ mark: 'read', on: true })]))
  expect(box).toBeInTheDocument()
  expect(unwantBtn).toBeDisabled()

  await user.click(screen.getByRole('button', { name: 'Not interested: Salt Roads' }))
  expect(await screen.findByText('No want books')).toBeInTheDocument()
})

it('removes a book from the Want tab via Unwant', async () => {
  const posted = serve()
  server.use(
    http.get('/api/recommend/marks', () => HttpResponse.json([
      { id: 1, subject: 'book', title_key: 'salt roads', author_key: 'mara quill', mark: 'want', title: 'Salt Roads', author: 'Mara Quill', asin: 'B0AAAAAAA1' },
    ])),
  )
  const { user } = setup(<TickOffPage />, { route: '/tick-off?tab=want' })
  const unwantBtn = await screen.findByRole('button', { name: 'Unwant: Salt Roads' })
  await waitFor(() => expect(unwantBtn).toBeEnabled())
  await user.click(unwantBtn)
  expect(await screen.findByText('No want books')).toBeInTheDocument()
  expect(posted).toEqual([expect.objectContaining({ mark: 'want', on: false, title_key: 'salt roads' })])
})
