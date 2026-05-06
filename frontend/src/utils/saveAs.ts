type FilePickerAcceptType = {
	description?: string
	accept: Record<string, string[]>
}

type SaveFilePickerOptions = {
	suggestedName?: string
	types?: FilePickerAcceptType[]
	excludeAcceptAllOption?: boolean
}

type FileSystemWritableFileStream = WritableStream & {
	write: (data: Blob | BufferSource | string) => Promise<void>
	close: () => Promise<void>
}

type FileSystemFileHandle = {
	createWritable: () => Promise<FileSystemWritableFileStream>
}

declare global {
	interface Window {
		showSaveFilePicker?: (options?: SaveFilePickerOptions) => Promise<FileSystemFileHandle>
	}
}

export type SaveTarget =
	| { kind: 'fs'; handle: FileSystemFileHandle }
	| { kind: 'anchor'; filename: string }

const isAbortError = (err: unknown) => {
	const name = (err as any)?.name
	return name === 'AbortError'
}

export const chooseSaveTarget = async (opts: {
	suggestedName: string
	types?: FilePickerAcceptType[]
}): Promise<SaveTarget | null> => {
	const suggestedName = String(opts.suggestedName || 'download').trim() || 'download'

	if (typeof window !== 'undefined' && typeof window.showSaveFilePicker === 'function') {
		try {
			const handle = await window.showSaveFilePicker({
				suggestedName,
				types: opts.types,
			})
			return { kind: 'fs', handle }
		} catch (err) {
			// User canceled the dialog.
			if (isAbortError(err)) return null
			// Some browsers expose the function but disallow it (non-secure context, policy, etc.).
			// Fall back to the prompt+anchor approach.
		}
	}

	const filename = window.prompt('Filename', suggestedName)
	if (!filename) return null
	return { kind: 'anchor', filename }
}

export const saveBlobToTarget = async (blob: Blob, target: SaveTarget) => {
	if (target.kind === 'fs') {
		const writable = await target.handle.createWritable()
		try {
			await writable.write(blob)
		} finally {
			await writable.close()
		}
		return
	}

	const url = window.URL.createObjectURL(blob)
	const link = document.createElement('a')
	link.href = url
	link.download = target.filename
	document.body.appendChild(link)
	link.click()
	link.remove()
	window.URL.revokeObjectURL(url)
}
