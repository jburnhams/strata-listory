// What the Tick off and Discover pages share: the marks, the buttons that change them and a book's card.
import { useQueryClient } from '@tanstack/react-query'
import { Button, Skeleton, Status, format, toast, useLoad } from 'strata-react'
import { recommendApi, type RecBook, type Suggested, type TasteMark, type TasteMarkName, type TasteTarget } from '../api'
import { Card } from './ui'

export const VERDICTS: [TasteMarkName, string][] = [['read', 'Read'], ['like', 'Like'], ['okay', 'Okay'], ['dislike', 'Dislike'], ['want', 'To get'], ['not_interested', 'Not interested']]
export const LABEL: Record<TasteMarkName, string> = { favourite: 'Favourite', read: 'Read', like: 'Liked', okay: 'Okay', dislike: 'Disliked', want: 'To get', not_interested: 'Not interested' }
const ROUTE: Record<string, string> = { also: 'readers who liked it liked this', audible: 'Audible listeners also chose this', alike: 'similar description', author: 'readers of that author like this one' }

export const bookTarget = (b: RecBook): TasteTarget => ({ subject: 'book', title_key: b.title_key, author_key: b.author_key, title: b.title, author: b.authors[0] ?? '', asin: b.asin })
export const authorTarget = (author_key: string, name: string): TasteTarget => ({ subject: 'author', title_key: '', author_key, title: '', author: name, asin: '' })
export const same = (m: TasteMark, t: TasteTarget) => m.subject === t.subject && m.title_key === t.title_key && m.author_key === t.author_key
export const storeLink = (b: RecBook) => `https://www.audible.${b.region === 'us' ? 'com' : 'co.uk'}/pd/${b.asin}`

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

export function BookCard({ book, marking }: { book: RecBook | Suggested; marking: Marking }) {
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

export const skeleton = <div className="space-y-3">{[0, 1, 2].map(i => <Skeleton key={i} className="h-20 w-full" />)}</div>

