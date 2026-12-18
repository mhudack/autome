import { useState, useEffect, useCallback } from 'react'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { EmptyState } from '../components/common/EmptyState'
import { ResponsiveContainer, XAxis, YAxis, Tooltip, ReferenceLine, LineChart, Line } from 'recharts'
import { formatDay } from '../lib/datetime'
import { BAD, GOOD, REFERENCE, usePanelChrome } from '../components/charts/panelKit'

interface Wallet {
  id: number
  name: string
  chain: string
  address: string
  wallet_type: string | null
  notes: string | null
  created_at: string | null
}

interface Holding {
  id: number
  wallet_id: number
  token_symbol: string
  token_name: string | null
  token_address: string | null
  token_standard: string | null
  quantity: number
  cost_basis_usd: number | null
  cost_basis_per_unit: number | null
  current_price_usd: number | null
  current_value_usd: number | null
  pnl_usd: number | null
  pnl_pct: number | null
  last_updated: string | null
  notes: string | null
  wallet_name: string | null
  chain: string | null
}

interface Trade {
  id: number
  wallet_id: number
  trade_date: string
  side: string
  token_in_symbol: string | null
  token_in_amount: number | null
  token_out_symbol: string | null
  token_out_amount: number | null
  price_usd: number | null
  fee_usd: number | null
  tx_hash: string | null
  platform: string | null
  notes: string | null
  wallet_name: string | null
  chain: string | null
}

interface PortfolioSummary {
  total_value_usd: number
  total_cost_basis_usd: number
  total_pnl_usd: number
  total_pnl_pct: number
  wallet_count: number
  holding_count: number
  trade_count: number
}

interface Snapshot {
  id: number
  snapshot_time: string
  total_value_usd: number
  total_cost_basis_usd: number | null
  total_pnl_usd: number | null
  holding_count: number | null
}

const CHAIN_COLORS: Record<string, string> = {
  solana: 'bg-neutral-100 dark:bg-neutral-900 text-neutral-900 dark:text-white  ',
  polygon: 'bg-neutral-100 dark:bg-neutral-900 text-neutral-900 dark:text-white  ',
  ethereum: 'bg-neutral-100 dark:bg-neutral-900 text-neutral-900 dark:text-white  ',
  base: 'bg-neutral-100 dark:bg-neutral-900 text-neutral-900 dark:text-white  ',
}

const CHAIN_ICONS: Record<string, string> = {
  solana: '◎',
  polygon: '⬡',
  ethereum: 'Ξ',
  base: '🔵',
}

function fmt(n: number | null | undefined, decimals = 2): string {
  if (n == null) return '—'
  return n.toLocaleString('en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals })
}

function fmtUsd(n: number | null | undefined): string {
  if (n == null) return '—'
  return '$' + fmt(n)
}

function shortenAddress(addr: string): string {
  if (addr.length <= 14) return addr
  return addr.slice(0, 6) + '…' + addr.slice(-4)
}

function PnlBadge({ pnl, pct }: { pnl: number | null; pct: number | null }) {
  if (pnl == null) return <span className="text-neutral-400">—</span>
  const positive = pnl >= 0
  return (
    <span className={`font-medium ${positive ? 'text-green-600 dark:text-green-400' : 'text-red-600 dark:text-red-400'}`}>
      {positive ? '+' : ''}{fmtUsd(pnl)}
      {pct != null && <span className="ml-1 text-sm opacity-75">({positive ? '+' : ''}{fmt(pct, 1)}%)</span>}
    </span>
  )
}

// --- Summary Cards ---
function SummaryCards({ summary }: { summary: PortfolioSummary }) {
  const positive = summary.total_pnl_usd >= 0
  return (
    <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6">
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
        <div className="text-sm text-neutral-500 dark:text-neutral-400">Total Value</div>
        <div className="text-2xl font-bold">{fmtUsd(summary.total_value_usd)}</div>
      </div>
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
        <div className="text-sm text-neutral-500 dark:text-neutral-400">Cost Basis</div>
        <div className="text-2xl font-bold">{fmtUsd(summary.total_cost_basis_usd)}</div>
      </div>
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
        <div className="text-sm text-neutral-500 dark:text-neutral-400">Total P&L</div>
        <div className={`text-2xl font-bold ${positive ? 'text-green-600 dark:text-green-400' : 'text-red-600 dark:text-red-400'}`}>
          {positive ? '+' : ''}{fmtUsd(summary.total_pnl_usd)}
        </div>
        <div className={`text-sm ${positive ? 'text-green-600 dark:text-green-400' : 'text-red-600 dark:text-red-400'}`}>
          {positive ? '+' : ''}{fmt(summary.total_pnl_pct, 1)}%
        </div>
      </div>
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
        <div className="text-sm text-neutral-500 dark:text-neutral-400">Assets</div>
        <div className="text-2xl font-bold">{summary.holding_count}</div>
        <div className="text-sm text-neutral-500">across {summary.wallet_count} wallet{summary.wallet_count !== 1 ? 's' : ''}</div>
      </div>
    </div>
  )
}

function PortfolioTooltip({ active, payload, label }: any) {
  if (!active || !payload?.length) return null
  const val = payload[0]?.value
  return (
    <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black px-3 py-2 text-xs">
      <div className="mb-0.5 text-[11px] text-neutral-500 dark:text-neutral-400">{label}</div>
      <div className="font-semibold tabular-nums text-neutral-900 dark:text-white">
        {typeof val === 'number' ? `$${val.toFixed(2)}` : '—'}
      </div>
    </div>
  )
}

// --- Portfolio Chart ---
function PortfolioChart({ snapshots, costBasis }: { snapshots: Snapshot[]; costBasis: number }) {
  const { axisStroke } = usePanelChrome()
  if (snapshots.length < 2) {
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6 mb-6">
        <h3 className="text-sm font-medium text-neutral-500 dark:text-neutral-400 mb-2">Portfolio Value</h3>
        <div className="text-center py-8 text-neutral-400 text-sm">
          Chart will appear after price updates accumulate (every 15 min)
        </div>
      </div>
    )
  }

  const data = snapshots.map((s) => ({
    time: new Date(s.snapshot_time).getTime(),
    value: s.total_value_usd,
    label: new Date(s.snapshot_time).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }),
  }))

  const values = data.map((d) => d.value)
  const minVal = Math.min(...values)
  const maxVal = Math.max(...values)
  const padding = (maxVal - minVal) * 0.1 || 10
  const domainMin = Math.floor(minVal - padding)
  const domainMax = Math.ceil(maxVal + padding)

  const latestValue = values[values.length - 1]
  const isAboveCost = latestValue >= costBasis
  const tone = isAboveCost ? GOOD : BAD

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 mb-6">
      <h3 className="text-sm font-medium text-neutral-500 dark:text-neutral-400 mb-3">Portfolio Value Over Time</h3>
      <ResponsiveContainer width="100%" height={240}>
        <LineChart data={data} margin={{ top: 5, right: 10, left: 10, bottom: 5 }}>
          <defs>
            <linearGradient id="valueGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="5%" stopColor={tone} stopOpacity={0.2} />
              <stop offset="95%" stopColor={tone} stopOpacity={0} />
            </linearGradient>
          </defs>
          <XAxis
            dataKey="label"
            tick={{ fontSize: 11 }}
            stroke={axisStroke}
            tickLine={false}
            axisLine={false}
            interval="preserveStartEnd"
          />
          <YAxis
            domain={[domainMin, domainMax]}
            tick={{ fontSize: 11 }}
            stroke={axisStroke}
            tickLine={false}
            axisLine={false}
            tickFormatter={(v: number) => `$${v}`}
          />
          <Tooltip content={<PortfolioTooltip />} />
          {costBasis > 0 && (
            <ReferenceLine
              y={costBasis}
              stroke={REFERENCE}
              strokeDasharray="4 4"
              label={{ value: `Cost $${costBasis.toFixed(0)}`, position: 'right', fill: REFERENCE, fontSize: 11 }}
            />
          )}
          <Line
            type="monotone"
            dataKey="value"
            stroke={tone}
            strokeWidth={2}
            fill="url(#valueGrad)"
           dot={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}

// --- Holdings Table ---
function HoldingsTable({ holdings, groupByWallet }: { holdings: Holding[]; groupByWallet: boolean }) {
  if (holdings.length === 0) {
    return <div className="text-center py-8 text-neutral-400">No holdings yet</div>
  }

  const grouped: Partial<Record<string, Holding[]>> = groupByWallet
    ? Object.groupBy(holdings, (h) => `${h.chain} — ${h.wallet_name}`)
    : { 'All Holdings': holdings }

  return (
    <div className="space-y-4">
      {Object.entries(grouped).map(([group, rawItems]) => {
        const items = rawItems ?? []
        return (
        <div key={group}>
          {groupByWallet && (
            <h3 className="text-sm font-medium text-neutral-500 dark:text-neutral-400 mb-2 flex items-center gap-2">
              <span>{CHAIN_ICONS[items[0]?.chain?.toLowerCase() || ''] || '🔗'}</span>
              {group}
            </h3>
          )}
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-neutral-200 dark:border-neutral-800 text-left text-neutral-500 dark:text-neutral-400">
                  <th className="px-4 py-2 font-medium">Token</th>
                  <th className="px-4 py-2 font-medium text-right">Qty</th>
                  <th className="px-4 py-2 font-medium text-right">Price</th>
                  <th className="px-4 py-2 font-medium text-right">Value</th>
                  <th className="px-4 py-2 font-medium text-right">Cost</th>
                  <th className="px-4 py-2 font-medium text-right">P&L</th>
                </tr>
              </thead>
              <tbody>
                {items.map((h) => (
                  <tr key={h.id} className="border-b border-neutral-100 dark:border-neutral-700/50 hover:bg-neutral-50 dark:hover:bg-neutral-700/30">
                    <td className="px-4 py-2.5">
                      <div className="font-medium">{h.token_symbol}</div>
                      {h.token_name && <div className="text-xs text-neutral-400">{h.token_name}</div>}
                      {!groupByWallet && h.chain && (
                        <span className={`inline-block mt-0.5 text-xs px-1.5 py-0.5 rounded ${CHAIN_COLORS[h.chain.toLowerCase()] || 'bg-neutral-100 dark:bg-neutral-700 text-neutral-600'}`}>
                          {h.chain}
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-2.5 text-right font-mono">{fmt(h.quantity, h.quantity < 1 ? 4 : 2)}</td>
                    <td className="px-4 py-2.5 text-right font-mono">{fmtUsd(h.current_price_usd)}</td>
                    <td className="px-4 py-2.5 text-right font-mono font-medium">{fmtUsd(h.current_value_usd)}</td>
                    <td className="px-4 py-2.5 text-right font-mono">{fmtUsd(h.cost_basis_usd)}</td>
                    <td className="px-4 py-2.5 text-right"><PnlBadge pnl={h.pnl_usd} pct={h.pnl_pct} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        )
      })}
    </div>
  )
}

// --- Trades Table ---
function TradesTable({ trades }: { trades: Trade[] }) {
  if (trades.length === 0) {
    return <div className="text-center py-8 text-neutral-400">No trades recorded</div>
  }

  const sideColors: Record<string, string> = {
    buy: 'text-green-600 dark:text-green-400',
    sell: 'text-red-600 dark:text-red-400',
    swap: 'text-neutral-900 dark:text-white',
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-neutral-200 dark:border-neutral-800 text-left text-neutral-500 dark:text-neutral-400">
            <th className="px-4 py-2 font-medium">Date</th>
            <th className="px-4 py-2 font-medium">Type</th>
            <th className="px-4 py-2 font-medium">In</th>
            <th className="px-4 py-2 font-medium">Out</th>
            <th className="px-4 py-2 font-medium text-right">USD Value</th>
            <th className="px-4 py-2 font-medium">Platform</th>
            <th className="px-4 py-2 font-medium">Wallet</th>
          </tr>
        </thead>
        <tbody>
          {trades.map((t) => (
            <tr key={t.id} className="border-b border-neutral-100 dark:border-neutral-700/50 hover:bg-neutral-50 dark:hover:bg-neutral-700/30">
              <td className="px-4 py-2.5 font-mono text-xs">{formatDay(t.trade_date)}</td>
              <td className="px-4 py-2.5">
                <span className={`font-medium uppercase text-xs ${sideColors[t.side] || ''}`}>{t.side}</span>
              </td>
              <td className="px-4 py-2.5">
                {t.token_in_amount != null && (
                  <span className="font-mono">{fmt(t.token_in_amount, 4)} <span className="text-neutral-500">{t.token_in_symbol}</span></span>
                )}
              </td>
              <td className="px-4 py-2.5">
                {t.token_out_amount != null && (
                  <span className="font-mono">{fmt(t.token_out_amount, 4)} <span className="text-neutral-500">{t.token_out_symbol}</span></span>
                )}
              </td>
              <td className="px-4 py-2.5 text-right font-mono">{fmtUsd(t.price_usd)}</td>
              <td className="px-4 py-2.5 text-neutral-500">{t.platform || '—'}</td>
              <td className="px-4 py-2.5 text-neutral-500 text-xs">{t.wallet_name} ({t.chain})</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// --- Wallet Cards ---
function WalletCard({ wallet }: { wallet: Wallet }) {
  const chain = wallet.chain.toLowerCase()
  const explorerUrl = chain === 'solana'
    ? `https://solscan.io/account/${wallet.address}`
    : chain === 'polygon'
    ? `https://polygonscan.com/address/${wallet.address}`
    : chain === 'base'
    ? `https://basescan.org/address/${wallet.address}`
    : chain === 'ethereum'
    ? `https://etherscan.io/address/${wallet.address}`
    : null

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
      <div className="flex items-center justify-between mb-1">
        <div className="flex items-center gap-2">
          <span className="text-lg">{CHAIN_ICONS[chain] || '🔗'}</span>
          <span className="font-medium">{wallet.name}</span>
        </div>
        <span className={`text-xs px-2 py-0.5 rounded ${CHAIN_COLORS[chain] || 'bg-neutral-100 dark:bg-neutral-700 text-neutral-600'}`}>
          {wallet.chain}
        </span>
      </div>
      <div className="flex items-center gap-2 mt-1">
        <code className="text-xs text-neutral-500 dark:text-neutral-400 font-mono">{shortenAddress(wallet.address)}</code>
        {explorerUrl && (
          <a href={explorerUrl} target="_blank" rel="noopener noreferrer" className="text-xs text-neutral-900 dark:text-white hover:underline">↗</a>
        )}
      </div>
      {wallet.wallet_type && <div className="text-xs text-neutral-400 mt-1">{wallet.wallet_type}</div>}
    </div>
  )
}

// --- Main Page ---
type Tab = 'holdings' | 'trades' | 'wallets'

export default function Wallets() {
  const [tab, setTab] = useState<Tab>('holdings')
  const [wallets, setWallets] = useState<Wallet[]>([])
  const [holdings, setHoldings] = useState<Holding[]>([])
  const [trades, setTrades] = useState<Trade[]>([])
  const [summary, setSummary] = useState<PortfolioSummary | null>(null)
  const [snapshots, setSnapshots] = useState<Snapshot[]>([])
  const [loading, setLoading] = useState(true)
  const [groupByWallet, setGroupByWallet] = useState(true)

  const fetchData = useCallback(async () => {
    try {
      const [walletsRes, holdingsRes, tradesRes, summaryRes, snapshotsRes] = await Promise.all([
        fetch('/api/wallets/', { credentials: 'include' }),
        fetch('/api/wallets/holdings', { credentials: 'include' }),
        fetch('/api/wallets/trades?limit=200', { credentials: 'include' }),
        fetch('/api/wallets/summary', { credentials: 'include' }),
        fetch('/api/wallets/snapshots?days=30', { credentials: 'include' }),
      ])
      if (walletsRes.ok) setWallets(await walletsRes.json())
      if (holdingsRes.ok) setHoldings(await holdingsRes.json())
      if (tradesRes.ok) setTrades(await tradesRes.json())
      if (summaryRes.ok) setSummary(await summaryRes.json())
      if (snapshotsRes.ok) setSnapshots(await snapshotsRes.json())
    } catch (e) {
      console.error('Failed to fetch wallet data:', e)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { fetchData() }, [fetchData])

  if (loading) return <LoadingSpinner />

  const tabs: { key: Tab; label: string; count: number }[] = [
    { key: 'holdings', label: 'Holdings', count: holdings.length },
    { key: 'trades', label: 'Trades', count: trades.length },
    { key: 'wallets', label: 'Wallets', count: wallets.length },
  ]

  return (
    <div className="max-w-6xl mx-auto">
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-bold">Wallets</h1>
      </div>

      {wallets.length === 0 && holdings.length === 0 && trades.length === 0 ? (
        // No UI creates a wallet yet — they come in through /api/wallets —
        // so this says what the page holds rather than offering a button
        // that doesn't exist.
        <EmptyState
          title="No wallets yet"
          body="Crypto wallets show here with their holdings, trades and 30-day value once they're added."
        />
      ) : (<>

      {summary && <SummaryCards summary={summary} />}
      
      <PortfolioChart snapshots={snapshots} costBasis={summary?.total_cost_basis_usd || 0} />

      {/* Tabs */}
      <div className="flex items-center gap-1 mb-4 border-b border-neutral-200 dark:border-neutral-800">
        {tabs.map((t) => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
              tab === t.key
                ? 'border-neutral-900 dark:border-white text-neutral-900 dark:text-white'
                : 'border-transparent text-neutral-500 hover:text-neutral-700 dark:hover:text-neutral-300'
            }`}
          >
            {t.label} <span className="ml-1 text-xs opacity-60">{t.count}</span>
          </button>
        ))}

        {tab === 'holdings' && (
          <div className="ml-auto">
            <button
              onClick={() => setGroupByWallet(!groupByWallet)}
              className="text-xs px-3 py-1 rounded border border-neutral-300 dark:border-neutral-600 text-neutral-600 dark:text-neutral-400 hover:bg-neutral-100 dark:hover:bg-neutral-700"
            >
              {groupByWallet ? 'Flat view' : 'Group by wallet'}
            </button>
          </div>
        )}
      </div>

      {/* Tab content */}
      {tab === 'holdings' && <HoldingsTable holdings={holdings} groupByWallet={groupByWallet} />}
      {tab === 'trades' && <TradesTable trades={trades} />}
      {tab === 'wallets' && (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {wallets.map((w) => <WalletCard key={w.id} wallet={w} />)}
          {wallets.length === 0 && <div className="col-span-full text-center py-8 text-neutral-400">No wallets configured</div>}
        </div>
      )}
      </>)}
    </div>
  )
}
