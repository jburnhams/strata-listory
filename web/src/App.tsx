// One question per area: Matches (is this the right book? the identification model's proposals, easiest first), Library (what do I have, what should be ingested?), Pipeline (the older per-book approval stages, until identification decisions drive them),
// Processing (what is being turned into finished audiobooks?), Settings. Matches is home because confirming the model's proposals is the main job; the older SQLite Review sits under Pipeline until that pipeline is retired.
import { useQuery } from '@tanstack/react-query'
import { Navigate, Route, Routes, useParams } from 'react-router'
import { AppShell, PageHeader, StrataToastRegion, Tabs } from 'strata-react'
import { BookOpen, Image, FolderTree, Headphones, Library as LibraryIcon, ListChecks, ListPlus, Settings, SlidersHorizontal, Sparkles, SquareCheck } from 'lucide-react'
import { api } from './api'
import MatchQueuePage from './components/MatchQueuePage'
import LibraryPage from './components/LibraryPage'
import BookPage from './components/BookPage'
import ProcessPage from './components/ProcessPage'
import FinishedPage from './components/FinishedPage'
import IngestPage from './components/IngestPage'
import SettingsPage from './components/SettingsPage'
import FilesPage from './components/FilesPage'
import ListensPage from './components/ListensPage'
import CoversPage from './components/CoversPage'
import ListenPage from './components/ListenPage'
import TickOffPage from './components/TickOffPage'
import DiscoverPage from './components/DiscoverPage'
import ToGetPage from './components/ToGetPage'

// The flow, top to bottom: raw files on disk, matches (what links file groups to works), listens (confirmed or accepted matches), covers (a picture per listen), library (listens with chosen covers and their metadata), processing; Pipeline is the older per-book flow, kept at its path until retired.
const nav = [
  { to: '/files', label: 'Files', icon: FolderTree },
  { to: '/', label: 'Matches', icon: ListChecks, end: true },
  { to: '/listens', label: 'Listens', icon: Headphones },
  { to: '/covers', label: 'Covers', icon: Image },
  { to: '/library', label: 'Library', icon: LibraryIcon },
  { to: '/tick-off', label: 'Tick off', icon: SquareCheck },
  { to: '/discover', label: 'Discover', icon: Sparkles },
  { to: '/to-get', label: 'To get', icon: ListPlus },
  { to: '/processing', label: 'Processing', icon: SlidersHorizontal },
  { to: '/settings', label: 'Settings', icon: Settings },
]

function Book() { const { id } = useParams(); return <BookPage id={Number(id)} /> }

function Pipeline() {
  return (
    <div className="space-y-5">
      <PageHeader title="Pipeline" scope="Per-book approval stages" finding={{ text: 'Identification decisions made in Review are saved as training labels. These stages still move each book through the ingest pipeline.' }} />
      <Tabs param="tab" label="Pipeline stage" items={[{ value: 'book', label: 'Book' }, { value: 'audiobook', label: 'Audiobook' }, { value: 'quality', label: 'Quality' }]}>
        {tab => <IngestPage key={tab} phase={tab === 'audiobook' || tab === 'quality' ? tab : 'metadata'} />}
      </Tabs>
    </div>
  )
}

function Processing() {
  return (
    <div className="space-y-5">
      <PageHeader title="Processing" scope="From approved plan to finished audiobook" />
      <Tabs param="tab" label="Processing view" items={[{ value: 'queue', label: 'Queue' }, { value: 'plans', label: 'Plans to approve' }, { value: 'finished', label: 'Finished' }]}>
        {tab => tab === 'finished' ? <FinishedPage /> : <ProcessPage key={tab} mode={tab === 'plans' ? 'proposed' : 'operations'} />}
      </Tabs>
    </div>
  )
}

// Paths from before the redesign keep working.
const legacy: [string, string][] = [['automatic-approvals', '/pipeline?tab=book'], ['match-shortlist', '/pipeline?tab=book'], ['audiobook-identification', '/pipeline?tab=audiobook'], ['metadata', '/pipeline?tab=book'], ['ingest', '/pipeline?tab=book'], ['book-identification', '/pipeline?tab=book'], ['quality', '/pipeline?tab=quality'], ['process', '/processing'], ['proposed', '/processing?tab=plans'], ['finished', '/processing?tab=finished']]

export default function App() {
  const health = useQuery({ queryKey: ['health'], queryFn: api.health, staleTime: Infinity })
  return (
    <AppShell product={<span className="inline-flex items-center gap-2"><BookOpen aria-hidden className="size-5" />Strata Listory</span>} nav={nav} topBar={health.data ? <span className="type-caption text-muted-foreground font-mono">v{health.data.version}</span> : undefined}>
      <StrataToastRegion />
      <Routes>
        <Route path="/" element={<MatchQueuePage />} />
        <Route path="/library" element={<LibraryPage />} />
        <Route path="/listens" element={<ListensPage />} />
        <Route path="/listens/:id" element={<ListenPage />} />
        <Route path="/files" element={<FilesPage />} />
        <Route path="/covers" element={<CoversPage />} />
        <Route path="/tick-off" element={<TickOffPage />} />
        <Route path="/discover" element={<DiscoverPage />} />
        <Route path="/to-get" element={<ToGetPage />} />
        <Route path="/book/:id" element={<Book />} />
        <Route path="/pipeline" element={<Pipeline />} />
        <Route path="/processing" element={<Processing />} />
        <Route path="/settings" element={<SettingsPage />} />
        {legacy.map(([from, to]) => <Route key={from} path={`/${from}`} element={<Navigate to={to} replace />} />)}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </AppShell>
  )
}
