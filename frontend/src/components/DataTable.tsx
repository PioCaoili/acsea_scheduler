import { useEffect, useMemo, useRef, useState } from 'react'
import { Edit2, Trash2, Plus, ChevronLeft, ChevronRight } from 'lucide-react'

export interface Column<T> {
  header: string
  key: keyof T
  render?: (value: T[keyof T], row: T) => React.ReactNode
  width?: string
}

interface DataTableProps<T extends { id: string | number }> {
  data: T[]
  columns: Column<T>[]
  onAdd?: () => void
  onEdit?: (row: T) => void
  onDelete?: (id: T['id']) => void
  /** If false, DataTable will call onDelete directly (parent handles confirmation). */
  confirmDelete?: boolean
  /** Optional row-level permission checks for rendering actions. */
  canEditRow?: (row: T) => boolean
  /** Optional tooltip/message when edit is disabled for a row. */
  getEditDisabledReason?: (row: T) => string | null | undefined
  /** Optional row-level permission checks for rendering actions. */
  canDeleteRow?: (row: T) => boolean
  /** Optional tooltip/message when delete is disabled for a row. */
  getDeleteDisabledReason?: (row: T) => string | null | undefined
  onBulkEdit?: (ids: Array<T['id']>) => void | Promise<void>
  onBulkDelete?: (ids: Array<T['id']>) => void | Promise<void | boolean>
  /** If false, skips the built-in bulk delete confirmation (parent handles confirmation). */
  confirmBulkDelete?: boolean
  /** When this key changes, any current row selections are cleared. */
  selectionResetKey?: string | number
  isLoading?: boolean
  title?: React.ReactNode
  headerExtra?: React.ReactNode
  toolbarExtra?: React.ReactNode
  pageSize?: number
  /**
   * Opt-in tighter layout to avoid horizontal overflow (wraps action buttons,
   * reduces cell padding, and avoids forcing min-content table width).
   */
  fitToScreen?: boolean

  /**
   * Use fixed table layout so the same columns align across separate tables.
   * Helpful when rendering multiple tables with the same column definitions.
   */
  fixedLayout?: boolean

  /**
   * Controls alignment of the actions (edit/delete) column.
    * Defaults to right alignment.
   */
  actionsAlign?: 'left' | 'right'

  /**
   * Label for the actions column header. Set to null to render an empty header.
   */
  actionsHeader?: React.ReactNode

  /**
   * If true, per-row Edit/Delete actions render as icon-only buttons.
   * Bulk actions (Edit All/Delete All) keep their labels.
   */
  rowActionsIconOnly?: boolean

  /**
   * Optional explicit width for the actions (edit/delete) column.
   * Useful to keep tables within viewport on smaller screens.
   */
  actionsColumnWidth?: string

  /**
   * If true, prevent column headers from wrapping to multiple lines.
   */
  nowrapHeaders?: boolean
}

export default function DataTable<T extends { id: string | number }>({
  data,
  columns,
  onAdd,
  onEdit,
  onDelete,
  confirmDelete = true,
  canEditRow,
  getEditDisabledReason,
  canDeleteRow,
  getDeleteDisabledReason,
  onBulkEdit,
  onBulkDelete,
  confirmBulkDelete = true,
  selectionResetKey,
  isLoading = false,
  title,
  headerExtra,
  toolbarExtra,
  pageSize = 25,
  fitToScreen = false,
  fixedLayout = false,
  actionsAlign,
  actionsHeader = null,
  rowActionsIconOnly = false,
  actionsColumnWidth,
  nowrapHeaders = false,
}: DataTableProps<T>) {
  const selectionEnabled = Boolean(onBulkEdit || onBulkDelete)
  const resolvedActionsAlign: 'left' | 'right' = actionsAlign ?? 'right'
  const [selectedIds, setSelectedIds] = useState<Set<T['id']>>(new Set())
  const [currentPage, setCurrentPage] = useState(1)

  // Pagination calculations
  const totalItems = data.length
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize))
  const startIndex = (currentPage - 1) * pageSize
  const endIndex = Math.min(startIndex + pageSize, totalItems)
  const paginatedData = useMemo(() => data.slice(startIndex, endIndex), [data, startIndex, endIndex])

  // Reset to page 1 when data changes significantly
  useEffect(() => {
    if (currentPage > totalPages) {
      setCurrentPage(Math.max(1, totalPages))
    }
  }, [totalPages, currentPage])

  const visibleIds = useMemo(() => paginatedData.map((r) => r.id), [paginatedData])
  const dataIds = useMemo(() => data.map((r) => r.id), [data])
  const allSelected = useMemo(() => {
    if (!selectionEnabled) return false
    if (visibleIds.length === 0) return false
    return visibleIds.every((id) => selectedIds.has(id))
  }, [selectionEnabled, visibleIds, selectedIds])

  const someSelected = useMemo(() => {
    if (!selectionEnabled) return false
    if (visibleIds.length === 0) return false
    return visibleIds.some((id) => selectedIds.has(id))
  }, [selectionEnabled, visibleIds, selectedIds])

  const selectedCount = selectedIds.size
  const selectAllRef = useRef<HTMLInputElement | null>(null)
  const bulkActionHint = useMemo(() => {
    if (onBulkEdit && onBulkDelete) return 'Select rows to edit all/delete all'
    if (onBulkDelete) return 'Select rows to delete all'
    if (onBulkEdit) return 'Select rows to edit all'
    return 'Select rows'
  }, [onBulkDelete, onBulkEdit])

  useEffect(() => {
    if (!selectionEnabled) return

    // Preserve selections across pagination, but clear ids that no longer exist
    // in the current dataset after filtering/reloading.
    setSelectedIds((prev) => {
      const allowed = new Set(dataIds)
      const next = new Set<T['id']>()
      for (const id of prev) {
        if (allowed.has(id)) next.add(id)
      }
      return next
    })
  }, [selectionEnabled, dataIds])

  useEffect(() => {
    if (!selectionEnabled) return
    setSelectedIds(new Set())
    setCurrentPage(1)
  }, [selectionEnabled, selectionResetKey])

  useEffect(() => {
    if (!selectionEnabled) return
    if (!selectAllRef.current) return
    selectAllRef.current.indeterminate = someSelected && !allSelected
  }, [selectionEnabled, someSelected, allSelected])

  const toggleOne = (id: T['id']) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleAllVisible = () => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      const shouldSelectAll = !visibleIds.every((id) => next.has(id))
      for (const id of visibleIds) {
        if (shouldSelectAll) next.add(id)
        else next.delete(id)
      }
      return next
    })
  }

  const handleBulkDelete = async () => {
    if (!onBulkDelete) return
    if (selectedCount === 0) return

    if (confirmBulkDelete) {
      const ok = window.confirm(`Delete ${selectedCount} selected item(s)?`)
      if (!ok) return
    }

    const ids = Array.from(selectedIds)
    const res = await onBulkDelete(ids)
    // Parent can return false to keep selections (e.g., while a custom modal is open).
    if (res !== false) setSelectedIds(new Set())
  }

  const handleBulkEdit = async () => {
    if (!onBulkEdit) return
    if (selectedCount === 0) return
    const ids = Array.from(selectedIds)
    await onBulkEdit(ids)
  }

  const colSpan = columns.length + (selectionEnabled ? 1 : 0) + (onEdit || onDelete ? 1 : 0)

  return (
    <div className="card">
      {title && (
        <div
          className={
            fitToScreen
              ? 'flex flex-wrap items-center justify-between gap-3 mb-6'
              : 'flex flex-wrap items-center justify-between gap-3 mb-6'
          }
        >
          <h2 className="text-2xl font-bold">{title}</h2>
          <div
            className={
              fitToScreen
                ? 'flex flex-wrap items-center justify-end gap-2'
                : 'flex flex-wrap items-center justify-end gap-2'
            }
          >
            {headerExtra}
            {onAdd && (
              <button
                onClick={onAdd}
                className="btn btn-primary flex items-center gap-2"
              >
                <Plus size={20} />
                Add New
              </button>
            )}
          </div>
        </div>
      )}

      {selectionEnabled && (
        <div
          className={
            fitToScreen
              ? 'flex flex-wrap items-center justify-between gap-3 mb-4'
              : 'flex flex-wrap items-center justify-between gap-3 mb-4'
          }
        >
          <div className={fitToScreen ? 'min-w-0 text-sm text-gray-600' : 'text-sm text-gray-600'}>
            {selectedCount > 0 ? `${selectedCount} selected` : bulkActionHint}
          </div>
          <div
            className={
              fitToScreen
                ? 'flex flex-wrap items-center justify-end gap-2'
                : 'flex flex-wrap items-center justify-end gap-2'
            }
          >
            {toolbarExtra}
            {onBulkEdit && (
              <button
                type="button"
                onClick={() => void handleBulkEdit()}
                className="btn btn-sm btn-edit btn-bulk-action flex items-center gap-1"
                disabled={isLoading || selectedCount === 0}
                title="Edit All"
              >
                <Edit2 size={14} />
                Edit All
              </button>
            )}
            {onBulkDelete && (
              <button
                type="button"
                onClick={() => void handleBulkDelete()}
                className="btn btn-sm btn-danger btn-bulk-action flex items-center gap-1"
                disabled={isLoading || selectedCount === 0}
                title="Delete All"
              >
                <Trash2 size={14} />
                Delete All
              </button>
            )}
          </div>
        </div>
      )}

      <div className="overflow-x-auto -mx-4 px-4 sm:mx-0 sm:px-0">
        <table
          className={
            (fitToScreen ? 'w-full min-w-full' : 'w-full min-w-max')
            + (fixedLayout ? ' table-fixed' : ' table-auto')
          }
        >
          <colgroup>
            {selectionEnabled && <col style={{ width: '48px' }} />}
            {columns.map((col) => (
              <col key={String(col.key)} style={col.width ? { width: col.width } : undefined} />
            ))}
            {(onEdit || onDelete) && (
              <col
                style={
                  actionsColumnWidth
                    ? { width: actionsColumnWidth }
                    : rowActionsIconOnly
                      ? { width: '120px' }
                      : { width: '1%' }
                }
              />
            )}
          </colgroup>
          <thead>
            <tr className="border-b border-gray-200 bg-gray-50">
              {selectionEnabled && (
                <th className="px-3 sm:px-4 py-3 text-left text-sm font-semibold text-gray-700 whitespace-nowrap" style={{ width: '48px' }}>
                  <input
                    ref={selectAllRef}
                    type="checkbox"
                    checked={allSelected}
                    onChange={toggleAllVisible}
                    aria-label="Select all"
                    className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
                  />
                </th>
              )}
              {columns.map((col) => (
                <th
                  key={String(col.key)}
                  className={
                    (fitToScreen
                      ? 'px-4 py-3 text-left text-sm font-semibold text-gray-700'
                      : 'px-3 sm:px-6 py-3 text-left text-sm font-semibold text-gray-700')
                    + (nowrapHeaders ? ' whitespace-nowrap' : '')
                  }
                  style={{ width: col.width }}
                >
                  {col.header}
                </th>
              ))}
              {(onEdit || onDelete) && (
                <th
                  className={(() => {
                    if (fitToScreen) {
                      return resolvedActionsAlign === 'right'
                        ? 'px-4 py-3 text-right text-sm font-semibold text-gray-700'
                        : 'px-4 py-3 text-left text-sm font-semibold text-gray-700'
                    }
                    return resolvedActionsAlign === 'right'
                      ? 'px-3 sm:px-6 py-3 text-right text-sm font-semibold text-gray-700'
                      : 'px-3 sm:px-6 py-3 text-left text-sm font-semibold text-gray-700'
                  })() + (nowrapHeaders ? ' whitespace-nowrap' : '')}
                >
                  {actionsHeader}
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {isLoading ? (
              <tr>
                <td
                  colSpan={colSpan}
                  className="px-3 sm:px-6 py-4 text-center text-gray-500"
                >
                  Loading...
                </td>
              </tr>
            ) : data.length === 0 ? (
              <tr>
                <td
                  colSpan={colSpan}
                  className="px-3 sm:px-6 py-4 text-center text-gray-500"
                >
                  No data available
                </td>
              </tr>
            ) : (
              paginatedData.map((row) => (
                <tr
                  key={row.id}
                  className="border-b border-gray-100 hover:bg-gray-50 transition"
                >
                  {selectionEnabled && (
                    <td className="px-3 sm:px-4 py-4 text-sm">
                      <input
                        type="checkbox"
                        checked={selectedIds.has(row.id)}
                        onChange={() => toggleOne(row.id)}
                        aria-label={`Select row ${String(row.id)}`}
                        className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
                      />
                    </td>
                  )}
                  {columns.map((col) => (
                    <td
                      key={String(col.key)}
                      className={fitToScreen ? 'px-3 sm:px-4 py-4 text-sm text-gray-900' : 'px-3 sm:px-6 py-4 text-sm text-gray-900'}
                      style={{ width: col.width }}
                    >
                      {col.render
                        ? col.render(row[col.key], row)
                        : String(row[col.key] || '-')}
                    </td>
                  ))}
                  {(onEdit || onDelete) && (
                    <td className={(fitToScreen ? 'px-3 sm:px-4 py-4 text-sm' : 'px-3 sm:px-6 py-4 text-sm') + (rowActionsIconOnly ? ' whitespace-nowrap' : '')}>
                      <div
                        className={(() => {
                          if (fitToScreen) {
                            if (rowActionsIconOnly) {
                              return resolvedActionsAlign === 'right'
                                ? 'flex flex-nowrap items-center justify-end gap-2'
                                : 'flex flex-nowrap items-center justify-start gap-2'
                            }
                            return resolvedActionsAlign === 'right'
                              ? 'flex flex-wrap items-center justify-end gap-2'
                              : 'flex flex-wrap items-center justify-start gap-2'
                          }
                          return resolvedActionsAlign === 'right'
                            ? 'flex items-center justify-end gap-2'
                            : 'flex gap-2'
                        })()}
                      >
                        {(() => {
                          if (!onEdit) return null
                          const allowed = canEditRow ? Boolean(canEditRow(row)) : true
                          if (allowed) {
                            return (
                              <button
                                onClick={() => onEdit(row)}
                                className={
                                  rowActionsIconOnly
                                    ? 'btn btn-sm bg-transparent text-[var(--color-edit)] inline-flex items-center justify-center hover:bg-gray-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-edit)] focus-visible:ring-offset-2'
                                    : 'btn btn-sm btn-edit flex items-center gap-1'
                                }
                                title="Edit"
                                aria-label="Edit"
                              >
                                <Edit2 size={16} />
                                {!rowActionsIconOnly && 'Edit'}
                              </button>
                            )
                          }

                          const reason = getEditDisabledReason ? getEditDisabledReason(row) : ''
                          const disabledClasses = rowActionsIconOnly
                            ? 'btn btn-sm bg-transparent text-[var(--color-edit)] inline-flex items-center justify-center opacity-50 cursor-not-allowed'
                            : 'btn btn-sm btn-edit flex items-center gap-1 opacity-50 cursor-not-allowed'

                          return (
                            <button
                              type="button"
                              disabled
                              className={disabledClasses}
                              title={reason || 'Edit is not available for this row'}
                              aria-label="Edit (disabled)"
                            >
                              <Edit2 size={16} />
                              {!rowActionsIconOnly && 'Edit'}
                            </button>
                          )
                        })()}
                        {(() => {
                          if (!onDelete) return null
                          const allowed = canDeleteRow ? Boolean(canDeleteRow(row)) : true
                          if (allowed) {
                            return (
                              <button
                                onClick={() => {
                                  if (!confirmDelete) {
                                    onDelete(row.id)
                                    return
                                  }

                                  if (window.confirm('Are you sure you want to delete this item?')) onDelete(row.id)
                                }}
                                className={
                                  rowActionsIconOnly
                                    ? 'btn btn-sm bg-transparent text-[var(--color-error)] inline-flex items-center justify-center hover:bg-gray-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-error)] focus-visible:ring-offset-2'
                                    : 'btn btn-sm btn-danger flex items-center gap-1'
                                }
                                title="Delete"
                                aria-label="Delete"
                              >
                                <Trash2 size={16} />
                                {!rowActionsIconOnly && 'Delete'}
                              </button>
                            )
                          }

                          const reason = getDeleteDisabledReason ? getDeleteDisabledReason(row) : ''
                          const disabledClasses = rowActionsIconOnly
                            ? 'btn btn-sm bg-transparent text-[var(--color-error)] inline-flex items-center justify-center opacity-50 cursor-not-allowed'
                            : 'btn btn-sm btn-danger flex items-center gap-1 opacity-50 cursor-not-allowed'

                          return (
                            <button
                              type="button"
                              disabled
                              className={disabledClasses}
                              title={reason || 'Delete is not available for this row'}
                              aria-label="Delete (disabled)"
                            >
                              <Trash2 size={16} />
                              {!rowActionsIconOnly && 'Delete'}
                            </button>
                          )
                        })()}
                      </div>
                    </td>
                  )}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* Pagination Controls */}
      {totalPages > 1 && (
        <div className="flex items-center justify-between mt-4 px-2">
          <div className="text-sm text-gray-600">
            Showing {startIndex + 1}–{endIndex} of {totalItems} items
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
              disabled={currentPage === 1}
              className="btn btn-sm btn-secondary flex items-center gap-1 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <ChevronLeft size={16} />
              Prev
            </button>
            <span className="text-sm text-gray-700">
              Page {currentPage} of {totalPages}
            </span>
            <button
              type="button"
              onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
              disabled={currentPage === totalPages}
              className="btn btn-sm btn-secondary flex items-center gap-1 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              Next
              <ChevronRight size={16} />
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
