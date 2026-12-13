/** Desktop drag-and-drop collection shared by the import dialog and the
 * workspace-wide drop target. Directories are walked recursively through the
 * FileSystemEntry API so dropped folders keep their relative paths. */

/**
 * One file waiting to be imported. Its bytes are read only when the upload
 * asks for them: a picked or dropped file is already on disk, and a file inside
 * a zip archive is inflated then (see `archives.ts`), so an unchanged file the
 * server does not request is never read at all.
 */
export interface StagedFile {
  relativePath: string
  size: number
  lastModified: number
  type: string
  read: () => Promise<Blob>
}

export function stagedFromFile(file: File, relativePath = file.name): StagedFile {
  return {
    relativePath,
    size: file.size,
    lastModified: file.lastModified,
    type: file.type,
    read: () => Promise.resolve(file),
  }
}

async function walk(entry: FileSystemEntry, prefix: string, out: StagedFile[]): Promise<void> {
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject))
    out.push(stagedFromFile(file, `${prefix}${entry.name}`))
    return
  }
  if (!entry.isDirectory) return
  const reader = (entry as FileSystemDirectoryEntry).createReader()
  // readEntries returns results in batches (Chromium caps at 100 per call).
  for (;;) {
    const children = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject))
    if (!children.length) break
    for (const child of children) await walk(child, `${prefix}${entry.name}/`, out)
  }
}

export function dragHasFiles(event: DragEvent): boolean {
  return Array.from(event.dataTransfer?.types ?? []).includes('Files')
}

export async function collectDroppedFiles(event: DragEvent): Promise<StagedFile[]> {
  const transfer = event.dataTransfer
  if (!transfer) return []
  // webkitGetAsEntry must be read synchronously for every item before the
  // first await invalidates the DataTransferItemList.
  const entries = Array.from(transfer.items ?? [])
    .filter((item) => item.kind === 'file')
    .map((item) => item.webkitGetAsEntry?.() ?? null)
  const out: StagedFile[] = []
  if (entries.some(Boolean)) {
    for (const entry of entries) if (entry) await walk(entry, '', out)
    return out
  }
  return Array.from(transfer.files ?? []).map((file) => stagedFromFile(file))
}

/** The workspace owns desktop drops. The active Files view can route them to
 * the working-file uploader without competing with the window listener. */
export interface BrowserDrop {
  label: string
  receive: (files: StagedFile[], folder?: string) => void
}

export function splitDrop(files: StagedFile[]) {
  const sources: StagedFile[] = []
  const working: StagedFile[] = []
  const ambiguous: StagedFile[] = []
  for (const file of files) {
    if (/\.json$/i.test(file.relativePath)) working.push(file)
    else if (/\.(md|markdown|txt)$/i.test(file.relativePath)) ambiguous.push(file)
    else sources.push(file)
  }
  return { sources, working, ambiguous }
}
