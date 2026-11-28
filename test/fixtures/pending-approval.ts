import type { WorkflowTrustedApprovalApi } from '../../workflow-model.js';

type ApprovalFixture = { service: { approvals: Pick<WorkflowTrustedApprovalApi, 'inspect'>; list(): unknown } };

export async function pendingApproval(f: ApprovalFixture, kind: string, timing = {
  now: () => Date.now(), sleep: (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms)),
}) {
  const end = timing.now() + 10000;
  try {
    while (true) {
      // Publication can delay the polling timer past the deadline. Accept a late
      // observation only with proof that this pending gate was created in time.
      const approval = f.service.approvals.inspect().find(a => {
        const createdAt = typeof a.createdAt === 'string' ? Date.parse(a.createdAt) : NaN;
        return a.kind === kind && a.status === 'pending' && Number.isFinite(createdAt)
          && new Date(createdAt).toISOString() === a.createdAt && createdAt < end;
      });
      if (approval) return approval;
      if (timing.now() >= end) throw Error(`deadline: ${kind} approval`);
      await timing.sleep(10);
    }
  } catch (error) { throw Error(String(error) + JSON.stringify(f.service.list())); }
}
