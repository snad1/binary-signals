"use client";

export default function RouteError({ reset }: { error: Error; reset: () => void }) {
  return (
    <div role="alert" className="rounded-md border border-danger-strong bg-danger-bg p-5 text-danger">
      <h1 className="text-h3 font-semibold">Something went wrong on this page.</h1>
      <button
        type="button"
        onClick={reset}
        className="mt-4 h-9 rounded-sm bg-primary px-4 text-p1 font-semibold text-page hover:bg-primary-hover active:bg-primary-pressed"
      >
        Try again
      </button>
    </div>
  );
}
