import { IconSignal } from "./icons";
import { Tag } from "./ui";
import { UserMenu } from "./UserMenu";

export function Brand() {
  return (
    <div className="flex items-center gap-2.5">
      <span className="flex h-8 w-8 items-center justify-center rounded-md bg-primary text-page">
        <IconSignal width={18} height={18} />
      </span>
      <span className="text-p3 font-semibold">binary-signals</span>
      <Tag tone="primary">DEMO</Tag>
    </div>
  );
}

export function Navbar() {
  return (
    <header className="flex h-14 items-center justify-between border-b border-border-subtle bg-sunken px-5">
      <Brand />
      <UserMenu />
    </header>
  );
}
