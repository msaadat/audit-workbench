/**
 * Auditor-facing names for capability IDs.
 *
 * Materialized stages carry their own `title`, so this map exists for the IDs
 * that appear without a stage: `readiness_before.blocking_on`, `next_outcomes`,
 * and `reused_capabilities` all name capabilities the run did not schedule.
 *
 * The strings are the registered `Capability.title` values verbatim, so the
 * spine reads the same whether a capability arrived as a stage or as a
 * reference. `test_plan_spine_capability_labels.py` fails if the two drift.
 */
export const CAPABILITY_LABELS: Record<string, string> = {
  // audit_workflow_v3
  'sources.imported': 'Sources',
  'documents.text_ready': 'Document content',
  'documents.pages_transcribed': 'Document page transcription',
  'documents.outline_ready': 'Document outline',
  'documents.categorized': 'Document classification',
  'documents.segmented': 'Document segmentation',
  'documents.types_classified': 'Document types',
  'documents.evidence_read': 'Evidence readings',
  'documents.schemas_stamped': 'Document schemas',
  'documents.analysis_chunks_ready': 'Document chunk analysis',
  'documents.analysis_groups_merged': 'Document group consolidation',
  'documents.analysis_generated': 'Document analysis',
  'documents.requirements_registered': 'Requirement register',
  'documents.requirements_mapped': 'Gap assessment',
  'documents.checklist_scoped': 'Checklist scope',
  'data.relationships_inferred': 'Table relationships',
  'data.join_utility_ready': 'Join utility selection',
  'data.joins_ready': 'Materialized joins',
  'analysis.profiled': 'Population profile',
  'analysis.register_ready': 'Assertion register',
  'analysis.definitions_ready': 'Analysis definitions',
  'analysis.executed': 'Analysis results',
  'analysis.inputs_ready': 'Prepare accepted analysis inputs',
  'analysis.summarized': 'Analysis summary',
  'planning.context_ready': 'Planning context',
  'planning.apm_ready': 'Audit planning memorandum',
  'planning.cycle_ready': 'Cycle design',
  'planning.rcm_ready': 'Risk and control matrix',
  'planning.change_assessed': 'Change assessment',
  'planning.rcm_revised': 'Matrix revision',
  'planning.apm_revised': 'Memorandum revision',
  'tests.cycle_ruleset_approved': 'Cycle rules made effective',
  'tests.specified': 'Executable test specifications',
  'tests.promoted_from_analysis': 'Analyses placed in the matrix',
  'fieldwork.executed': 'Fieldwork execution',
  'results.rolled_up': 'Results and observations',
  'findings.drafted': 'Eligible finding drafts',
  'findings.consolidated': 'Finding consolidation',
  'working_papers.generated': 'RCM working papers',
  'report.working_draft': 'Report working draft',
  'audit.verified': 'Audit verification',
  // documents_workflow_v1
  'documents.analysis_reviewed': 'Document analysis review',
  // doc_tests_workflow_v2
  'doc_tests.definitions_ready': 'Document test definitions',
  'doc_tests.executed': 'Document test execution',
  'doc_tests.dispositioned': 'Auditor disposition',
  'skills.ran': 'Skill run',
  // risk_assessment_workflow_v1
  'risk.revised': 'Risk assessment revision',
}

/** An unregistered ID still has to read as something; never show a raw key. */
export function capabilityLabel(capabilityId: string): string {
  const known = CAPABILITY_LABELS[capabilityId]
  if (known) return known
  const tail = capabilityId.split('.').pop() ?? capabilityId
  return tail.replaceAll('_', ' ').replace(/^./, character => character.toUpperCase())
}

/**
 * Drop a label into mid-sentence case without flattening acronyms —
 * "RCM working papers" has to survive without shouting.
 */
function midSentence(label: string): string {
  const [first = ''] = label.split(' ')
  if (first.length > 1 && first === first.toUpperCase()) return label
  return label.charAt(0).toLowerCase() + label.slice(1)
}

/** Join capability references into one clause: "the RCM and fieldwork". */
export function capabilityClause(capabilityIds: readonly string[]): string {
  const labels = capabilityIds.map(id => midSentence(capabilityLabel(id)))
  if (labels.length <= 1) return labels[0] ?? ''
  return `${labels.slice(0, -1).join(', ')} and ${labels[labels.length - 1]}`
}
