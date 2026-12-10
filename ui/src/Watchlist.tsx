import { useEffect, useState } from 'react'
import type { RealtimeChannel } from '@supabase/supabase-js'
import { supabase } from './client'
import Chip from './Chip'
import type { Bar } from './Chip'

const DEFAULT_USER = '00000000-0000-0000-0000-000000000000'
const RESTART_SECONDS = 5
const RELOAD_SECONDS = 60

export default function Watchlist({
  selected,
  onSelect,
  onCount,
}: {
  selected: Set<string>
  onSelect: (symbols: Set<string>) => void
  onCount: (n: number) => void
}) {
  const [symbols, setSymbols] = useState<string[]>([])
  const [bars, setBars] = useState<Record<string, Bar>>({})
  const [reload, setReload] = useState(0)

  async function load() {
    const { data, error } = await supabase
      .from('ticker_watchlist')
      .select('symbol')
      .eq('user_id', DEFAULT_USER)
      .order('symbol')
    if (error) return
    const list = (data as { symbol: string }[]).map((r) => r.symbol)
    setSymbols(list)
    onCount(list.length)
    if (list.length && selected.size === 0) onSelect(new Set([list[0]]))
  }

  useEffect(() => {
    load()
  }, [])

  // One channel per session: every bar written to ticker_price, routed to its chip by symbol.
  // A lost channel is torn down and re-subscribed after RESTART_SECONDS; while it is down the
  // chips reload their sessions every RELOAD_SECONDS.
  useEffect(() => {
    let channel: RealtimeChannel | null = null
    let restartTimer: ReturnType<typeof setTimeout> | null = null
    let reloadTimer: ReturnType<typeof setInterval> | null = null
    let gen = 0

    function teardown() {
      if (channel) {
        supabase.removeChannel(channel)
        channel = null
      }
    }

    function subscribe() {
      const mine = ++gen
      channel = supabase
        .channel('ticker_price')
        .on('postgres_changes', { event: '*', schema: 'public', table: 'ticker_price' }, (payload) => {
          const bar = payload.new as Bar
          setBars((prev) => ({ ...prev, [bar.symbol]: bar }))
        })
        .subscribe((status) => {
          if (mine !== gen) return
          if (status === 'SUBSCRIBED') {
            if (reloadTimer) {
              clearInterval(reloadTimer)
              reloadTimer = null
            }
            setReload((n) => n + 1)
            return
          }
          if (!reloadTimer) {
            setReload((n) => n + 1)
            reloadTimer = setInterval(() => setReload((n) => n + 1), RELOAD_SECONDS * 1000)
          }
          gen++
          teardown()
          restartTimer = setTimeout(subscribe, RESTART_SECONDS * 1000)
        })
    }

    subscribe()
    return () => {
      gen++
      if (restartTimer) clearTimeout(restartTimer)
      if (reloadTimer) clearInterval(reloadTimer)
      teardown()
    }
  }, [])

  return (
    <aside id="rail">
      <div className="railhead">Watchlist</div>
      {symbols.map((s) => (
        <Chip
          key={s}
          symbol={s}
          selected={selected.has(s)}
          onSelect={(sym) => onSelect(new Set([sym]))}
          bar={bars[s]}
          reload={reload}
        />
      ))}
    </aside>
  )
}
