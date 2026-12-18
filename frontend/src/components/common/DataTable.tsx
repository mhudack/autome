import { useState, ReactNode } from 'react'

export type SortDirection = 'asc' | 'desc' | null

export interface Column<T> {
  key: string
  label: string
  sortable?: boolean
  filterable?: boolean
  filterType?: 'text' | 'select'
  filterOptions?: { value: string; label: string }[]
  width?: string
  render: (item: T, index: number) => ReactNode
  getValue?: (item: T) => string | number | null  // For sorting/filtering
}

interface SortableHeaderProps {
  label: string
  sortKey: string
  currentSort: string | null
  currentDirection: SortDirection
  onSort: (key: string) => void
  className?: string
}

export function SortableHeader({
  label,
  sortKey,
  currentSort,
  currentDirection,
  onSort,
  className = '',
}: SortableHeaderProps) {
  const isActive = currentSort === sortKey

  return (
    <button
      onClick={() => onSort(sortKey)}
      className={`flex items-center gap-1 text-left hover:text-neutral-900 dark:hover:text-neutral-100 transition-colors ${className}`}
    >
      <span>{label}</span>
      <span className="flex flex-col text-[10px] leading-none">
        <span className={isActive && currentDirection === 'asc' ? 'text-neutral-900 dark:text-white' : 'text-neutral-300 dark:text-neutral-600'}>
          ▲
        </span>
        <span className={isActive && currentDirection === 'desc' ? 'text-neutral-900 dark:text-white' : 'text-neutral-300 dark:text-neutral-600'}>
          ▼
        </span>
      </span>
    </button>
  )
}

// FilterInput and Pagination lived here. The per-column filter boxes became
// one search box per page, and Previous/Next became infinite scroll — see
// `BrowserPage`, which is now the only way a DNA list is rendered.

export function useTableState(initialSort?: string, initialDirection: SortDirection = 'desc') {
  const [sortKey, setSortKey] = useState<string | null>(initialSort || null)
  const [sortDirection, setSortDirection] = useState<SortDirection>(initialDirection)
  const [filters, setFilters] = useState<Record<string, string>>({})

  const handleSort = (key: string) => {
    if (sortKey === key) {
      // Toggle direction
      if (sortDirection === 'desc') setSortDirection('asc')
      else if (sortDirection === 'asc') {
        setSortKey(null)
        setSortDirection(null)
      }
    } else {
      setSortKey(key)
      setSortDirection('desc')
    }
  }

  const setFilter = (key: string, value: string) => {
    setFilters((prev) => ({ ...prev, [key]: value }))
  }

  const clearFilters = () => setFilters({})

  return {
    sortKey,
    sortDirection,
    filters,
    handleSort,
    setFilter,
    clearFilters,
    hasActiveFilters: Object.values(filters).some(v => v !== ''),
  }
}

// Sort function helper
export function sortData<T>(
  data: T[],
  sortKey: string | null,
  sortDirection: SortDirection,
  getValue: (item: T, key: string) => string | number | null
): T[] {
  if (!sortKey || !sortDirection) return data

  return data.toSorted((a, b) => {
    const aVal = getValue(a, sortKey)
    const bVal = getValue(b, sortKey)

    // Handle nulls
    if (aVal === null && bVal === null) return 0
    if (aVal === null) return sortDirection === 'asc' ? 1 : -1
    if (bVal === null) return sortDirection === 'asc' ? -1 : 1

    // Compare
    if (typeof aVal === 'number' && typeof bVal === 'number') {
      return sortDirection === 'asc' ? aVal - bVal : bVal - aVal
    }

    const aStr = String(aVal).toLowerCase()
    const bStr = String(bVal).toLowerCase()
    return sortDirection === 'asc' ? aStr.localeCompare(bStr) : bStr.localeCompare(aStr)
  })
}

// Filter function helper
export function filterData<T>(
  data: T[],
  filters: Record<string, string>,
  getValue: (item: T, key: string) => string | number | null
): T[] {
  const activeFilters = Object.entries(filters).filter(([_, v]) => v !== '')
  if (activeFilters.length === 0) return data

  return data.filter((item) =>
    activeFilters.every(([key, filterValue]) => {
      const value = getValue(item, key)
      if (value === null) return false
      return String(value).toLowerCase().includes(filterValue.toLowerCase())
    })
  )
}
