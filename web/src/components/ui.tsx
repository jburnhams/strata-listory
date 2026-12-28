import type { ReactNode } from 'react'
import { Alert } from 'strata-react'

export function Err({ msg }: { msg: string | null }) { return msg ? <Alert tone="danger" announce className="my-2">{msg}</Alert> : null }

export function Card({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <div className={`block rounded-surface border border-border bg-card p-3 ${className}`}>{children}</div>
}

