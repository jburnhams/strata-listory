// The one question: "What should I get next?" The finding: how many books are on the list.
// The list is filled from Discover (and anywhere a book is marked "To get"); the second tab offers what known authors wrote that is not owned.
import { keepPreviousData } from '@tanstack/react-query'
import { Link } from 'react-router'
import { Card as Panel } from './ui'
import { DataView, EmptyState, PageHeader, Tabs, format, useLoad } from 'strata-react'
import { recommendApi } from '../api'
import { BookCard, Toggle, bookTarget, skeleton, storeLink, useMarks, wanted, type Marking } from './taste'

function Mine({ marking }: { marking: Marking }) {
  // the marks are part of the key: taking a book off the list, or marking it read, drops it here
  const listed = marking.marks.filter(m => m.mark === 'want').map(m => `${m.title_key}:${m.author_key}`).sort().join('|')
  const load = useLoad({ queryKey: ['taste', 'to-get', listed], queryFn: recommendApi.toGet, staleTime: 0, placeholderData: keepPreviousData })
  return (
    <DataView state={load} isEmpty={d => !d.length} skeleton={skeleton}
      empty={<EmptyState title="Nothing on the list">Tap "To get" on a book in <Link className="underline" to="/discover">Discover</Link>.</EmptyState>}>
      {d => <div className="space-y-2"><p className="type-caption text-muted-foreground">{format.count(d.length, 'book')} to get</p>{d.map(b => <BookCard key={b.id} book={b} marking={marking} />)}</div>}
    </DataView>
  )
}

function ByAuthors({ marking }: { marking: Marking }) {
  // fetched when the tab opens and left alone while tapping, so rows do not jump away under the pointer
  const load = useLoad({ queryKey: ['taste', 'unowned'], queryFn: recommendApi.unowned, staleTime: 0, gcTime: 0 })
  return (
    <DataView state={load} isEmpty={d => !d.length} skeleton={skeleton} empty={<EmptyState title="Nothing to add">Star an author on <Link className="underline" to="/tick-off">Tick off</Link>.</EmptyState>}>
      {d => <div className="space-y-3">{d.map(a => (
        <Panel key={a.author_key}>
          <h2>{a.name}</h2>
          <ul className="space-y-1">{a.books.filter(wanted(marking.marks)).map(b => (
            <li key={b.id} className="flex flex-wrap items-center gap-2">
              <a className="underline" href={storeLink(b)} target="_blank" rel="noreferrer">{b.title}</a>
              {b.series && b.series_pos && <span className="type-caption text-muted-foreground">{b.series} #{b.series_pos}</span>}
              <Toggle target={bookTarget(b)} name="want" label="To get" {...marking} />
              <Toggle target={bookTarget(b)} name="not_interested" label="Not interested" {...marking} />
            </li>
          ))}</ul>
        </Panel>
      ))}</div>}
    </DataView>
  )
}

export default function ToGetPage() {
  const marking = useMarks()
  return (
    <div className="space-y-5">
      <PageHeader title="To get" scope="Books to add to the library" />
      <Tabs param="tab" label="List" items={[{ value: '', label: 'My list' }, { value: 'authors', label: 'By your authors' }]}>
        {tab => tab === 'authors' ? <ByAuthors marking={marking} /> : <Mine marking={marking} />}
      </Tabs>
    </div>
  )
}
