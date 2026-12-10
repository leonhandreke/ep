// The page around a share: the EP mark at the top, a rule, a footer.

const base = "/share";

export function Frame({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="frame">
      <header className="masthead">
        <div className="brand">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={`${base}/ep.png`} alt="" width={44} height={44} />
          <span className="wordmark">EP</span>
        </div>
        <span className="label">{label}</span>
        <span className="marks" aria-hidden="true">
          <span className="shape circle" />
          <span className="shape square" />
          <span className="shape triangle" />
        </span>
      </header>
      <main>{children}</main>
      <footer className="colophon">Shared from EP</footer>
    </div>
  );
}
