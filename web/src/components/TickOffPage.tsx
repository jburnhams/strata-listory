// The one question: "Which of these have I read?" The finding: how many books and authors are marked so far.
// Quick ticking of the likely ones comes first; this page feeds Discover, which is the one for finding something new.
import { useEffect, useState } from 'react'
import { Button, Checkbox, DataView, EmptyState, Field, Input, PageHeader, Status, Tabs, format, useLoad } from 'strata-react'
import { recommendApi, type RecBook, type TasteMark } from '../api'
import { BookCard, BookDetailsPanel, LABEL, Toggle, UNREAD_MARKS, authorTarget, bookTarget, same, skeleton, useMarks, wanted, type Marking } from './taste'
import { Card } from './ui'

function Probably({ marking }: { marking: Marking }) {
  // fetched when the tab opens and left alone while ticking, so rows do not jump away under the pointer
  const load = useLoad({ queryKey: ['taste', 'probably'], queryFn: () => recommendApi.suggestions('obvious'), staleTime: 0, gcTime: 0 })
  return (
    <DataView state={load} isEmpty={d => !d.books.length} skeleton={skeleton} empty={<EmptyState title="Nothing to tick yet">Star a few authors on the Find tab first.</EmptyState>}>
      {d => <TickList books={d.books} marking={marking} showAuthor />}
    </DataView>
  )
}

function Potential({ marking }: { marking: Marking }) {
  // fetched when the tab opens and left alone while ticking, so rows do not jump away under the pointer
  const load = useLoad({ queryKey: ['taste', 'potential'], queryFn: recommendApi.potential, staleTime: 0, gcTime: 0 })
  return (
    <DataView state={load} isEmpty={d => !d.some(wanted(marking.marks))} skeleton={skeleton} empty={<EmptyState title="No potential books">Books waiting to be sorted into read or not interested appear here.</EmptyState>}>
      {d => <TickList books={d} marking={marking} showAuthor />}
    </DataView>
  )
}

function Want({ marking }: { marking: Marking }) {
  // fetched when the tab opens and left alone while ticking, so rows do not jump away under the pointer
  const load = useLoad({ queryKey: ['taste', 'want'], queryFn: recommendApi.want, staleTime: 0, gcTime: 0 })
  const visible = (b: RecBook) => {
    if (marking.load.status !== 'ready') return true
    return wanted(marking.marks)(b) && marking.marks.some(m => m.mark !== 'favourite' && same(m, bookTarget(b)))
  }
  return (
    <DataView state={load} isEmpty={d => !d.some(visible)} skeleton={skeleton} empty={<EmptyState title="No want books">Books marked to get or queued to listen to appear here.</EmptyState>}>
      {d => <TickList books={d} marking={marking} showAuthor wantMode="unwant" filter={visible} />}
    </DataView>
  )
}

function TickRow({ b, marking, showAuthor, wantMode = 'want' }: { b: RecBook; marking: Marking; showAuthor: boolean; wantMode?: 'want' | 'unwant' }) {
  const [open, setOpen] = useState(false)
  const t = bookTarget(b)
  const verdict = marking.marks.find(m => m.mark !== 'favourite' && same(m, t))?.mark
  const rowLabel = `${b.title}${b.series && b.series_pos ? ` (${b.series} #${b.series_pos})` : ''}${showAuthor && b.authors[0] ? ` by ${b.authors[0]}` : ''}`
  return (
    <li className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <Checkbox label={rowLabel} hideLabel disabled={marking.load.status !== 'ready'} checked={verdict !== undefined && !UNREAD_MARKS.has(verdict)} onCheckedChange={on => marking.mark(t, on ? 'read' : verdict ?? 'read', on)} />
        <button type="button" aria-expanded={open} onClick={() => setOpen(o => !o)} className="text-left underline decoration-border underline-offset-2 hover:decoration-foreground">{rowLabel}</button>
        <span className="flex gap-1">
          <Toggle target={t} name="like" label="Like" {...marking} />
          <Toggle target={t} name="dislike" label="Dislike" {...marking} />
          {wantMode === 'unwant' ? (
            <Button
              size="sm"
              variant="outline"
              disabled={marking.load.status !== 'ready' || verdict !== 'want'}
              aria-label={`Unwant: ${t.title}`}
              onClick={() => marking.mark(t, 'want', false)}
            >
              Unwant
            </Button>
          ) : (
            <Toggle target={t} name="want" label="Want" {...marking} />
          )}
          <Toggle target={t} name="not_interested" label="Not interested" {...marking} />
        </span>
      </div>
      {open && <BookDetailsPanel target={t} />}
    </li>
  )
}

/** One line a book, for ticking through a list quickly: a tick is "read", the rest only when there is something to say. */
function TickList({ books, marking, showAuthor = false, wantMode = 'want', filter }: { books: RecBook[]; marking: Marking; showAuthor?: boolean; wantMode?: 'want' | 'unwant'; filter?: (b: RecBook) => boolean }) {
  return (
    <ul className="space-y-1">
      {books.filter(filter ?? wanted(marking.marks)).map(b => (
        <TickRow key={`${b.title_key}:${b.author_key}`} b={b} marking={marking} showAuthor={showAuthor} wantMode={wantMode} />
      ))}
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
          {d.books.map(b => <BookCard key={b.id} book={b} marking={marking} expandable />)}
        </div>}
      </DataView>}
    </div>
  )
}

function Shelf({ marking }: { marking: Marking }) {
  const load = useLoad({ queryKey: ['taste', 'shelf'], queryFn: recommendApi.shelf })
  return (
    <DataView state={load} isEmpty={d => !d.books.some(wanted(marking.marks))} skeleton={skeleton} empty={<EmptyState title="Every book on your shelf is marked">Find more on the Find tab.</EmptyState>}>
      {d => <div className="space-y-2"><p className="type-caption text-muted-foreground">{format.count(d.total - d.books.filter(b => !wanted(marking.marks)(b)).length, 'book')} in your library with no rating. Reload the page for more.</p>{d.books.filter(wanted(marking.marks)).map(b => <BookCard key={b.id} book={b} marking={marking} expandable />)}</div>}
    </DataView>
  )
}

function HistoryRow({ m, marking }: { m: TasteMark; marking: Marking }) {
  const [open, setOpen] = useState(false)
  return (
    <Card>
      <div className="flex flex-wrap items-center gap-2">
        <Status tone="neutral">{LABEL[m.mark]}</Status>
        {m.subject === 'author'
          ? <span>{m.author}</span>
          : <span><button type="button" aria-expanded={open} onClick={() => setOpen(o => !o)} className="text-left underline">{m.title}</button> by {m.author}</span>}
        <Button size="sm" variant="ghost" aria-label={`Remove ${m.title || m.author}`} onClick={() => marking.mark(m, m.mark, false)}>Remove</Button>
      </div>
      {m.subject === 'book' && open && <BookDetailsPanel target={m} />}
    </Card>
  )
}

function History({ marking }: { marking: Marking }) {
  return (
    <DataView state={marking.load} isEmpty={d => !d.length} skeleton={skeleton} empty={<EmptyState title="No history yet">Books and authors you mark are listed here.</EmptyState>}>
    {marks => <div className="space-y-2">
      {marks.map(m => <HistoryRow key={`${m.mark}:${m.title_key}:${m.author_key}`} m={m} marking={marking} />)}
    </div>}
    </DataView>
  )
}

export default function TickOffPage() {
  const marking = useMarks()
  const marked = marking.marks.filter(m => !UNREAD_MARKS.has(m.mark)).length
  return (
    <div className="space-y-5">
      <PageHeader title="Tick off" scope="What you have read" finding={marked ? { text: `${format.count(marked, 'mark')} so far` } : undefined} />
      <Tabs param="tab" label="List" items={[{ value: '', label: 'Probably read' }, { value: 'potential', label: 'Potential' }, { value: 'want', label: 'Want' }, { value: 'missed', label: 'Missed by your authors' }, { value: 'find', label: 'Find' }, { value: 'shelf', label: 'My shelf' }, { value: 'history', label: 'History' }]}>
        {tab => tab === 'potential' ? <Potential marking={marking} /> : tab === 'want' ? <Want marking={marking} /> : tab === 'shelf' ? <Shelf marking={marking} /> : tab === 'find' ? <Find marking={marking} /> : tab === 'missed' ? <Missed marking={marking} /> : tab === 'history' ? <History marking={marking} /> : <Probably marking={marking} />}
      </Tabs>
    </div>
  )
}
