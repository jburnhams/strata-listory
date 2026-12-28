// The one question: "What should I listen to next?" The finding: how many books and authors the suggestions start from.
// Suggestions lead; rating the shelf and searching for favourites are the two ways to teach it, so they are tabs on the same page.
import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Button, Checkbox, DataView, EmptyState, Field, Input, PageHeader, Skeleton, Status, Tabs, format, toast, useLoad } from 'strata-react'
import { recommendApi, type RecBook, type Suggested, type TasteMark, type TasteMarkName, type TasteTarget } from '../api'
import { Card } from './ui'

const VERDICTS: [TasteMarkName, string][] = [['read', 'Read'], ['like', 'Like'], ['okay', 'Okay'], ['dislike', 'Dislike'], ['want', 'Want to read'], ['not_interested', 'Not interested']]
const LABEL: Record<TasteMarkName, string> = { favourite: 'Favourite', read: 'Read', like: 'Liked', okay: 'Okay', dislike: 'Disliked', want: 'Want to read', not_interested: 'Not interested' }
const ROUTE: Record<string, string> = { also: 'readers who liked it liked this', audible: 'Audible listeners also chose this', alike: 'similar description', author: 'readers of that author like this one' }

export const bookTarget = (b: RecBook): TasteTarget => ({ subject: 'book', title_key: b.title_key, author_key: b.author_key, title: b.title, author: b.authors[0] ?? '', asin: b.asin })
const authorTarget = (author_key: string, name: string): TasteTarget => ({ subject: 'author', title_key: '', author_key, title: '', author: name, asin: '' })
const same = (m: TasteMark, t: TasteTarget) => m.subject === t.subject && m.title_key === t.title_key && m.author_key === t.author_key
export const storeLink = (b: RecBook) => `https://www.audible.${b.region === 'us' ? 'com' : 'co.uk'}/pd/${b.asin}`

type Marking = { marks: TasteMark[]; mark: (t: TasteTarget, m: TasteMarkName, on: boolean) => void }

function useMarks(): Marking {
  const qc = useQueryClient()
  const load = useLoad({ queryKey: ['taste', 'marks'], queryFn: recommendApi.marks })
  const mark = (t: TasteTarget, m: TasteMarkName, on: boolean) => {
    recommendApi.mark(t, m, on).then(marks => qc.setQueryData(['taste', 'marks'], marks), e => toast.show({ tone: 'warning', title: e instanceof Error ? e.message : String(e) }))
  }
  return { marks: load.status === 'ready' ? load.data : [], mark }
}

function Toggle({ target, name, label, marks, mark }: { target: TasteTarget; name: TasteMarkName; label: string } & Marking) {
  const on = marks.some(m => m.mark === name && same(m, target))
  return <Button size="sm" variant={on ? 'default' : 'outline'} aria-pressed={on} aria-label={`${label}: ${target.title || target.author}`} onClick={() => mark(target, name, !on)}>{label}</Button>
}

function BookCard({ book, marking }: { book: RecBook | Suggested; marking: Marking }) {
  const target = bookTarget(book)
  const s = 'because' in book ? book : null
  return (
    <Card>
      <p><a className="underline" href={storeLink(book)} target="_blank" rel="noreferrer">{book.title}</a> <span className="text-muted-foreground">by {book.authors.join(', ')}</span></p>
      <p className="type-caption text-muted-foreground">{[book.series && `${book.series}${book.series_pos ? ` #${book.series_pos}` : ''}`, book.rating ? `${book.rating.toFixed(1)} from ${format.count(book.ratings, 'rating')}` : '', book.theme].filter(Boolean).join(' · ')}</p>
      {s?.start_with && <p className="type-body-sm"><Status tone="info">{`Start with ${s.start_with}`}</Status></p>}
      {s && s.because.length > 0 && <p className="type-body-sm">{s.because.map(b => `${b.seed}: ${b.routes.map(r => ROUTE[r] ?? r).join(', ')}`).join('. ')}</p>}
      <div className="mt-2 flex flex-wrap gap-1">
        {VERDICTS.map(([name, label]) => <Toggle key={name} target={target} name={name} label={label} {...marking} />)}
        <Toggle target={target} name="favourite" label="Favourite" {...marking} />
        <Toggle target={authorTarget(book.author_key, book.authors[0] ?? '')} name="favourite" label="Favourite author" {...marking} />
      </div>
    </Card>
  )
}

const skeleton = <div className="space-y-3">{[0, 1, 2].map(i => <Skeleton key={i} className="h-20 w-full" />)}</div>

/** Themes in the order of their best suggestion, each keeping the ranking inside it. */
function byTheme(books: Suggested[]): [string, Suggested[]][] {
  const groups = new Map<string, Suggested[]>()
  for (const b of books) groups.set(b.theme || 'Other', [...(groups.get(b.theme || 'Other') ?? []), b])
  return [...groups]
}

function Suggestions({ marking }: { marking: Marking }) {
  const [newAuthors, setNewAuthors] = useState(true), [grouped, setGrouped] = useState(false)
  // the marks are part of the key: a new mark is a new set of suggestions
  const seeds = marking.marks.map(m => `${m.mark}:${m.title_key}:${m.author_key}`).sort().join('|')
  const load = useLoad({ queryKey: ['taste', 'suggestions', newAuthors, seeds], queryFn: () => recommendApi.suggestions(newAuthors) })
  return (
    <div className="space-y-3">
      <Checkbox label="Only authors I don't already know" checked={newAuthors} onCheckedChange={setNewAuthors} />
      <Checkbox label="Group by theme" checked={grouped} onCheckedChange={setGrouped} />
      <DataView state={load} isEmpty={d => d.books.length === 0} skeleton={skeleton}
        empty={<EmptyState title="Nothing to suggest yet">Star a few authors or tick off books on the Find tab, or rate your shelf.</EmptyState>}>
        {d => grouped
          ? <div className="space-y-4">{byTheme(d.books).map(([theme, books]) => <section key={theme} className="space-y-2"><h2 className="type-title">{theme}</h2>{books.map(b => <BookCard key={b.id} book={b} marking={marking} />)}</section>)}</div>
          : <div className="space-y-2">{d.books.map(b => <BookCard key={b.id} book={b} marking={marking} />)}</div>}
      </DataView>
    </div>
  )
}

function Shelf({ marking }: { marking: Marking }) {
  const load = useLoad({ queryKey: ['taste', 'shelf'], queryFn: recommendApi.shelf })
  return (
    <DataView state={load} isEmpty={d => d.books.length === 0} skeleton={skeleton} empty={<EmptyState title="Every book on your shelf is marked">Find more on the Find and tick off tab.</EmptyState>}>
      {d => <div className="space-y-2"><p className="type-caption text-muted-foreground">{format.count(d.total, 'book')} in your library with no rating. Reload the page for more.</p>{d.books.map(b => <BookCard key={b.id} book={b} marking={marking} />)}</div>}
    </DataView>
  )
}

/** One line a book, for ticking through a list quickly: a tick is "read", the rest only when there is something to say. */
function TickList({ books, marking }: { books: RecBook[]; marking: Marking }) {
  return (
    <ul className="space-y-1">
      {books.map(b => {
        const t = bookTarget(b)
        const verdict = marking.marks.find(m => m.mark !== 'favourite' && same(m, t))?.mark
        return (
          <li key={b.id} className="flex flex-wrap items-center gap-2">
            <Checkbox label={`${b.title}${b.series && b.series_pos ? ` (${b.series} #${b.series_pos})` : ''}`} checked={verdict !== undefined && verdict !== 'want' && verdict !== 'not_interested'} onCheckedChange={on => marking.mark(t, on ? 'read' : verdict ?? 'read', on)} />
            <span className="flex gap-1">
              <Toggle target={t} name="like" label="Like" {...marking} />
              <Toggle target={t} name="dislike" label="Dislike" {...marking} />
            </span>
          </li>
        )
      })}
    </ul>
  )
}

function AuthorBooks({ authorKey, marking }: { authorKey: string; marking: Marking }) {
  const load = useLoad({ queryKey: ['taste', 'author', authorKey], queryFn: () => recommendApi.author(authorKey) })
  return <DataView state={load} isEmpty={d => !d.length} skeleton={skeleton} empty={<EmptyState title="No books found" />}>{d => <TickList books={d} marking={marking} />}</DataView>
}

/** An author found by search: star them, or open their books and tick off what has been read. */
function AuthorRow({ authorKey, name, marking }: { authorKey: string; name: string; marking: Marking }) {
  const [open, setOpen] = useState(false)
  return (
    <Card>
      <div className="flex flex-wrap items-center gap-2">
        <span>{name}</span>
        <Toggle target={authorTarget(authorKey, name)} name="favourite" label="Favourite author" {...marking} />
        <Button size="sm" variant="ghost" aria-expanded={open} aria-label={`Tick off books by ${name}`} onClick={() => setOpen(!open)}>Tick off books</Button>
      </div>
      {open && <div className="mt-2"><AuthorBooks authorKey={authorKey} marking={marking} /></div>}
    </Card>
  )
}

function Missed({ marking }: { marking: Marking }) {
  // fetched when the tab opens and left alone while ticking, so rows do not jump away under the pointer
  const load = useLoad({ queryKey: ['taste', 'missed'], queryFn: recommendApi.missed, staleTime: 0, gcTime: 0 })
  return (
    <DataView state={load} isEmpty={d => !d.length} skeleton={skeleton} empty={<EmptyState title="Nothing missed">Star an author or tick a book on the Find tab.</EmptyState>}>
      {d => <div className="space-y-3">{d.map(a => <Card key={a.author_key}><h2>{a.name} <span className="type-caption text-muted-foreground">{format.count(a.total, 'book')} not ticked</span></h2><TickList books={a.books} marking={marking} /></Card>)}</div>}
    </DataView>
  )
}

function Find({ marking }: { marking: Marking }) {
  const [typed, setTyped] = useState(''), [q, setQ] = useState('')
  useEffect(() => { const t = setTimeout(() => setQ(typed.trim()), 250); return () => clearTimeout(t) }, [typed])
  const load = useLoad({ queryKey: ['taste', 'search', q], queryFn: () => recommendApi.search(q) })
  return (
    <div className="space-y-3">
      <Field label="Find a book or author" hint="Any English audiobook on Audible, not only what you own"><Input type="search" value={typed} onChange={e => setTyped(e.target.value)} placeholder="e.g. john grisham" /></Field>
      {q && <DataView state={load} isEmpty={d => !d.books.length && !d.authors.length} skeleton={skeleton} empty={<EmptyState title="Nothing found">Try fewer words.</EmptyState>}>
        {d => <div className="space-y-2">
          {d.authors.map(a => <AuthorRow key={a.author_key} authorKey={a.author_key} name={a.name} marking={marking} />)}
          {d.books.map(b => <BookCard key={b.id} book={b} marking={marking} />)}
        </div>}
      </DataView>}
    </div>
  )
}

function History({ marking }: { marking: Marking }) {
  if (!marking.marks.length) return <EmptyState title="No history yet">Books and authors you mark are listed here.</EmptyState>
  return (
    <div className="space-y-2">
      {marking.marks.map(m => <Card key={`${m.mark}:${m.title_key}:${m.author_key}`}><div className="flex flex-wrap items-center gap-2"><Status tone="neutral">{LABEL[m.mark]}</Status><span>{m.subject === 'author' ? m.author : `${m.title} by ${m.author}`}</span><Button size="sm" variant="ghost" aria-label={`Remove ${m.title || m.author}`} onClick={() => marking.mark(m, m.mark, false)}>Remove</Button></div></Card>)}
    </div>
  )
}

export default function ForYouPage() {
  const marking = useMarks()
  const liked = marking.marks.filter(m => m.mark === 'favourite' || m.mark === 'like').length
  return (
    <div className="space-y-5">
      <PageHeader title="For you" scope="What to listen to next" finding={liked ? { text: `Suggestions start from ${format.count(liked, 'favourite or liked entry', 'favourites and liked books')}` } : undefined} />
      <Tabs param="tab" label="View" items={[{ value: '', label: 'Suggestions' }, { value: 'find', label: 'Find and tick off' }, { value: 'missed', label: 'Missed' }, { value: 'shelf', label: 'Rate my shelf' }, { value: 'history', label: 'History' }]}>
        {tab => tab === 'shelf' ? <Shelf marking={marking} /> : tab === 'find' ? <Find marking={marking} /> : tab === 'missed' ? <Missed marking={marking} /> : tab === 'history' ? <History marking={marking} /> : <Suggestions marking={marking} />}
      </Tabs>
    </div>
  )
}
