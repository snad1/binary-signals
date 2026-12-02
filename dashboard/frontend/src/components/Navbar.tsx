import { IconSignal, IconWarning } from "./icons";
import { Tag } from "./ui";

export function Navbar() {
  return (
    <header className="flex h-14 items-center justify-between border-b border-border-subtle bg-sunken px-5">
      <div className="flex items-center gap-2.5">
        <span className="flex h-8 w-8 items-center justify-center rounded-md bg-primary text-page">
          <IconSignal width={18} height={18} />
        </span>
        <span className="text-p3 font-semibold">binary-signals</span>
        <Tag tone="primary">DEMO</Tag>
      </div>
      <Tag tone="neutral">Read-only</Tag>
    </header>
  );
}

export function NotPublicBanner() {
  return (
    <div
      role="note"
      className="flex items-center gap-2 border-b border-warning-strong bg-warning-bg px-5 py-2 text-p2 text-warning"
    >
      <IconWarning />
      Not deployed publicly until login (Epic 2) is in.
    </div>
  );
}
