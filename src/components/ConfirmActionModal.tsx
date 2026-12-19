import { ShieldAlert, X } from 'lucide-react';

export interface PendingConfirmation {
  callId: string;
  toolName: string;
  summary: string;
  details: Record<string, string>;
}

interface ConfirmActionModalProps {
  action: PendingConfirmation;
  onDecision: (approved: boolean) => void;
}

export function ConfirmActionModal({
  action,
  onDecision,
}: ConfirmActionModalProps) {
  return (
    <div
      className="fixed inset-0 z-30 flex items-center justify-center bg-[#020805]/85 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-workspace-action-title"
    >
      <div className="hud-frame w-full max-w-md rounded-lg p-6 shadow-2xl">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-md border border-emerald-500/40 bg-emerald-500/10 text-emerald-400">
              <ShieldAlert className="h-5 w-5" />
            </div>
            <div>
              <h2
                id="confirm-workspace-action-title"
                className="font-display text-sm font-semibold tracking-wide text-emerald-50"
              >
                Confirm Google Workspace Action
              </h2>
              <p className="font-mono-tabular text-xs text-emerald-300/80">
                {action.toolName}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onDecision(false)}
            aria-label="Cancel action"
            className="rounded-md p-1 text-slate-400 hover:bg-emerald-500/10 hover:text-emerald-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <p className="mt-4 text-sm font-medium text-slate-100">
          {action.summary}
        </p>

        <dl className="mt-3 space-y-2 rounded-md border border-emerald-500/20 bg-[#040C07] p-3 text-xs">
          {Object.entries(action.details).map(([key, value]) => (
            <div key={key} className="grid grid-cols-[72px_1fr] gap-2">
              <dt className="font-mono-tabular text-emerald-300/80">{key}</dt>
              <dd className="break-words text-slate-200">{value}</dd>
            </div>
          ))}
        </dl>

        <div className="mt-5 flex items-center justify-end gap-2.5">
          <button
            type="button"
            onClick={() => onDecision(false)}
            className="rounded-md border border-emerald-500/25 bg-[#040C07] px-4 py-2 text-xs font-medium text-slate-200 hover:border-emerald-400/50 hover:text-emerald-50 whitespace-nowrap shrink-0"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => onDecision(true)}
            className="rounded-md border border-emerald-400/65 bg-emerald-500/20 px-4 py-2 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/30 whitespace-nowrap shrink-0"
          >
            Confirm
          </button>
        </div>
      </div>
    </div>
  );
}
