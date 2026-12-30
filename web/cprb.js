/**
 * @file Entry point for the comfyui-premiere-bridge frontend extension
 * (PROTOCOL.md §7). Tier 1's only graph behavior is the §7.3 file bar
 * (Browse… and Open folder, the same pair on both PremiereLoadTimeline/
 * PremiereSaveTimeline nodes since 2026-07-20), attached from
 * `nodeCreated`; everything else
 * is the About badge, the version-mismatch settings section, the two
 * websocket-event relays registered in `setup()` (§10.6's send-to-Premiere
 * toasts and §11's export_ready → source-node relay), matching the cpsb
 * pattern, and §10.7's "Send to Premiere timeline" menu entries.
 */

import { app } from '../../scripts/app.js'
import { FRONTEND_VERSION, warn } from './cprb/api.js'
import { SETTINGS, initSettings } from './cprb/settings.js'
import { attachNodeUi, migrateSegmentSocketNames } from './cprb/nodes.js'
import { initSendResultToasts } from './cprb/send_result.js'
import { initPremiereSourceRelay } from './cprb/premiere_source.js'
import { initSendMedia, nodeMenuItems } from './cprb/send_media.js'

const REPO_URL = 'https://github.com/ericpaulsnowden/comfyui-premiere-bridge'

app.registerExtension({
  name: 'cprb.PremiereBridge',
  settings: SETTINGS,
  aboutPageBadges: [
    {
      label: `Premiere Bridge v${FRONTEND_VERSION}`,
      url: REPO_URL,
      icon: 'pi pi-github'
    }
  ],

  async setup() {
    try {
      await initSettings()
    } catch (error) {
      warn('initSettings failed', error)
    }
    // Independent of initSettings: a backend that's unreachable at load
    // (so the version fetch above failed) must still get its Send-to-
    // Premiere toasts once it comes back — PROTOCOL.md §10.6.
    try {
      initSendResultToasts()
    } catch (error) {
      warn('initSendResultToasts failed', error)
    }
    // M2's return direction (PROTOCOL.md §11): the Premiere panel's
    // "Frame/Clip → ComfyUI" buttons arrive here as `cprb.export_ready`.
    // Registered independently for the same reason as above — a failure in
    // either relay must not cost the user the other one.
    try {
      initPremiereSourceRelay()
    } catch (error) {
      warn('initPremiereSourceRelay failed', error)
    }
    // "Send to Premiere timeline" on videos outside the graph (§10.7).
    try {
      initSendMedia()
    } catch (error) {
      warn('initSendMedia failed', error)
    }
  },

  /** "Send to Premiere timeline" on a node showing a video (§10.7). */
  getNodeMenuItems(node) {
    return nodeMenuItems(node)
  },

  /**
   * Fires once per node instance. `attachNodeUi` is itself a no-op (and
   * never throws) for any node that isn't PremiereLoadTimeline/
   * PremiereSaveTimeline (PROTOCOL.md §7.3) — wrapped here too, belt and
   * suspenders, matching this file's `setup()` above.
   */
  /**
   * Fires with the raw workflow JSON before configure(): pre-v0.13.0 saves
   * carry socket name `shots`, which would silently drop the wire against
   * the renamed definition — the migration rewrites them first.
   */
  beforeConfigureGraph(graphData) {
    try {
      migrateSegmentSocketNames(graphData)
    } catch (error) {
      warn('migrateSegmentSocketNames failed', error)
    }
  },

  nodeCreated(node) {
    try {
      attachNodeUi(node)
    } catch (error) {
      warn('attachNodeUi failed', error)
    }
  }
})
