/**
 * @file "Send to Premiere timeline" wherever ComfyUI shows a video
 * (PROTOCOL.md §10.7). Three places, one action:
 *
 *   - a node: ComfyUI's own `getNodeMenuItems` hook. ComfyUI lists hook entries
 *     below Delete, often out of view, so it is also shown at the top;
 *   - the assets panel (Generated/Imported) and the job history: ComfyUI
 *     offers no hook there, so the entry is added to its menu as it opens;
 *   - any other video (lightbox, asset details): a small menu of our own, only
 *     when ComfyUI did not handle the right-click itself. Shift + right-click
 *     still gives the browser's menu.
 *
 * Nothing here may throw into ComfyUI's own menus: if the markup it looks for
 * changes, the entry is missing and everything else keeps working.
 */

import { app } from '../../../scripts/app.js'
import { basename, postJson, toast, warn } from './api.js'
import { refFromDragData, refFromVideo, refsFromNode, uniqueRefs } from './media_refs.js'

const INJECTED = 'data-cprb-send'
/** The sibling Photoshop pack's mark: never copy its entry as a model. */
const SIBLING_INJECTED = 'data-cpsb-entry'
const CARD = '[data-asset-id], [data-job-id], [draggable="true"]'
const NODE = '[data-node-id]'

/** How long to look for ComfyUI's menu after the click that opens it. */
const MENU_WATCH_MS = 600

/** Only say "Sending…" when it is slow enough to wonder. */
const SENDING_TOAST_DELAY_MS = 800

function menuLabel(refs) {
  // The assets panel only keeps the cards near the visible ones on the page,
  // so part of a long selection can be out of reach: say so.
  if (refs.partial) {
    return `Send ${refs.length} clip${refs.length > 1 ? 's' : ''} in view to Premiere timeline`
  }
  return refs.length > 1
    ? `Send ${refs.length} clips to Premiere timeline`
    : 'Send to Premiere timeline'
}

/* ------------------------------- sending ------------------------------- */

const OUTCOMES = {
  timeline: { severity: 'success', summary: 'On the Premiere timeline', life: 4000 },
  bin: { severity: 'warn', summary: 'In the Premiere bin, not on the timeline', life: 10000 },
  unconfirmed: { severity: 'warn', summary: 'Sent, but not confirmed by Premiere', life: 10000 },
  failed: { severity: 'error', summary: 'Premiere could not import it', life: 15000 },
  not_sent: { severity: 'error', summary: 'Not sent to Premiere', life: 15000 }
}

/** One toast per outcome, so a mixed batch says which clips need attention. */
function reportResults(results) {
  for (const [status, look] of Object.entries(OUTCOMES)) {
    const matching = results.filter((r) => r?.status === status)
    if (!matching.length) continue
    toast({
      ...look,
      detail: matching
        .map((r) => {
          const name = r.filename || basename(r.path)
          return r.detail ? `${name}: ${r.detail}` : name
        })
        .join('\n')
    })
  }
}

export async function sendToTimeline(refs) {
  if (!refs?.length) return
  const names = refs.map((ref) => ref.filename).join(', ')
  const slow = setTimeout(
    () => toast({ severity: 'info', summary: 'Sending to Premiere…', detail: names, life: 3000 }),
    SENDING_TOAST_DELAY_MS
  )
  try {
    const { results } = await postJson('/cprb/send_media', { items: refs })
    reportResults(results)
  } catch (error) {
    warn('send to Premiere failed', error)
    toast({
      severity: 'error',
      summary: 'Not sent to Premiere',
      detail: error?.message || String(error),
      life: 10000
    })
  } finally {
    clearTimeout(slow)
  }
}

/* -------------------------- what was clicked --------------------------- */

/** The video under the pointer, even beneath an overlay. */
function videoAt(event) {
  const stack = document.elementsFromPoint(event.clientX, event.clientY)
  return stack.find((el) => el instanceof HTMLVideoElement) ?? null
}

function refFromCard(card) {
  const video = card.querySelector('video')
  if (!video && !card.hasAttribute('data-asset-id')) return null
  return refFromDragData(card) || refFromVideo(video)
}

/** How many assets ComfyUI has selected, on the page or not. There is no public
 * way to ask, so this is 0 if a future version moves it. */
function selectedAssetCount() {
  try {
    const vue = document.getElementById('vue-app')?.__vue_app__
    const pinia = vue?.config.globalProperties.$pinia
    return pinia?._s.get('assetSelection')?.selectedCount || 0
  } catch {
    return 0
  }
}

/** A right-click on one of several selected cards means all of them, as it
 * does for ComfyUI's own entries. In the order shown. */
function refsFromCard(card) {
  if (card.dataset.selected !== 'true') return uniqueRefs([refFromCard(card)])
  const selected = document.querySelectorAll('[data-asset-id][data-selected="true"]')
  const refs = uniqueRefs([...selected].map(refFromCard))
  refs.partial = selectedAssetCount() > selected.length
  return refs
}

/** The video right-clicked inside a node, so a node showing several sends the
 * one that was pointed at. */
let clickedInNode = null

/* ---------------------------- node menu hook --------------------------- */

/** ComfyUI's `getNodeMenuItems` extension hook. */
export function nodeMenuItems(node) {
  try {
    const clicked = clickedInNode?.nodeId === String(node?.id) ? clickedInNode.ref : null
    let refs = clicked ? [clicked] : refsFromNode(node, app.nodeOutputs)
    // A preview drawn by something else, such as one shown on a subgraph node.
    if (!refs.length) {
      const videos = document.querySelectorAll(`[data-node-id="${CSS.escape(node.id)}"] video`)
      refs = uniqueRefs([...videos].map(refFromVideo))
    }
    if (!refs.length) return []
    const label = menuLabel(refs)
    watchForMenu((menu) => moveToTop(menu, label))
    return [null, { content: label, callback: () => void sendToTimeline(refs) }]
  } catch (error) {
    warn('node menu entry failed', error)
    return []
  }
}

/* ------------------------ ComfyUI's asset menus ------------------------ */

/** Reka UI menus (current frontends) and PrimeVue ones (older frontends). */
function openMenu() {
  const menus = document.querySelectorAll(
    `[role="menu"][data-state="open"]:not([${INJECTED}]), .p-contextmenu`
  )
  return menus[menus.length - 1] ?? null
}

/** Closes ComfyUI's menu the way a click elsewhere on the page does. */
function dismissMenu() {
  for (const type of ['pointerdown', 'mousedown', 'click']) {
    document.body.dispatchEvent(new MouseEvent(type, { bubbles: true }))
  }
}

/** Relabels a copy of one of the menu's own entries, so it looks native. */
function relabel(entry, label) {
  const walker = document.createTreeWalker(entry, NodeFilter.SHOW_TEXT)
  let done = false
  while (walker.nextNode()) {
    if (!walker.currentNode.nodeValue.trim()) continue
    walker.currentNode.nodeValue = done ? '' : label
    done = true
  }
  const icon = entry.querySelector('i, .p-contextmenu-item-icon')
  if (icon) icon.className = 'pi pi-send'
}

/** Puts an entry of ours at the top of one of ComfyUI's menus. */
function addToMenu(menu, label, action) {
  const entries = [...menu.querySelectorAll('[role="menuitem"]')]
  const model = entries.find(
    (el) =>
      !el.hasAttribute(SIBLING_INJECTED) &&
      !el.hasAttribute('data-disabled') &&
      el.getAttribute('aria-disabled') !== 'true' &&
      !el.hasAttribute('aria-haspopup')
  )
  if (!model) return
  const entry = model.cloneNode(true)
  for (const name of ['id', 'data-reka-collection-item', 'data-highlighted']) {
    entry.removeAttribute(name)
  }
  entry.setAttribute(INJECTED, '')
  entry.setAttribute('aria-label', label)
  relabel(entry, label)
  entry.addEventListener('pointerenter', () => entry.setAttribute('data-highlighted', ''))
  entry.addEventListener('pointerleave', () => entry.removeAttribute('data-highlighted'))
  entry.addEventListener('click', (event) => {
    event.preventDefault()
    event.stopPropagation()
    action()
  })
  model.before(entry)
}

/** Shows the hook's own entry first in the node menu. It stays in place,
 * hidden, and does the work, so ComfyUI closes its menu as usual. */
function moveToTop(menu, label) {
  const official = [...menu.querySelectorAll('[role="menuitem"]')].find(
    (el) => el.textContent.trim() === label
  )
  if (!official) return
  addToMenu(menu, label, () => official.click())
  if (!menu.querySelector(`[${INJECTED}]`)) return
  const line = official.previousElementSibling
  for (const el of [official, line?.matches('[role="separator"]') ? line : null]) {
    if (el) el.style.display = 'none'
  }
}

let watchToken = 0

/** Runs `decorate` on the menu this click opens. The menu mounts a frame or two
 * later, and an old one may still be closing, so keep looking for a moment. */
function watchForMenu(decorate) {
  const token = ++watchToken
  for (const stale of document.querySelectorAll(`[role="menuitem"][${INJECTED}]`)) stale.remove()
  if (!decorate) return
  const deadline = performance.now() + MENU_WATCH_MS
  const look = () => {
    if (token !== watchToken || performance.now() > deadline) return
    try {
      const menu = openMenu()
      if (menu && !menu.querySelector(`[${INJECTED}]`)) decorate(menu)
    } catch (error) {
      warn('could not add the Premiere entry to the menu', error)
      return
    }
    requestAnimationFrame(look)
  }
  requestAnimationFrame(look)
}

/** Capture phase: runs before ComfyUI opens its menu. */
function onPress(event) {
  try {
    const target = event.target
    if (!(target instanceof Element) || target.closest('[role="menu"]')) return
    if (event.type === 'contextmenu') clickedInNode = null
    const nodeEl = target.closest(NODE)
    if (nodeEl) {
      const ref = event.type === 'contextmenu' ? refFromVideo(videoAt(event)) : null
      if (ref) clickedInNode = { nodeId: nodeEl.dataset.nodeId, ref }
      return
    }
    const card = target.closest(CARD)
    // A left click opens the same menu only from a card's "…" button.
    if (event.type === 'click' && !(card && target.closest('button'))) return
    const refs = card ? refsFromCard(card) : []
    watchForMenu(
      refs.length
        ? (menu) =>
            addToMenu(menu, menuLabel(refs), () => {
              dismissMenu()
              void sendToTimeline(refs)
            })
        : null
    )
  } catch (error) {
    warn('could not read the clicked media', error)
  }
}

/* ------------------------ videos with no menu -------------------------- */

let ownMenu = null

function closeOwnMenu() {
  ownMenu?.remove()
  ownMenu = null
}

function openOwnMenu(event, video, ref) {
  closeOwnMenu()
  const menu = document.createElement('div')
  menu.setAttribute('role', 'menu')
  menu.setAttribute(INJECTED, '')
  Object.assign(menu.style, {
    position: 'fixed',
    inset: 'auto',
    margin: '0',
    left: `${event.clientX}px`,
    top: `${event.clientY}px`,
    zIndex: '100000',
    minWidth: '12rem',
    padding: '4px',
    border: '1px solid var(--border-color, #4e4e4e)',
    borderRadius: '8px',
    background: 'var(--comfy-menu-bg, #353535)',
    color: 'var(--input-text, #ddd)',
    boxShadow: '0 4px 16px rgba(0, 0, 0, 0.5)',
    font: '14px/1.4 Inter, Arial, sans-serif',
    pointerEvents: 'auto'
  })
  const add = (label, action) => {
    const item = document.createElement('button')
    item.type = 'button'
    item.setAttribute('role', 'menuitem')
    item.textContent = label
    Object.assign(item.style, {
      display: 'block',
      width: '100%',
      padding: '6px 12px',
      border: '0',
      borderRadius: '6px',
      background: 'transparent',
      color: 'inherit',
      font: 'inherit',
      textAlign: 'left',
      cursor: 'pointer'
    })
    const highlight = (on) => () => {
      item.style.background = on ? 'var(--comfy-input-bg, #222)' : 'transparent'
    }
    item.addEventListener('pointerenter', highlight(true))
    item.addEventListener('pointerleave', highlight(false))
    item.addEventListener('focus', highlight(true))
    item.addEventListener('blur', highlight(false))
    item.addEventListener('click', (clickEvent) => {
      clickEvent.stopPropagation()
      closeOwnMenu()
      action()
    })
    menu.append(item)
  }
  add(menuLabel([ref]), () => void sendToTimeline([ref]))
  // The browser's own menu is not shown here, so keep the entry people use it for.
  add('Save video as…', () => {
    const link = document.createElement('a')
    link.href = video.currentSrc || video.src
    link.download = ref.filename
    link.click()
  })
  // Inside the dialog, or the dialog takes a click on the menu as a click
  // outside and closes; in the top layer, or the dialog's own transform or
  // clipping would misplace it.
  ;(video.closest('[role="dialog"]') ?? document.body).append(menu)
  if (menu.showPopover) {
    menu.popover = 'manual'
    menu.showPopover()
  }
  const { width, height } = menu.getBoundingClientRect()
  menu.style.left = `${Math.max(0, Math.min(event.clientX, innerWidth - width - 8))}px`
  menu.style.top = `${Math.max(0, Math.min(event.clientY, innerHeight - height - 8))}px`
  ownMenu = menu
  menu.querySelector('button').focus()
}

/** Bubble phase on window: only reached when nothing else took the click. */
function onUnhandledContextMenu(event) {
  try {
    if (event.defaultPrevented || event.shiftKey || openMenu()) return
    const video = videoAt(event)
    const ref = refFromVideo(video)
    if (!ref) return
    event.preventDefault()
    openOwnMenu(event, video, ref)
  } catch (error) {
    warn('could not open the Premiere menu', error)
  }
}

/** Called once from the extension's setup. */
export function initSendMedia() {
  window.addEventListener('contextmenu', onPress, true)
  window.addEventListener('click', onPress, true)
  window.addEventListener('contextmenu', onUnhandledContextMenu)
  window.addEventListener(
    'pointerdown',
    (event) => {
      if (ownMenu && !ownMenu.contains(event.target)) closeOwnMenu()
    },
    true
  )
  window.addEventListener(
    'keydown',
    (event) => {
      if (!ownMenu || event.key !== 'Escape') return
      event.stopPropagation()
      closeOwnMenu()
    },
    true
  )
}
