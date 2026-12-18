import { createRouter, createWebHistory } from 'vue-router'
import { loadIdentity, setSessionLostHandler, useSession } from './composables/useSession'

const HomeView = () => import('./views/HomeView.vue')
const LoginView = () => import('./views/LoginView.vue')
const WorkspaceView = () => import('./views/WorkspaceView.vue')
const EngagementRecordView = () => import('./views/EngagementRecordView.vue')
const AuditFileView = () => import('./views/AuditFileView.vue')
const RcmRowView = () => import('./views/RcmRowView.vue')
const WorkbenchView = () => import('./views/WorkbenchView.vue')
const DebugView = () => import('./views/DebugView.vue')
const PlanWorkspaceView = () => import('./views/PlanWorkspaceView.vue')
const AdminView = () => import('./views/AdminView.vue')

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'home', component: HomeView },
    { path: '/admin', name: 'admin', component: AdminView, meta: { admin: true } },
    { path: '/login', name: 'login', component: LoginView, meta: { anonymous: true } },
    {
      path: '/invite/:token',
      name: 'invite',
      component: LoginView,
      props: true,
      meta: { anonymous: true },
    },
    { path: '/workspace/:id/debug', name: 'debug', component: DebugView, props: true },
    { path: '/plan/:id', name: 'audit-plan', component: PlanWorkspaceView, props: true },
    {
      path: '/workspace/:id',
      component: WorkspaceView,
      props: true,
      children: [
        // The engagement record is the landing surface; the chat has its own
        // path. Both keep the shell, so the assistant drawer rides along.
        { path: '', name: 'workspace', component: EngagementRecordView, props: true },
        // The assistant is no longer a place: `/console` lands on the record
        // with the panel expanded, so every existing link still arrives at the
        // same thing — the thread at full width, over a page it can go back to.
        {
          path: 'console',
          redirect: to => ({
            path: `/workspace/${to.params.id}`,
            query: { ...to.query, assistant: 'full' },
          }),
        },
        { path: 'bench/:section', name: 'workspace-bench', component: WorkbenchView, props: true },
        // Preserve old bookmarks, including citations and assistant links.
        {
          path: 'bench/documents', alias: 'bench',
          redirect: to => ({ path: `/workspace/${to.params.id}/files`, query: { ...to.query, scope: 'sources' } }),
        },
        // One RCM row as a page. It sits under the matrix's own section rather
        // than beside it, so the path reads as what it is; the matrix keeps
        // `?rcm=` for the drawer, which is a state of the matrix rather than a
        // place of its own.
        {
          path: 'coverage/:rowId',
          name: 'workspace-rcm-row',
          component: RcmRowView,
          props: true,
        },
        // Work products sit directly under the workspace. They were grouped
        // under `file/` while the audit file was a surface with its own rail;
        // the record is the index now, so the grouping named nothing a reader
        // could see. This wildcard is matched last: every static sibling above
        // outranks it, and `AuditFileView` sends a section it does not answer
        // for back to the first one.
        { path: ':section', name: 'workspace-file', component: AuditFileView, props: true },
      ],
    },
  ],
})

/**
 * Establish the session before anything renders.
 *
 * In single-user mode this resolves to the local account and never redirects,
 * so the local-first product keeps behaving exactly as it did. In multi-user
 * mode an anonymous visitor is sent to the login screen with the route they
 * wanted, so a bookmarked deep link survives signing in.
 */
router.beforeEach(async to => {
  const session = useSession()
  if (!session.state.ready) {
    try {
      await loadIdentity()
    } catch {
      // Unreachable API: who we are is unknown, so decide nothing. Redirecting
      // either way on a guess is what looped; the page renders, its own
      // requests report the outage, and the next navigation asks again.
      return true
    }
  }
  // Already signed in, or nothing to sign in to: there is no login to show.
  if (to.meta.anonymous) {
    return session.state.user || session.state.singleUser ? '/' : true
  }
  if (!session.state.user) {
    return { name: 'login', query: to.fullPath === '/' ? {} : { redirect: to.fullPath } }
  }
  // The API refuses a non-admin anyway; this keeps them off an empty page.
  if (to.meta.admin && !session.state.user.is_admin) return '/'
  return true
})

// A 401 mid-session: send the person to sign in, carrying where they were. The
// guard asks the server again on the way, so a single-user server that never
// needed a login sends them straight back.
setSessionLostHandler(() => {
  const current = router.currentRoute.value
  if (current.meta.anonymous) return
  void router.replace({ name: 'login', query: current.fullPath === '/' ? {} : { redirect: current.fullPath } })
})

export default router
