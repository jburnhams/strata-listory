// What the Tick off and Discover pages share: the marks, the buttons that change them and a book's card.
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { Button, DataView, Skeleton, Status, format, toast, useLoad } from 'strata-react'
import { recommendApi, withBase, type RecBook, type Suggested, type TasteMark, type TasteMarkName, type TasteTarget } from '../api'
import { hours } from './ListensPage'
import { Card } from './ui'

export const VERDICTS: [TasteMarkName, string][] = [['read', 'Read'], ['like', 'Like'], ['okay', 'Okay'], ['dislike', 'Dislike'], ['want', 'To get'], ['not_interested', 'Not interested']]
export const LABEL: Record<TasteMarkName, string> = { favourite: 'Favourite', read: 'Read', like: 'Liked', okay: 'Okay', dislike: 'Disliked', want: 'To get', not_interested: 'Not interested', potential: 'Potential' }
export const UNREAD_MARKS: ReadonlySet<TasteMarkName> = new Set(['want', 'not_interested', 'potential'])
const ROUTE: Record<string, string> = { also: 'readers who liked it liked this', audible: 'Audible listeners also chose this', alike: 'similar description', author: 'readers of that author like this one' }
const fileDuration = (s: number | null) => s == null ? '' : s >= 60 ? hours(Math.round(s / 60)) : `${Math.round(s)}s`

export const bookTarget = (b: RecBook): TasteTarget => ({ subject: 'book', title_key: b.title_key, author_key: b.author_key, title: b.title, author: b.authors[0] ?? '', asin: b.asin })
export const authorTarget = (author_key: string, name: string): TasteTarget => ({ subject: 'author', title_key: '', author_key, title: '', author: name, asin: '' })
export const same = (m: TasteMark, t: TasteTarget) => m.subject === t.subject && m.title_key === t.title_key && m.author_key === t.author_key
export const storeLink = (b: { asin: string; region: string }) => `https://www.audible.${b.region === 'us' ? 'com' : 'co.uk'}/pd/${b.asin}`

const useMarksLoad = () => useLoad({ queryKey: ['taste', 'marks'], queryFn: recommendApi.marks })
export type Marking = { marks: TasteMark[]; load: ReturnType<typeof useMarksLoad>; mark: (t: TasteTarget, m: TasteMarkName, on: boolean) => void }

// Saves go one at a time: each answers with every mark, so an earlier answer arriving late would undo a later tick.
let saving: Promise<unknown> = Promise.resolve()

export function useMarks(): Marking {
  const qc = useQueryClient()
  const load = useMarksLoad()
  const mark = (t: TasteTarget, m: TasteMarkName, on: boolean) => {
    saving = saving.then(() => {
      // a removal names the row on screen, so it cannot take away a newer one made elsewhere
      const seen = on ? undefined : qc.getQueryData<TasteMark[]>(['taste', 'marks'])?.find(x => x.mark === m && same(x, t))?.id
      return recommendApi.mark(t, m, on, seen).then(marks => qc.setQueryData(['taste', 'marks'], marks), e => toast.show({ tone: 'warning', title: e instanceof Error ? e.message : String(e) }))
    })
  }
  return { marks: load.status === 'ready' ? load.data : [], load, mark }
}

/** Lists for ticking or choosing drop a book once it is turned down; History is where to take that back. */
export const wanted = (marks: TasteMark[]) => (b: RecBook) => !marks.some(m => m.mark === 'not_interested' && same(m, bookTarget(b)))

export function Toggle({ target, name, label, marks, load, mark }: { target: TasteTarget; name: TasteMarkName; label: string } & Marking) {
  const on = marks.some(m => m.mark === name && same(m, target))
  return <Button size="sm" variant={on ? 'default' : 'outline'} disabled={load.status !== 'ready'} aria-pressed={on} aria-label={`${label}: ${target.title || target.author}`} onClick={() => mark(target, name, !on)}>{label}</Button>
}

function BookReviewsSection({ target }: { target: TasteTarget }) {
  const [revealedSpoilers, setRevealedSpoilers] = useState<Record<number, boolean>>({})
  const load = useLoad({
    queryKey: ['taste', 'book-reviews', target.title_key, target.author_key, target.asin],
    queryFn: () => recommendApi.reviews(target.title_key, target.author_key, target.asin),
  })
  return (
    <div className="space-y-2 border-t border-border pt-2">
      <DataView
        state={load}
        isEmpty={d => d.reviews.length === 0}
        skeleton={<Skeleton className="h-16 w-full" />}
        empty={<p className="type-caption text-muted-foreground">No reviews found.</p>}
      >
        {d => (
          <>
            <h3 className="type-label text-muted-foreground">Reviews ({d.reviews.length})</h3>
            <ul className="space-y-2.5">
              {d.reviews.map((rev, i) => (
                <li key={`${rev.source}-${i}`} className="rounded-control border border-border/60 bg-muted/15 p-2.5 type-body-sm">
                  <div className="mb-1 flex flex-wrap items-baseline gap-2 type-caption text-muted-foreground">
                    <span className="font-medium text-foreground">{rev.user}</span>
                    {rev.rating != null && <span>{rev.rating}★</span>}
                    {rev.date && <span>{rev.date}</span>}
                    {rev.likes > 0 && <span>{rev.likes} likes</span>}
                    <span>· {rev.url ? <a href={rev.url} target="_blank" rel="noreferrer" className="underline">{rev.label}</a> : rev.label}</span>
                  </div>
                  {rev.title && <p className="mb-1 font-medium">{rev.title}</p>}
                  {rev.spoilers && !revealedSpoilers[i] ? (
                    <button
                      type="button"
                      onClick={() => setRevealedSpoilers(s => ({ ...s, [i]: true }))}
                      className="type-caption underline text-muted-foreground"
                    >
                      Contains spoilers — show review
                    </button>
                  ) : (
                    <p className="whitespace-pre-line">{rev.text.length > 700 ? `${rev.text.slice(0, 700)}…` : rev.text}</p>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
      </DataView>
    </div>
  )
}

export function BookDetailsPanel({ target, showReviews = false }: { target: TasteTarget; showReviews?: boolean }) {
  const load = useLoad({
    queryKey: ['taste', 'book', target.title_key, target.author_key, target.asin],
    queryFn: () => recommendApi.book(target.title_key, target.author_key, target.asin),
  })
  return (
    <div className="mt-2 rounded-control border border-border bg-card p-3">
      <DataView state={load} isEmpty={() => false} skeleton={<Skeleton className="h-24 w-full" />} empty={null}>
        {d => (
          <div className="space-y-3">
            <div className="flex flex-wrap gap-3 sm:flex-nowrap">
              {d.cover_url && (
                <img
                  src={d.cover_url.startsWith('/') ? withBase(d.cover_url) : d.cover_url}
                  alt={`Cover of ${d.title}`}
                  className="h-28 w-28 shrink-0 rounded-control object-cover"
                />
              )}
              <div className="min-w-0 flex-1 space-y-1.5">
                {d.subtitle && <p className="type-body-sm text-muted-foreground">{d.subtitle}</p>}
                <p className="type-caption text-muted-foreground">
                  {[
                    d.authors.join(', '),
                    d.narrators.length ? `Narrated by ${d.narrators.join(', ')}` : '',
                    d.series ? `${d.series}${d.series_pos ? ` #${d.series_pos}` : ''}` : '',
                    d.release_date ? d.release_date.slice(0, 4) : '',
                    d.publisher,
                    d.runtime_minutes ? hours(d.runtime_minutes) : '',
                    d.rating ? `${d.rating.toFixed(1)}★ (${d.ratings.toLocaleString()})` : '',
                    d.theme,
                  ].filter(Boolean).join(' · ')}
                  {d.asin && (
                    <>
                      {' · '}
                      <a className="underline" href={storeLink(d)} target="_blank" rel="noreferrer">Audible</a>
                    </>
                  )}
                </p>
                {d.synopsis
                  ? <p className="whitespace-pre-line type-body-sm">{d.synopsis}</p>
                  : <p className="type-caption text-muted-foreground">No synopsis available.</p>}
              </div>
            </div>
            {d.copies.length > 0 && (
              <div className="space-y-2 border-t border-border pt-2">
                <h3 className="type-label text-muted-foreground">{d.copies.length > 1 ? 'Your audio copies' : 'Your audio copy'}</h3>
                {d.copies.map(c => (
                  <div key={c.listen_id} className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2 type-body-sm">
                      <Link className="underline" to={`/listens/${c.listen_id}`}>{c.label}</Link>
                      <Status tone="info">{c.status}</Status>
                      <span className="text-muted-foreground">
                        {[hours(c.minutes), format.count(c.file_count, 'file'), format.bytes(c.total_bytes)].filter(Boolean).join(' · ')}
                      </span>
                    </div>
                    {c.folder && (
                      <p className="type-caption text-muted-foreground break-all">
                        {c.group_id != null ? <Link className="underline" to={`/files?group=${c.group_id}`}>{c.folder}</Link> : c.folder}
                      </p>
                    )}
                    {c.files.length > 0 && (
                      <ul className="max-h-48 space-y-0.5 overflow-y-auto type-caption text-muted-foreground">
                        {c.files.map((f, idx) => (
                          <li key={`${c.listen_id}-${idx}`} className="break-all">
                            {[f.name, fileDuration(f.duration_s), format.bytes(f.bytes), f.codec].filter(Boolean).join(' · ')}
                          </li>
                        ))}
                      </ul>
                    )}
                    {c.files_truncated && (
                      <p className="type-caption text-muted-foreground">Showing first {c.files.length} of {c.file_count} files</p>
                    )}
                  </div>
                ))}
              </div>
            )}
            {showReviews && <BookReviewsSection target={target} />}
          </div>
        )}
      </DataView>
    </div>
  )
}

export function BookCard({ book, marking, expandable = false, showReviews = false }: { book: RecBook | Suggested; marking: Marking; expandable?: boolean; showReviews?: boolean }) {
  const [open, setOpen] = useState(false)
  const [showStartWith, setShowStartWith] = useState(false)
  const target = bookTarget(book)
  const s = 'because' in book ? book : null
  return (
    <>
      <Card>
        <p>
          {expandable
            ? <button type="button" aria-expanded={open} onClick={() => setOpen(o => !o)} className="text-left underline">{book.title}</button>
            : <a className="underline" href={storeLink(book)} target="_blank" rel="noreferrer">{book.title}</a>}{' '}
          <span className="text-muted-foreground">by {book.authors.join(', ')}</span>
        </p>
        <p className="type-caption text-muted-foreground">{[book.series && `${book.series}${book.series_pos ? ` #${book.series_pos}` : ''}`, book.rating ? `${book.rating.toFixed(1)} from ${format.count(book.ratings, 'rating')}` : '', book.theme].filter(Boolean).join(' · ')}</p>
        {s?.start_with && (
          <p className="type-body-sm">
            {s.start_with_book ? (
              <button
                type="button"
                aria-expanded={showStartWith}
                onClick={() => setShowStartWith(v => !v)}
                className="cursor-pointer text-left underline-offset-2 hover:underline"
              >
                <Status tone="info">{`Start with ${s.start_with}`}</Status>
              </button>
            ) : (
              <Status tone="info">{`Start with ${s.start_with}`}</Status>
            )}
          </p>
        )}
        {s && s.because.length > 0 && <p className="type-body-sm">{s.because.map(b => `${b.seed}: ${b.routes.map(r => ROUTE[r] ?? r).join(', ')}`).join('. ')}</p>}
        <div className="mt-2 flex flex-wrap gap-1">
          {VERDICTS.map(([name, label]) => <Toggle key={name} target={target} name={name} label={label} {...marking} />)}
          <Toggle target={target} name="favourite" label="Favourite" {...marking} />
          <Toggle target={authorTarget(book.author_key, book.authors[0] ?? '')} name="favourite" label="Favourite author" {...marking} />
        </div>
        {expandable && open && <BookDetailsPanel target={target} showReviews={showReviews} />}
      </Card>
      {showStartWith && s?.start_with_book && (
        <div className="ml-4 border-l-2 border-border pl-3">
          <BookCard book={s.start_with_book} marking={marking} expandable={expandable} showReviews={showReviews} />
        </div>
      )}
    </>
  )
}

export const skeleton = <div className="space-y-3">{[0, 1, 2].map(i => <Skeleton key={i} className="h-20 w-full" />)}</div>

