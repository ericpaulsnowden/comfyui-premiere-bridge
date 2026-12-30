/**
 * @file Works out which video a node, card or element is showing, as ComfyUI's
 * own `{filename, subfolder, type}` reference (PROTOCOL.md §10.7). Kept
 * import-free so it can be unit-tested under plain Node
 * (tests/test_media_refs_js.py).
 */

/** Same list as `cprb/quick_send.py` VIDEO_EXTENSIONS. */
export const VIDEO_EXTENSIONS = [
  '.mp4', '.mov', '.m4v', '.webm', '.mkv', '.avi', '.mxf', '.mpg', '.mpeg'
]

/** The folders the server accepts. VideoHelperSuite also uses `path`, for a
 * file anywhere on disk; that is not a ComfyUI media reference. */
const TYPES = ['output', 'input', 'temp']

/** ComfyUI's drag payload for a card in the assets panel. */
const MIME_ASSET_INFO = 'application/x-comfy-asset-info'

/** @returns {{filename: string, subfolder: string, type: string}|null} */
export function toVideoRef(item) {
  const filename = item?.filename
  if (typeof filename !== 'string') return null
  const lower = filename.toLowerCase()
  if (!VIDEO_EXTENSIONS.some((ext) => lower.endsWith(ext))) return null
  const type = item.type || 'output'
  if (!TYPES.includes(type)) return null
  return { filename, subfolder: item.subfolder || '', type }
}

/** The video behind a ComfyUI `/view` URL (or VideoHelperSuite's `/viewvideo`). */
export function refFromUrl(url) {
  if (!url) return null
  try {
    const { pathname, searchParams } = new URL(url, 'http://comfy.invalid')
    if (!/\/view(video)?$/.test(pathname)) return null
    return toVideoRef(Object.fromEntries(searchParams))
  } catch {
    return null
  }
}

export function uniqueRefs(refs) {
  const seen = new Set()
  return refs.filter((ref) => {
    if (!ref) return false
    const key = JSON.stringify([ref.type, ref.subfolder, ref.filename])
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

/** Every video in one node's output. Core puts them under `images`,
 * VideoHelperSuite under `gifs`; other packs pick their own key. */
export function refsFromOutput(output) {
  if (!output || typeof output !== 'object') return []
  return uniqueRefs(Object.values(output).filter(Array.isArray).flat().map(toVideoRef))
}

/**
 * Every video a node is showing.
 * @param {object} node
 * @param {Record<string, object>} nodeOutputs - `app.nodeOutputs`, keyed by node
 *   id, or `<subgraph id>:<node id>` for a node inside a subgraph.
 */
export function refsFromNode(node, nodeOutputs) {
  if (!node) return []
  const graph = node.graph
  const inSubgraph = !!graph?.rootGraph && graph.rootGraph !== graph
  const key = inSubgraph ? `${graph.id}:${node.id}` : String(node.id)
  const fromOutput = refsFromOutput(nodeOutputs?.[key])
  if (fromOutput.length) return fromOutput
  // The classic canvas keeps its own <video>; VideoHelperSuite restores its
  // preview from a widget when a saved workflow is reopened.
  const vhs = node.widgets?.find((w) => w?.name === 'videopreview')?.value?.params
  return uniqueRefs([refFromVideo(node.videoContainer?.querySelector?.('video')), toVideoRef(vhs)])
}

/** The video a `<video>` element plays. */
export function refFromVideo(video) {
  if (!video) return null
  return (
    refFromUrl(video.currentSrc) ||
    refFromUrl(video.src) ||
    refFromUrl(video.querySelector?.('source')?.src)
  )
}

/**
 * The video in ComfyUI's drag payload. Its `media_url` is what the card plays;
 * its `type` field is a guess that calls an input clip listed among a job's
 * outputs an output, so it only decides when the URL names no file.
 */
export function refFromAssetInfo(info) {
  return refFromUrl(info?.media_url) || toVideoRef(info)
}

/**
 * The video a draggable card stands for, read from the data the card itself
 * puts on a drag: ComfyUI's one contract naming the FILE rather than a
 * thumbnail, and the same in the grid and the list.
 */
export function refFromDragData(card) {
  try {
    const dataTransfer = new DataTransfer()
    card.dispatchEvent(new DragEvent('dragstart', { dataTransfer, cancelable: true }))
    const info = dataTransfer.getData(MIME_ASSET_INFO)
    return info ? refFromAssetInfo(JSON.parse(info)) : null
  } catch {
    return null
  }
}
