// The one question: "What would I not have found?" The finding: how many marks the suggestions start from.
// Only authors not yet known, a few per theme, popularity held against a book: the obvious ones are on Tick off.
import { useState } from 'react'
import { keepPreviousData } from '@tanstack/react-query'
import { Link } from 'react-router'
import { Checkbox, DataView, EmptyState, PageHeader, format, useLoad } from 'strata-react'
import { recommendApi, type Suggested } from '../api'
import { BookCard, skeleton, useMarks } from './taste'

/** Themes in the order of their best suggestion, each keeping the ranking inside it. */
function byTheme(books: Suggested[]): [string, Suggested[]][] {
  const groups = new Map<string, Suggested[]>()
  for (const b of books) groups.set(b.theme || 'Other', [...(groups.get(b.theme || 'Other') ?? []), b])
  return [...groups]
}

export default function DiscoverPage() {
  const marking = useMarks()
  const [grouped, setGrouped] = useState(true)
  // the marks are part of the key: a new mark is a new set of suggestions
  const seeds = marking.marks.map(m => `${m.mark}:${m.title_key}:${m.author_key}`).sort().join('|')
  const load = useLoad({ queryKey: ['taste', 'suggestions', seeds], queryFn: () => recommendApi.suggestions('explore'), placeholderData: keepPreviousData })
  const count = load.status === 'ready' ? load.data.seeds : 0
  return (
    <div className="space-y-5">
      <PageHeader title="Discover" scope="New books by authors you have not marked" finding={count ? { text: `Suggestions start from ${format.count(count, 'mark')}` } : undefined} />
      <Checkbox label="Group by theme" checked={grouped} onCheckedChange={setGrouped} />
      <DataView state={load} isEmpty={d => d.books.length === 0} skeleton={skeleton}
        empty={<EmptyState title="Nothing to suggest yet">Star authors or tick off books on <Link className="underline" to="/tick-off">Tick off</Link>.</EmptyState>}>
        {d => grouped
          ? <div className="space-y-4">{byTheme(d.books).map(([theme, books]) => <section key={theme} className="space-y-2"><h2>{theme}</h2>{books.map(b => <BookCard key={b.id} book={b} marking={marking} expandable showReviews />)}</section>)}</div>
          : <div className="space-y-2">{d.books.map(b => <BookCard key={b.id} book={b} marking={marking} expandable showReviews />)}</div>}
      </DataView>
    </div>
  )
}
